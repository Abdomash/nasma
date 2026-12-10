"""The testbed as a backend: the Linux operations, run on its machines over SSH.

This backend builds nothing. It attaches to the network the testbed keeps:
software switches and hosts through the shared Linux operations over SSH (``SshShell``),
physical switches and every flow through ONOS, under our own application
(``org.nasma.agents``), and the testbed's own service to hold it and check it is
ready (``orchestrator.py``).

Shared hardware is never rebuilt, so every change is undone. Before a change,
the backend records how to reverse it in the journal (``journal.py``). Teardown
replays it, removes our flows and files, and compares a snapshot of every node
with the one taken at the start. Any difference is reported, which makes the
episode invalid. Raw commands (``shell.*``) cannot be undone and are not offered.
Routers run FRR from files ``lab up`` writes (``lab.py``, ``frr_dir`` in the
settings). A BGP change is undone by restarting the router's FRR from its
configuration files, a static route change by putting the route back.

A topology with lab routers rides on switches that carry the testbed's other
traffic, so every switch in it must say ``carries_other_traffic``: the gateway
then keeps agents and faults to this topology's part of them.
"""

import asyncio
import ipaddress
import logging
import time
import uuid
from typing import Any

from ...environment import bgp
from ...environment.backends.base import Capabilities, Check, Control
from ...environment.backends.linux import frr, ovs
from ...environment.backends.linux.operations import LEARNED, LinuxBackend, parse_routes, qdisc_text, shaping
from ...environment.backends.linux.shell import COMMAND_TIMEOUT, Run, run
from ...environment.controllers.onos import Onos, from_onos
from ...environment.operations import (
    OPERATIONS,
    BgpAnnounceChange,
    BgpFilterChange,
    BgpNeighborSet,
    ControllerSet,
    FailModeSet,
    FirewallChange,
    FirewallRule,
    FlowAdd,
    FlowDelete,
    FlowsRead,
    InterfaceSet,
    OnInterface,
    OnSwitch,
    Params,
    PortSet,
    QdiscSet,
    Result,
    RouteDelete,
    covers,
)
from ...environment.topology import Topology
from .journal import Journal, Step, layered, link_names, link_state, qdisc_restore
from .orchestrator import Orchestrator, OrchestratorError
from .settings import Settings
from .shell import Runner, SshShell
from .topology import live_differences

RAW = {'shell.host', 'shell.switch'}
NO_RAW = 'raw commands cannot be undone on shared hardware; the testbed offers the typed operations only'
REFUSED = {op: NO_RAW for op in RAW}
TOOLS = ('mnexec', 'ovs-vsctl', 'ovs-ofctl', 'tc', 'iptables', 'curl', 'python3', 'iperf3')
# Operations that run one command, so failing changed nothing: their undo is dropped. Others may fail halfway,
# and their undo, which puts back what was read, is kept.
ONE_COMMAND = {'firewall.add', 'firewall.delete', 'route.add', 'route.delete', 'controller.set', 'fail_mode.set'}
STOPPED = f'[stopped after {COMMAND_TIMEOUT} s]'  # a command cut off at its timeout may have run


# Stops the processes an episode started on a machine, as the Mininet backend does: each wrote its
# PID to a *.pid file in the workdir ($1) and runs from a file there. A PID the kernel has since reused,
# or someone else's process that only names the workdir (a `tail -f` of a log), is left alone.
STOP_STARTED = (
    'find "$1" -name "*.pid" | while read -r f; do p=$(head -n1 "$f" | cut -d" " -f1); '
    'case "$p" in ""|*[!0-9]*) continue;; esac; '
    'tr "\\0" " " < /proc/"$p"/cmdline 2>/dev/null | grep -qF "$1" && kill -9 "$p"; done; true'
)


def restart_frr(folder: str) -> str:
    """Stop a router's bgpd and zebra, start both again from their configuration files, then wait until bgpd
    answers. zebra too: vtysh gives it every prefix list, so a new bgpd alone would leave zebra's changed."""
    stop = ''.join(
        f'p=$(head -n1 {folder}/{daemon}.pid 2>/dev/null); '
        f'if [ -n "$p" ] && tr "\\0" " " < /proc/"$p"/cmdline 2>/dev/null | grep -qF {folder}/{daemon}.conf; then '
        'kill "$p"; for i in $(seq 50); do kill -0 "$p" 2>/dev/null || break; sleep 0.2; done; fi; '
        for daemon in ('bgpd', 'zebra')
    )
    return (
        f'{stop}{" && ".join(frr.start_commands(folder))} && '
        f'for i in $(seq 50); do vtysh --vty_socket {folder} -d bgpd -c "show version" >/dev/null 2>&1 && exit 0; '
        'sleep 0.2; done; exit 1'
    )


class NetFaultBedBackend(LinuxBackend):
    name = 'netfaultbed'

    def __init__(
        self,
        *,
        control: Control | None = None,
        settings: str | None = None,
        seed: int = 0,
        orchestrator_client: Orchestrator | None = None,
        shell_runner: Runner | None = None,
        journal: Journal | None = None,
        **overrides: Any,
    ):
        super().__init__(control or Control(kind='onos'))
        self.settings = s = Settings.load(settings, overrides)
        self._orchestrator = orchestrator_client
        self.controller = Onos(s.onos, s.onos_user, s.resolve(s.onos_password, required=False))
        self.onos = self.controller  # the Linux operations' controller view uses it
        self.app = s.app_id
        self.runner = shell_runner or run
        self.ssh = self.shell = SshShell(s.ssh, None, self.runner)
        self.journal = journal or Journal()
        self.cookies: dict[str, str] = {}  # onos flow id -> the cookie it was added with
        self.baseline: dict[str, str] = {}  # node -> snapshot at the start
        self.shaped: dict[str, Any] = {}  # software-switch interface -> its link's own shaping, found at the start
        self.link_qdiscs: dict[str, str] = {}  # the same interfaces -> what tc showed for it

    @property
    def orchestrator(self) -> Orchestrator:
        if self._orchestrator is None:
            s = self.settings
            self._orchestrator = Orchestrator(s.orchestrator, s.resolve(s.token), s.ca, s.user)
        return self._orchestrator

    # ---- what the testbed allows --------------------------------------------------------------------
    def capabilities(self) -> Capabilities:
        features = {'exec', 'http', 'files', 'service:orders', 'onos', 'netem', 'iperf3', 'netfaultbed:paths'}
        features.add('routers')
        missing = REFUSED | {'k6': 'k6 is not installed on the machines'}
        if self.settings.frr_dir:
            features.add('bgp')
        else:
            missing['bgp'] = 'no FRR routers: set frr_dir in the settings'
        return Capabilities(operations=self.implemented() - set(REFUSED), features=features, missing=missing)

    async def doctor(self) -> list[Check]:
        checks = []
        try:
            state = await self.orchestrator.state()
            busy = await self.orchestrator.busy()
            topology = state.get('topology')
            topology = topology.get('name') if isinstance(topology, dict) else topology
            detail = f'version {state.get("version")}, topology {topology}, {busy}'
            checks.append(Check(name='orchestrator', ok=True, detail=detail))
            checks.append(Check(name='testbed idle', ok=busy == 'idle', detail=busy))
        except Exception as exc:
            checks.append(Check(name='orchestrator', ok=False, detail=f'{type(exc).__name__}: {exc}'))
        try:
            devices = (await asyncio.to_thread(self.controller.get, '/devices')).get('devices', [])
            up = sum(1 for d in devices if d.get('available'))
            checks.append(Check(name='onos', ok=True, detail=f'{up} of {len(devices)} devices connected'))
        except Exception as exc:
            checks.append(Check(name='onos', ok=False, detail=f'{type(exc).__name__}: {exc}'))
        running: list[str] = []
        for machine in self.ssh.machines:
            check, routers = await asyncio.to_thread(self._check_machine, machine)
            checks.append(check)
            running += [f'{r} on {machine}' for r in routers]
        if self.settings.frr_dir:
            detail = ', '.join(running) or f'none under {self.settings.frr_dir}: start them with lab up'
            checks.append(Check(name='frr routers', ok=bool(running), required=False, detail=detail))
        left = await self.leftovers()
        checks.append(Check(name='leftovers', ok=not left, detail='none' if not left else f'{left}; nasma clean'))
        return checks

    def _check_machine(self, machine: str) -> tuple[Check, list[str]]:
        """Whether *machine* answers with the tools, and the FRR routers running on it."""
        frr_dir = self.settings.frr_dir
        tools = (*TOOLS, 'vtysh', f'{frr.DAEMONS}/bgpd') if frr_dir else TOOLS
        script = f'for t in {" ".join(tools)}; do command -v $t >/dev/null || echo $t; done'
        if frr_dir:  # a router whose bgpd runs: running:<router>
            script += (
                f'; for d in {frr_dir}/*/; do p=$(cat "$d"bgpd.pid 2>/dev/null); '
                '[ -n "$p" ] && kill -0 "$p" 2>/dev/null && echo running:$(basename "$d"); done; true'
            )
        try:
            out, timed_out, code = self.ssh.on(machine, ['sh', '-c', script], 20)
        except ValueError as exc:
            return Check(name=machine, ok=False, detail=str(exc)), []
        if code != 0 or timed_out:
            return Check(name=machine, ok=False, detail=f'ssh or sudo failed: {out.strip()[:160]}'), []
        words = out.split()
        missing = [w for w in words if not w.startswith('running:')]
        routers = [w.removeprefix('running:') for w in words if w.startswith('running:')]
        detail = f'missing {missing}' if missing else 'ssh, sudo and tools'
        return Check(name=machine, ok=not missing, detail=detail), routers

    # ---- lifecycle -----------------------------------------------------------------------------------------
    async def up(self, topology: Topology, control: Control) -> None:
        self.topology, self.control = topology, control
        if topology.routers and (
            unmarked := [n for n, sw in topology.switches.items() if not sw.carries_other_traffic]
        ):
            raise RuntimeError(
                "setup: a topology with lab routers rides on switches that carry the testbed's other traffic: "
                f'mark every switch carries_other_traffic: true ({", ".join(unmarked)} is not)'
            )
        if self.journal.leftovers() == {'hold': True}:
            await self._release()  # an earlier episode could not release its hold: try again
        if left := self.journal.leftovers():
            raise RuntimeError(f'setup: an earlier run left {left} on the testbed; run nasma clean')
        self.ssh = self.shell = SshShell(self.settings.ssh, topology, self.runner)
        try:
            held = await self.orchestrator.hold(self.settings.hold_s)
        except OrchestratorError as exc:
            raise RuntimeError(f'setup: {exc}') from exc
        self.workdir = f'/tmp/nasma-{uuid.uuid4().hex[:8]}'
        machines = sorted(set(self.ssh.machine.values()))
        self.journal.start(held, self.workdir, machines, [s.device_id for s in topology.switches.values()])
        try:
            await self._ready()
            await self._record_shaping()
            self.baseline = await self._snapshots()
        except BaseException:
            await self._release()
            self.journal.finish()  # nothing was changed yet
            raise

    async def _ready(self) -> None:
        s = self.settings
        if s.topology:
            active = await self.orchestrator.active_topology()
            if active != s.topology:
                if not s.activate:
                    raise RuntimeError(
                        f'setup: the testbed runs topology {active}, not {s.topology} '
                        '(activate it on the testbed, or set activate: true with an admin token)'
                    )
                await self.orchestrator.activate(s.topology)
        if faults := (await self.orchestrator.state()).get('faults'):
            raise RuntimeError(f'setup: the testbed has active faults: {[f.get("target") for f in faults]}')
        if problems := await asyncio.to_thread(self._live_problems):
            raise RuntimeError('setup: the testbed does not match the topology: ' + '; '.join(problems[:5]))
        if self.settings.frr_dir and (speakers := bgp.speakers(self.topo)):
            # the sessions may still be coming up after the last episode restarted a router's FRR
            await asyncio.to_thread(self._wait_for_bgp, speakers)

    def _live_problems(self) -> list[str]:
        devices = self.controller.get('/devices').get('devices', [])
        connected = {d['id'] for d in devices if d.get('available')}
        bridges = {
            m: set(self.ssh.on(m, ['ovs-vsctl', '--timeout=10', 'list-br'], 20).output.split())
            for m in sorted(set(self.ssh.machine.values()))
        }
        links = {
            (link['src']['device'], int(link['src']['port']), link['dst']['device'], int(link['dst']['port']))
            for link in self.controller.get('/links').get('links', [])
            if str(link['src']['port']).isdigit() and str(link['dst']['port']).isdigit()
        }
        problems = live_differences(self.topo, connected, bridges, links)
        for host in [*self.topo.hosts, *self.topo.routers]:
            if host in self.ssh.machine:
                try:
                    self.ssh.pid(host)
                except RuntimeError as exc:
                    problems.append(str(exc))
        return problems

    async def _record_shaping(self) -> None:
        """Take what each software-switch link carries at the start (a root netem or tbf) as its own shaping:
        reads do not report it as an impairment, and qdisc.clear puts it back. Only interfaces that exist under
        the topology's name are read: a switch's uplink is often the machine's own network card."""
        self.shaped, self.link_qdiscs = {}, {}
        limit = asyncio.Semaphore(8)

        async def present(machine: str) -> set[str]:
            async with limit:
                run = await asyncio.to_thread(self.ssh.on, machine, ['ip', '-o', 'link', 'show'], 20)
            return link_names(_read(run, f'the interfaces of {machine}'))

        async def one(switch: str, iface: str) -> None:
            async with limit:
                run = await asyncio.to_thread(self.ssh.switch, switch, ['tc', 'qdisc', 'show', 'dev', iface], 20)
            shown = _read(run, f'the queueing of {iface}')
            if (found := shaping(shown)) is not None:
                self.shaped[iface], self.link_qdiscs[iface] = found, shown

        try:
            machines = sorted({self.ssh.machine_of(n) for n in self.topo.switches if not self._physical(n)})
            found = dict(zip(machines, await asyncio.gather(*(present(m) for m in machines)), strict=True))
            await asyncio.gather(
                *(
                    one(n, i)
                    for n in self.topo.switches
                    if not self._physical(n)
                    for i in self.topo.interfaces(n)
                    if i in found[self.ssh.machine_of(n)]
                )
            )
        except RuntimeError as exc:
            raise RuntimeError(f'setup: {exc}') from exc

    async def _snapshots(self) -> dict[str, str]:
        nodes = [*self.topo.switches, *self.topo.hosts, *self.topo.routers]
        limit = asyncio.Semaphore(8)

        async def one(node: str) -> str:
            async with limit:
                return await self.snapshot(node)

        return dict(zip(nodes, await asyncio.gather(*(one(n) for n in nodes)), strict=True))

    async def down(self) -> dict[str, Any]:
        errors = await asyncio.to_thread(self._undo_all)
        left: dict[str, Any] = {}
        if self.baseline:
            now = await self._snapshots()
            if changed := sorted(n for n, text in self.baseline.items() if now.get(n) != text):
                left['changed'] = changed
            self.baseline = {}
        left |= await asyncio.to_thread(self._our_flows)
        await self._release()
        if not self.journal.undo and not self.journal.data['held']:  # a hold kept on record is released later
            self.journal.finish()
        return dict(left, errors=errors) if errors else left

    async def leftovers(self) -> dict[str, Any]:
        found = self.journal.leftovers()
        if self.journal.data['devices']:
            found |= await asyncio.to_thread(self._our_flows)
        return found

    async def clean(self) -> dict[str, Any]:
        errors = await asyncio.to_thread(self._undo_all)
        await self._release()
        left = await self.leftovers()
        if not left:
            self.journal.finish()
        return dict(left, errors=errors) if errors else left

    def _undo_all(self) -> list[str]:
        """Replay the journal backwards, then remove our flows, files and processes. Returns what failed."""
        errors: list[str] = []
        failed: list[Step] = []
        for step in reversed(self.journal.undo):
            try:
                if 'machine' in step and self._moot(step):
                    errors.append(f'skipped: namespace gone: {step["argv"][3:]}')
                    continue
                if 'machine' in step:
                    out, _, code = self.ssh.on(step['machine'], step['argv'], 30)
                    if code != 0 and not step.get('tolerant'):
                        raise RuntimeError(out.strip()[:200] or f'exit {code}')
                else:
                    self.controller.set_port(step['device'], step['port'], step['enabled'])
            except Exception as exc:
                errors.append(f'undo {step}: {exc}')
                failed.insert(0, step)
        self.journal.data['undo'] = failed
        for device in self.journal.data['devices']:
            try:
                for rule in self.controller.flows(device):
                    if rule.get('appId') == self.app:
                        self.controller.delete_flow(device, str(rule['id']))
            except Exception as exc:
                errors.append(f'flows on {device}: {exc}')
        self._wait_until_removed()
        workdir = self.journal.data['workdir']
        for machine in self.journal.data['machines']:
            if workdir:
                self.ssh.on(machine, ['sh', '-c', STOP_STARTED, 'nasma-stop', workdir], 15)
                self.ssh.on(machine, ['rm', '-rf', workdir], 15)
        self.journal.data['workdir'] = None
        self.journal.save()
        return errors

    def _moot(self, step: Step) -> bool:
        """Whether *step* would run inside a node whose process is gone, as after the node was restarted:
        its namespace and everything the step would put back went with it."""
        if step['argv'][:2] != ['mnexec', '-a'] or not str(step['argv'][2]).isdigit():
            return False
        pid = step['argv'][2]
        check = ['sh', '-c', f'kill -0 {pid} 2>/dev/null && echo alive || echo gone']
        return self.ssh.on(step['machine'], check, 15).output.strip() == 'gone'  # unreachable: not moot

    def _wait_until_removed(self, timeout: float = 20) -> None:
        """ONOS takes a deleted flow off the switch in the background, and lists it until then. Wait until
        none of ours is listed, so the snapshots that follow compare the settled state; what is still listed
        after *timeout* is reported as left behind."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if not self._our_flows():
                    return
            except Exception:
                return  # ONOS does not answer: down() reports it
            time.sleep(0.5)

    def _our_flows(self) -> dict[str, Any]:
        ours = [
            str(rule['id'])
            for device in self.journal.data['devices']
            for rule in self.controller.flows(device)
            if rule.get('appId') == self.app
        ]
        return {'flows': ours} if ours else {}

    async def _release(self) -> None:
        """Release our hold. One that cannot be released stays on record, for the next episode and
        nasma clean to try again; it also expires on its own."""
        if self.journal.data['held']:
            try:
                await self.orchestrator.release()
            except Exception as exc:
                logging.getLogger(__name__).warning('could not release the hold on the testbed: %s', exc)
                return
            self.journal.data['held'] = False
            self.journal.save()

    # ---- the journal ------------------------------------------------------------------------------------------
    async def apply(self, operation: str, params: Params) -> Result:
        if operation in REFUSED:
            return Result(ok=False, output=REFUSED[operation])
        if isinstance(params, (QdiscSet, OnInterface)) and layered(own := self.link_qdiscs.get(params.interface, '')):
            return Result(
                ok=False,
                output=f"{params.interface}: the link's own shaping has several queueing disciplines "
                f'({qdisc_text(own)}), which NASMA cannot put back, so its queueing cannot be changed',
                denied_by='safety',
            )
        steps: list[Step] = []
        if OPERATIONS[operation].changes(params):
            try:
                steps = await asyncio.to_thread(self._undo_steps, operation, params)
            except Exception as exc:
                return Result(ok=False, output=f'could not record how to undo {operation}, so it was not run: {exc}')
            self.journal.add(steps)
        result = await super().apply(operation, params)
        if steps and not result.ok and operation in ONE_COMMAND and not result.output.endswith(STOPPED):
            self.journal.drop(steps)  # it changed nothing, so there is nothing to undo
        return result

    def _undo_steps(self, operation: str, p: Params) -> list[Step]:
        """The steps that put back what *operation* is about to change, read from the network now."""
        sh = self.ssh
        if isinstance(p, PortSet):
            if self._physical(p.switch):
                if p.admin is None:
                    return []
                port = next(
                    (x for x in self.controller.ports(self._device(p.switch)) if str(x.get('port')) == str(p.port)), {}
                )
                return [
                    {'device': self._device(p.switch), 'port': p.port, 'enabled': bool(port.get('isEnabled', True))}
                ]
            machine, steps = sh.machine_of(p.switch), []
            if p.admin is not None:
                shown = _read(
                    sh.switch(p.switch, [*ovs.OFCTL, 'dump-ports-desc', p.switch]), f'the ports of {p.switch}'
                )
                desc = ovs.parse_port_desc(shown)
                was = desc.get(p.port, {}).get('admin', 'up')
                steps.append({'machine': machine, 'argv': [*ovs.OFCTL, 'mod-port', p.switch, str(p.port), was]})
            if p.mtu is not None:
                iface = f'{p.switch}-eth{p.port}'
                _, mtu = link_state(_read(sh.switch(p.switch, ['ip', '-o', 'link', 'show', 'dev', iface]), iface))
                if mtu:
                    steps.append({'machine': machine, 'argv': ['ip', 'link', 'set', 'dev', iface, 'mtu', str(mtu)]})
            return steps
        if isinstance(p, (QdiscSet, OnInterface)) and operation in ('qdisc.set', 'qdisc.clear'):
            if self._physical(p.switch):
                return []
            shown = _read(
                sh.switch(p.switch, ['tc', 'qdisc', 'show', 'dev', p.interface]), f'the queueing of {p.interface}'
            )
            return [{'machine': sh.machine_of(p.switch), 'argv': qdisc_restore(p.interface, shown), 'tolerant': True}]
        if isinstance(p, ControllerSet) and not self._physical(p.switch):
            target = _read(sh.switch(p.switch, ['ovs-vsctl', 'get-controller', p.switch]), 'its controller').strip()
            argv = (
                ['ovs-vsctl', 'set-controller', p.switch, target]
                if target
                else ['ovs-vsctl', 'del-controller', p.switch]
            )
            return [{'machine': sh.machine_of(p.switch), 'argv': argv}]
        if isinstance(p, FailModeSet) and not self._physical(p.switch):
            mode = _read(sh.switch(p.switch, ['ovs-vsctl', 'get-fail-mode', p.switch]), 'its fail mode').strip()
            argv = ['ovs-vsctl', 'set-fail-mode', p.switch, mode] if mode else ['ovs-vsctl', 'del-fail-mode', p.switch]
            return [{'machine': sh.machine_of(p.switch), 'argv': argv}]
        if isinstance(p, FirewallChange) and operation == 'firewall.add':
            machine, argv = sh.host_argv(p.host, ovs.firewall_argv('-D', p.rule))
            return [{'machine': machine, 'argv': argv, 'tolerant': True}]
        if isinstance(p, FirewallChange):  # delete: put the rule back where it was, if it is there at all
            listed = _read(sh.host(p.host, ['iptables', '-S', p.rule.chain]), f'the packet filter of {p.host}')
            rules = [line for line in listed.splitlines() if line.startswith('-A ')]
            position = next((i for i, line in enumerate(rules, 1) if _same_rule(line, p.rule)), None)  # -D's first
            if position is None:
                return []
            insert = ovs.firewall_argv('-I', p.rule)
            machine, argv = sh.host_argv(p.host, [*insert[:3], str(position), *insert[3:]])
            return [{'machine': machine, 'argv': argv}]
        if isinstance(p, (BgpNeighborSet, BgpFilterChange, BgpAnnounceChange)):
            # one restart per router undoes every BGP change: its daemons read their configuration files again
            if any(step.get('bgpd') == p.host for step in self.journal.undo):
                return []
            machine, argv = sh.host_argv(p.host, ['sh', '-c', restart_frr(self._frr_dir(p.host))])
            return [{'machine': machine, 'argv': argv, 'bgpd': p.host}]
        if isinstance(p, RouteDelete):  # and RouteAdd: put back the operator's route to the same prefix, or none
            routes = parse_routes(_read(self._host_sh(p.host, 'ip route'), f'the routes of {p.host}'))
            old = next((r for r in routes if r['proto'] not in LEARNED and r['to'] == p.to), None)
            if old is None:
                command = ['ip', 'route', 'del', p.to, 'proto', 'static']
            else:
                target = ['blackhole', p.to] if old['via'] == 'blackhole' else [p.to, 'via', old['via']]
                command = ['ip', 'route', 'replace', *target, 'proto', old['proto']]
            machine, argv = sh.host_argv(p.host, command)
            return [{'machine': machine, 'argv': argv, 'tolerant': old is None}]
        if isinstance(p, InterfaceSet):
            admin, mtu = link_state(
                _read(sh.host(p.host, ['ip', '-o', 'link', 'show', 'dev', p.interface]), p.interface)
            )
            machine, argv = sh.host_argv(p.host, ['ip', 'link', 'set', 'dev', p.interface, admin])
            link = {'machine': machine, 'argv': argv + (['mtu', str(mtu)] if mtu else [])}
            # Taking an interface down deletes the routes through it, and bringing it up does not restore the
            # ones its operator set (a host's default route). Put those back after the link, which the
            # backward replay does when they come first here.
            shown = _read(sh.host(p.host, ['ip', 'route', 'show', 'dev', p.interface]), f'the routes on {p.interface}')
            routes = []
            for r in parse_routes(shown):
                if r['proto'] in LEARNED or r['via'] in (None, 'blackhole'):
                    continue
                command = ['ip', 'route', 'replace', r['to'], 'via', r['via'], 'dev', p.interface, 'proto', r['proto']]
                there, route_argv = sh.host_argv(p.host, command)
                routes.append({'machine': there, 'argv': route_argv, 'tolerant': True})
            return [*routes, link]
        return []  # flows: everything under our ONOS application is removed at teardown

    def _frr_dir(self, router: str) -> str:
        return f'{self.settings.frr_dir}/{router}' if self.settings.frr_dir else super()._frr_dir(router)

    # ---- physical switches and flows: ONOS ------------------------------------------------------------------
    def _physical(self, switch: str) -> bool:
        return ':' not in self.topo.switches[switch].ref

    def flow_table(self, switch: str) -> int | None:
        """The table our rules go in: the physical switches' own (settings), ONOS's default on software switches."""
        return self.settings.physical_flow_table if self._physical(switch) else None

    def _device(self, switch: str) -> str:
        return self.topo.switches[switch].device_id

    @staticmethod
    def _no(switch: str, what: str) -> Result:
        return Result(ok=False, output=f'{switch} is a physical switch: {what} cannot be changed on it')

    def _op_port_set(self, p: PortSet) -> Result:
        if not self._physical(p.switch):
            return super()._op_port_set(p)
        if p.mtu is not None:
            return self._no(p.switch, 'the MTU')
        if p.port not in self.topo.ports(p.switch):
            return Result(
                ok=False, output=f'port {p.port} of {p.switch} is not a data port of this topology', denied_by='safety'
            )
        self.controller.set_port(self._device(p.switch), p.port, p.admin == 'up')
        return Result(ok=True, output=f'{p.switch}: port {p.port} {p.admin}')

    def _op_qdisc_set(self, p: QdiscSet) -> Result:
        return self._no(p.switch, 'queueing') if self._physical(p.switch) else super()._op_qdisc_set(p)

    def _op_qdisc_clear(self, p: OnInterface) -> Result:
        """Put back the link's own shaping found at the start, or none."""
        if self._physical(p.switch):
            return self._no(p.switch, 'queueing')
        out, timed_out, code = self.root_netem(p.switch, p.interface, [])  # removes what is there
        shown = self.link_qdiscs.get(p.interface)
        if code != 0 or not shown:
            return self._result(out, code, timed_out, ok_text=f'{p.interface}: queueing disciplines removed')
        out, timed_out, code = self.ssh.switch(p.switch, qdisc_restore(p.interface, shown))
        own = qdisc_text(shown)
        return self._result(
            out, code, timed_out, ok_text=f"{p.interface}: impairments removed; the link's own shaping stays ({own})"
        )

    def _op_controller_set(self, p: ControllerSet) -> Result:
        return self._no(p.switch, 'the controller') if self._physical(p.switch) else super()._op_controller_set(p)

    def _op_fail_mode_set(self, p: FailModeSet) -> Result:
        return self._no(p.switch, 'the fail mode') if self._physical(p.switch) else super()._op_fail_mode_set(p)

    def _op_switch_qdiscs(self, p: OnSwitch) -> Result:
        if self._physical(p.switch):
            return Result(ok=True, output='no queueing disciplines', data={'qdiscs': {}})
        return super()._op_switch_qdiscs(p)

    def _op_switch_config(self, p: OnSwitch) -> Result:
        if not self._physical(p.switch):
            return super()._op_switch_config(p)
        connected = bool(self.controller.device(self._device(p.switch)).get('available'))
        data = {'controller': self.control.target if connected else None, 'fail_mode': 'secure', 'connected': connected}
        output = f'controller: {data["controller"] or "none"}\nfail_mode: secure\nconnected: {str(connected).lower()}'
        return Result(ok=True, data=data, output=output)

    def _op_switch_ports(self, p: OnSwitch) -> Result:
        if not self._physical(p.switch):
            return super()._op_switch_ports(p)
        rows = self._onos_ports(p.switch)
        text = '\n'.join(
            f'port {r["port"]} ({r["name"]}): admin={r["admin"]} rx_packets={r["rx_packets"]} '
            f'tx_packets={r["tx_packets"]} dropped={r["dropped"]}'
            for r in rows
        )
        return Result(ok=True, output=text or 'no ports', data={'ports': rows})

    def _onos_ports(self, switch: str) -> list[dict[str, Any]]:
        device = self._device(switch)
        stats = self.controller.port_stats(device)
        rows = []
        for port in self.controller.ports(device):
            if not str(port.get('port', '')).isdigit():
                continue
            n, s = int(port['port']), stats.get(int(port['port']), {})
            state = 'up' if port.get('isEnabled') else 'down'
            rows.append(
                dict(
                    port=n,
                    name=(port.get('annotations') or {}).get('portName', f'{switch}-eth{n}'),
                    admin=state,
                    link=state,
                    mtu=None,
                    rx_packets=s.get('packetsReceived', 0),
                    tx_packets=s.get('packetsSent', 0),
                    dropped=(s.get('packetsRxDropped', 0) or 0) + (s.get('packetsTxDropped', 0) or 0),
                )
            )
        return rows

    def _op_flow_add(self, p: FlowAdd) -> Result:
        try:
            flow_id = self.controller.add_flow(self._device(p.switch), self.app, p.flow, self.flow_table(p.switch))
        except Exception as exc:
            return Result(ok=False, output=f'ONOS refused the flow: {exc}')
        self.cookies[flow_id] = p.flow.cookie or f'onos:{flow_id}'
        return Result(ok=True, output=f'added on {p.switch}: {p.flow.text()} (ONOS flow {flow_id})')

    def _op_flow_delete(self, p: FlowDelete) -> Result:
        device = self._device(p.switch)
        doomed = []
        for rule in self.controller.flows(device):
            if rule.get('appId') != self.app:
                continue
            cookie = self.cookies.get(str(rule.get('id')), f'onos:{rule.get("id")}')
            if p.cookie is not None and not same_cookie(cookie, p.cookie):
                continue
            flow = from_onos(rule)
            if not p.all and p.match is not None and not covers(p.match, flow.match):
                continue
            doomed.append(str(rule['id']))
        for flow_id in doomed:
            self.controller.delete_flow(device, flow_id)
        return Result(
            ok=True,
            output=f'deleted {len(doomed)} flows on {p.switch} (only flows installed through NASMA '
            'can be deleted on the testbed)',
        )

    def _op_switch_flows(self, p: FlowsRead) -> Result:
        flows = []
        for rule in self.controller.flows(self._device(p.switch)):
            flow = from_onos(rule)
            if rule.get('appId') == self.app:
                flow = flow.model_copy(update={'cookie': self.cookies.get(str(rule.get('id')), flow.cookie)})
            if p.cookie is not None and not same_cookie(flow.cookie or '', p.cookie):
                continue
            flows.append(flow)
        flows.sort(key=lambda f: -f.priority)
        return Result(
            ok=True,
            output='\n'.join(f.text() for f in flows) or 'no flows',
            data={'flows': [f.model_dump(exclude_none=True) for f in flows]},
        )

    # ---- snapshots --------------------------------------------------------------------------------------------
    def _flow_lines(self, switch: str) -> list[str]:
        """Our flows only: the controller's own forwarding flows move whenever it reroutes."""
        rules = self.controller.flows(self._device(switch))
        return sorted(f'flow {from_onos(r).text()}' for r in rules if r.get('appId') == self.app)

    def _snapshot(self, node: str) -> str:
        if node in self.topo.switches and self._physical(node):
            lines = self._flow_lines(node) + [f'port {r["port"]} admin={r["admin"]}' for r in self._onos_ports(node)]
            return '\n'.join(lines)
        return super()._snapshot(node)


def same_cookie(a: str, b: str) -> bool:
    """Whether two cookies are the same number, as the simulator and Open vSwitch compare them (``0x05e0`` is
    ``0x5e0``). A cookie ONOS gave (``onos:<id>``) is no number, so it compares as text."""
    try:
        return int(a, 16) == int(b, 16)
    except ValueError:
        return a.lower() == b.lower()


def _read(run: Run, what: str) -> str:
    """The output of a read that an undo step is built from; raises when the read failed, as a wrong undo would
    change the testbed at teardown."""
    out, timed_out, code = run
    if timed_out or code != 0:
        raise RuntimeError(f'could not read {what}: {out.strip()[:160] or f"exit {code}"}')
    return out


def _same_rule(line: str, rule: FirewallRule) -> bool:
    """Whether the ``iptables -S`` *line* is *rule*, compared as iptables does: ``10.0.0.5/24`` is the network
    ``10.0.0.0/24``, and ``0.0.0.0/0`` is no address at all."""
    try:
        return _canonical(FirewallRule.model_validate(line)) == _canonical(rule)
    except ValueError:
        return False


def _canonical(rule: FirewallRule) -> FirewallRule:
    def network(value: str | None) -> str | None:
        if value is None:
            return None
        net = ipaddress.IPv4Network(value, strict=False)
        return None if net.prefixlen == 0 else str(net).removesuffix('/32')

    return rule.model_copy(update={'source': network(rule.source), 'destination': network(rule.destination)})
