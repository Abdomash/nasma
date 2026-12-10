"""Mininet and Open vSwitch: real namespaces, real bridges, real packets.

Needs root, Mininet and a running Open vSwitch (the dev container has all three).
Switches run as standalone learning switches, or under an ONOS controller
(``control: onos``), as on a physical SDN testbed. Options:

- ``datapath``: ``kernel`` (default) or ``user``, the userspace datapath for
  kernels without the openvswitch module (WSL2, Docker Desktop).

This module only builds and removes the network. The operations are the shared
Linux ones (``linux/operations.py``), run through a ``LocalShell``: host commands
in the host's network and mount namespaces (``mnexec -a``), switch commands in
the root namespace, where Open vSwitch lives. Each host gets a private tmpfs for
the topology's ``private_dirs``, so one organization's files are invisible from
another's hosts.

The names of the bridges and interfaces of a running network are kept in a state
file, so a crashed run's leftovers can be found and removed (``nasma clean``)
without touching anything else on the machine.
"""

import asyncio
import json
import os
import re
import shutil
import signal
import socket
import tempfile
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .. import bgp
from ..controllers.onos import Onos
from ..topology import Topology
from .base import Capabilities, Check, Control
from .linux import frr
from .linux.operations import LinuxBackend, setup_commands
from .linux.shell import LocalShell, run

STATE = Path(tempfile.gettempdir()) / 'nasma-mininet.json'


def started(workdir: str) -> list[int]:
    """The processes an episode started that still run: each writes its PID to a ``*.pid`` file in the
    workdir, and runs from a file there, so a PID the kernel has since reused does not count."""
    pids = []
    for pidfile in Path(workdir).rglob('*.pid'):
        try:
            pid = int(pidfile.read_text().split()[0])
            if workdir.encode() in Path(f'/proc/{pid}/cmdline').read_bytes():
                pids.append(pid)
        except (OSError, ValueError, IndexError):
            continue
    return pids


def stop(pids: list[int], sig: int = signal.SIGTERM) -> None:
    for pid in pids:
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass


def remove_legacy_files() -> None:
    """What versions before the per-episode workdir left directly in /tmp."""
    tmp = Path(tempfile.gettempdir())
    for path in [*tmp.glob('nasma-k6-*'), tmp / 'nasma-social']:
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        elif path.exists():
            path.unlink(missing_ok=True)


def _k6_problem() -> str | None:
    """Why an installed k6 cannot run here, such as a binary built for another architecture."""
    try:
        out, _, code = run(['k6', 'version'], timeout=10)
    except OSError as exc:
        return f'k6 is installed but cannot run here: {exc.strerror or exc}'
    return None if code == 0 else f'k6 is installed but `k6 version` failed: {out.strip()[:80]}'


class MininetOptions(BaseModel):
    model_config = ConfigDict(extra='forbid')
    datapath: Literal['kernel', 'user'] = Field(
        default='kernel', description='user: the userspace datapath, for kernels without openvswitch (WSL2)'
    )


class MininetBackend(LinuxBackend):
    name = 'mininet'

    def __init__(self, *, control: Control | None = None, seed: int = 0, **options: Any):
        super().__init__(control)
        self.datapath = MininetOptions.model_validate(options).datapath
        self.net: Any = None
        self.shell = LocalShell(lambda host: self.net.get(host).pid)
        self._features: tuple[set[str], dict[str, str]] | None = None

    # ---- what this machine allows -------------------------------------------------------------
    def _probe_features(self) -> tuple[set[str], dict[str, str]]:
        if self._features is not None:
            return self._features
        features, missing = set(), {}
        if os.geteuid() != 0:
            missing['root'] = 'Mininet needs root: run inside the dev container (scripts/dev)'
        if shutil.which('mnexec'):
            features |= {'exec', 'http', 'service:orders', 'files', 'routers'}
        else:
            missing['exec'] = 'Mininet is not installed (mnexec missing)'
        if frr.available():
            features.add('bgp')
        else:
            missing['bgp'] = 'FRR is not installed (/usr/lib/frr/bgpd, vtysh)'
        for tool in ('k6', 'iperf3'):
            if not shutil.which(tool):
                missing[tool] = f'{tool} is not installed'
            elif tool == 'k6' and (problem := _k6_problem()):
                missing[tool] = problem
            else:
                features.add(tool)
        if os.geteuid() == 0 and shutil.which('tc'):
            probe = 'nasmaprobe0'
            run(['ip', 'link', 'add', probe, 'type', 'dummy'], timeout=5)
            out, _, code = run(['tc', 'qdisc', 'add', 'dev', probe, 'root', 'netem', 'delay', '1ms'], timeout=5)
            run(['ip', 'link', 'del', probe], timeout=5)
            if code == 0:
                features.add('netem')
            else:
                missing['netem'] = f'the kernel has no netem qdisc ({out.strip()[:80]})'
        else:
            missing['netem'] = 'not probed: needs root and tc'
        if self.control.kind == 'onos':
            features.add('onos')
        else:
            missing['onos'] = 'no controller: control is standalone'
        self._features = (features, missing)
        return self._features

    def capabilities(self) -> Capabilities:
        features, missing = self._probe_features()
        return Capabilities(operations=self.implemented(), features=set(features), missing=dict(missing))

    async def doctor(self) -> list[Check]:
        checks = [Check(name='root', ok=os.geteuid() == 0, detail='Mininet needs root (use scripts/dev)')]
        try:
            import mininet.net  # pyright: ignore[reportMissingImports]

            checks.append(Check(name='mininet', ok=True, detail=mininet.net.VERSION))
        except ImportError:
            checks.append(Check(name='mininet', ok=False, detail='not importable'))
        for tool in ('mnexec', 'ovs-vsctl', 'ovs-ofctl', 'tc', 'iptables', 'curl', 'ethtool'):
            checks.append(
                Check(name=tool, ok=bool(shutil.which(tool)), detail='found' if shutil.which(tool) else 'missing')
            )
        if shutil.which('ovs-vsctl'):
            out, _, code = await asyncio.to_thread(run, ['ovs-vsctl', '--timeout=5', 'show'], 10)
            checks.append(Check(name='openvswitch', ok=code == 0, detail='running' if code == 0 else out.strip()[:120]))
        else:
            checks.append(Check(name='openvswitch', ok=False, detail='not installed (ovs-vsctl missing)'))
        features, missing = self._probe_features()
        for optional, feature in (('netem', 'netem'), ('k6', 'k6'), ('iperf3', 'iperf3'), ('frr', 'bgp')):
            checks.append(
                Check(
                    name=optional,
                    ok=feature in features,
                    required=False,
                    detail='available' if feature in features else missing.get(feature, ''),
                )
            )
        if self.control.kind == 'onos':
            ok, detail = await asyncio.to_thread(self._onos().reachable)
            checks.append(Check(name='onos', ok=ok, detail=detail))
        left = await self.leftovers()
        checks.append(Check(name='leftovers', ok=not left, detail='none' if not left else f'{left}; nasma clean'))
        return checks

    def _onos(self) -> Onos:
        c = self.control
        url = c.rest_url or f'http://{c.address}:8181/onos/v1'
        return Onos(url, c.user, c.password)

    # ---- lifecycle -----------------------------------------------------------------------------------
    async def up(self, topology: Topology, control: Control) -> None:
        self.topology, self.control = topology, control
        self._features = None
        if os.geteuid() != 0:
            raise RuntimeError('setup: Mininet needs root: run inside the dev container (scripts/dev)')
        if control.kind == 'onos' and not control.address:
            raise RuntimeError('setup: control onos needs an address')
        if control.kind == 'onos':
            # before anything is built: an ONOS that deletes flows it did not install would remove the faults
            ok, detail = await asyncio.to_thread(self._onos().reachable)
            if not ok:
                raise RuntimeError(f'setup: onos: {detail}')
        await asyncio.to_thread(self._up)

    def _up(self) -> None:
        from functools import partial

        from mininet.log import setLogLevel  # pyright: ignore[reportMissingImports]
        from mininet.net import Mininet  # pyright: ignore[reportMissingImports]
        from mininet.node import Host, OVSSwitch, RemoteController  # pyright: ignore[reportMissingImports]

        topo, control = self.topo, self.control
        setLogLevel('warning')
        self.workdir = tempfile.mkdtemp(prefix='nasma-')
        Path(self.workdir).chmod(0o755)
        STATE.write_text(
            json.dumps(
                {
                    'bridges': list(topo.switches),
                    'interfaces': sorted({i for n in topo.switches for i in topo.interfaces(n)}),
                    'workdir': self.workdir,  # nasma clean removes this one only
                }
            )
        )
        if control.kind == 'onos':
            self.onos = self._onos()
            self.onos.purge([s.device_id for s in topo.switches.values()], topo.macs())
            # ONOS puts the installing app's id in the top 16 bits of a flow's cookie.
            self.reactive = re.compile(rf'cookie=0x{self.onos.app_id("org.onosproject.fwd"):x}[0-9a-f]{{12}}')
        switch = partial(
            OVSSwitch,
            protocols='OpenFlow13',
            datapath=self.datapath,
            failMode='secure' if control.kind == 'onos' else 'standalone',
        )
        host = partial(Host, privateDirs=list(topo.private_dirs))
        net = Mininet(
            topo=None, switch=switch, host=host, controller=None, build=False, autoSetMacs=False, autoStaticArp=False
        )
        for name, s in topo.switches.items():
            net.addSwitch(name, dpid=s.dpid)
        for name, h in topo.hosts.items():
            net.addHost(name, ip=f'{h.ip}/{topo.prefix_of(name)}', mac=h.mac)
        for name in topo.routers:
            net.addHost(name, ip=None)  # addressed per interface below
        for link in topo.links:  # shaped below, as impairments expect (shape_links)
            net.addLink(link.a.node, link.b.node, port1=link.a.port, port2=link.b.port)
        if control.kind == 'onos':
            ip = socket.gethostbyname(control.address or '')
            net.addController('onos', controller=RemoteController, ip=ip, port=control.openflow_port)
        self.net = net
        net.build()
        net.start()
        if self.datapath == 'user':
            # The userspace datapath does not complete checksums left to offload: without this, ping
            # works and every TCP connection fails.
            for name in [*topo.hosts, *topo.routers]:
                for iface in topo.interfaces(name):
                    self.shell.host(name, ['ethtool', '-K', iface, 'tx', 'off'], 10)
        self._route()
        self.shape_links()
        if control.kind == 'onos' and not net.waitConnected(timeout=60):
            raise RuntimeError('setup: switches did not connect to ONOS')
        self._start_bgp()  # after the switches carry traffic: sessions cross them

    def _route(self) -> None:
        """Address the routers and give every node its static routes (hosts: the default route)."""
        for name in [*self.topo.routers, *self.topo.hosts]:
            if commands := setup_commands(self.topo, name):
                self._setup(name, commands)

    def _start_bgp(self) -> None:
        speakers = bgp.speakers(self.topo)
        for name, speaker in speakers.items():
            self._start_frr(name, speaker)
        if speakers:
            self._wait_for_bgp(speakers)

    def _start_frr(self, router: str, speaker: bgp.Speaker) -> None:
        """zebra and bgpd in the router's namespace, every file of theirs in the workdir (so down() stops them)."""
        folder = Path(self._frr_dir(router))
        folder.mkdir(parents=True)
        (folder / 'zebra.conf').write_text(f'hostname {router}\n')
        (folder / 'bgpd.conf').write_text(frr.bgpd_conf(speaker))
        self._setup(router, frr.start_commands(str(folder)))

    def _setup(self, node: str, commands: list[str]) -> None:
        out, _, code = self._host_sh(node, ' && '.join(commands), 20)
        if code != 0:
            raise RuntimeError(f'setup: configuring {node} failed: {out.strip()[:200]}')

    async def down(self) -> dict[str, Any]:
        return await asyncio.to_thread(self._down)

    def _down(self) -> dict[str, Any]:
        errors = []
        if self.workdir:  # only what this episode started: nothing else that happens to name the workdir
            stop(started(self.workdir))
        if self.net is not None:
            try:
                self.net.stop()
            except Exception as exc:
                errors.append(repr(exc))
            self.net = None
        if self.onos and self.topology:
            try:
                self.onos.purge([s.device_id for s in self.topo.switches.values()], self.topo.macs())
            except Exception as exc:
                errors.append(f'onos purge: {exc!r}')
        left = self._leftovers()
        if self.workdir:
            stop(started(self.workdir), signal.SIGKILL)
            alive = started(self.workdir)
            for _ in range(40):  # a SIGKILL lands when the process next runs, which on a busy machine takes a while
                if not alive:
                    break
                time.sleep(0.05)
                alive = started(self.workdir)
            if alive:
                left['processes'] = alive  # the workdir stays, with their PID files, for nasma clean
            else:
                shutil.rmtree(self.workdir, ignore_errors=True)
        self.workdir = None
        if not left:
            STATE.unlink(missing_ok=True)
        return dict(left, errors=errors) if errors else left

    async def leftovers(self) -> dict[str, Any]:
        return await asyncio.to_thread(self._leftovers)

    def _leftovers(self) -> dict[str, Any]:
        if not STATE.exists() or not shutil.which('ovs-vsctl'):
            return {}
        state = json.loads(STATE.read_text())
        bridges = set(run(['ovs-vsctl', '--timeout=10', 'list-br'], timeout=15)[0].split())
        links = run(['ip', '-o', 'link', 'show'], timeout=10)[0]
        names = {line.split(': ')[1].split('@')[0] for line in links.splitlines() if ': ' in line}
        found: dict[str, Any] = {}
        if bridges & set(state['bridges']):
            found['bridges'] = sorted(bridges & set(state['bridges']))
        if names & set(state['interfaces']):
            found['interfaces'] = sorted(names & set(state['interfaces']))
        return found

    async def clean(self) -> dict[str, Any]:
        return await asyncio.to_thread(self._clean)

    def _clean(self) -> dict[str, Any]:
        """Remove what the last network left (from its state file), and nothing else of /tmp but files
        older versions left there. Other tools' files, such as the NetFaultBed journal, stay."""
        remove_legacy_files()
        if not STATE.exists():
            return {}
        state = json.loads(STATE.read_text())
        for name in state['bridges']:
            run(['ovs-vsctl', '--timeout=10', '--if-exists', 'del-br', name], timeout=15)
        for name in state['interfaces']:
            run(['ip', 'link', 'del', name], timeout=10)
        if workdir := state.get('workdir'):
            stop(started(workdir), signal.SIGKILL)
            shutil.rmtree(workdir, ignore_errors=True)
        left = self._leftovers()
        if not left:
            STATE.unlink(missing_ok=True)
        return left
