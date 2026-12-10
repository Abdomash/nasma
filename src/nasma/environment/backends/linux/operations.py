"""The operations as Linux and Open vSwitch commands, for any backend whose network is Linux.

``LinuxBackend`` implements every operation, the evaluator's primitives and
snapshots with ``ip``, ``tc``, ``iptables``, ``ovs-ofctl`` and ``ovs-vsctl``,
sent through a ``Shell`` (``shell.py``). A subclass builds or attaches to the
network (``up``, ``down``) and sets ``self.shell``; it never re-implements an
operation unless the network differs (a switch it can only reach through a
controller, for example).
"""

import asyncio
import json
import re
import shlex
import time
from pathlib import Path
from typing import Any

from ... import bgp
from ...bgp import Speaker
from ...controllers.onos import Onos
from ...operations import (
    BgpAnnounceChange,
    BgpFilterChange,
    BgpNeighborSet,
    ControllerSet,
    ControllerView,
    FailModeSet,
    FirewallChange,
    FlowAdd,
    FlowDelete,
    FlowsRead,
    HttpProbe,
    InterfaceSet,
    OnHost,
    OnInterface,
    OnRouter,
    OnSwitch,
    Params,
    Ping,
    PortSet,
    QdiscSet,
    Result,
    RouteAdd,
    RouteDelete,
    ShellHost,
    ShellSwitch,
    Traceroute,
    pipeline,
)
from ...topology import Topology
from ..base import Backend, ExecResult, HttpResult
from . import frr, ovs
from .shell import COMMAND_TIMEOUT, Run, Shell

SERVICE_SOURCE = Path(__file__).resolve().parents[2] / 'workloads' / 'order_service.py'
# Every curl NASMA runs: HTTP and HTTPS only (other schemes send arbitrary bytes to any port), no URL
# globs (one URL is one request), and the URL given with --url, so it can never read as an option.
# -sS: no progress meter, but the error text, which says whether a connection was refused.
CURL = ['curl', '--noproxy', '*', '--proto', '=http,https', '--globoff', '-sS']


def curl_error(code: int, output: str, timeout: str = 'timed out') -> str:
    """What a failed curl saw. Exit 7 is any failure to connect, a refusal only when curl says so."""
    if code == 7:
        return 'connection refused' if 'refused' in output.lower() else 'could not connect'
    return timeout if code == 28 else f'failed (curl exit {code})'


# The shell toolset's policy: a host command is one program from HOST_PROGRAMS, or a pipeline of them.
# Every call is logged. What the command can touch is up to the sandbox below, not to this list.
HOST_PROGRAMS = frozenset(
    {
        'arp',
        'arping',
        'cat',
        'curl',
        'cut',
        'date',
        'echo',
        'ethtool',
        'grep',
        'head',
        'hostname',
        'ip',
        'iptables',
        'iptables-save',
        'ls',
        'netstat',
        'ping',
        'sleep',
        'sort',
        'ss',
        'sysctl',
        'tail',
        'tc',
        'tracepath',
        'traceroute',
        'uniq',
        'wc',
    }
)
# Mininet hosts run as root and share the machine's filesystem (the repository, the runs with their
# ground truth, the environment with its keys). So each host command runs in a sandbox, inside the
# host's network namespace: its own mount and PID namespaces, a read-only root that holds only the
# programs, a few files of /etc, a fresh /proc and /sys (read-only), /dev/null and friends, an empty
# /tmp and /run, and the host's private directories (read-write); no environment variables; and only
# the network capabilities, so it can change the host's network but not mount, set the clock or the
# name, or leave the sandbox. The kernel enforces this, whatever the command line says. The root is
# built on /mnt (a private directory there would be hidden). Any step failing stops the command.
SANDBOX_ETC = ('alternatives', 'ethertypes', 'gai.conf', 'group', 'host.conf', 'hostname', 'hosts', 'iproute2')
SANDBOX_ETC += ('ld.so.cache', 'localtime', 'networks', 'nsswitch.conf', 'passwd', 'protocols', 'resolv.conf')
SANDBOX_ETC += ('services',)
SANDBOX = f"""set -e
cd /; command=$1; shift; r=/mnt
mount -t tmpfs -o mode=755 nasma-sandbox $r
mkdir $r/dev $r/etc $r/proc $r/sys $r/tmp $r/run
show() {{  # show PATH MODE: PATH at the same place in the sandbox, ro or rw
  if [ -L "$1" ]; then ln -s "$(readlink "$1")" "$r$1"; return; fi
  if [ -d "$1" ]; then mkdir -p "$r$1"; elif [ -e "$1" ]; then : > "$r$1"; else return 0; fi
  mount --bind -o "$2" "$1" "$r$1"
}}
for p in /bin /sbin /lib /lib32 /lib64 /libx32 /usr {' '.join(f'/etc/{e}' for e in SANDBOX_ETC)}; do show $p ro; done
for p in null zero full random urandom; do show /dev/$p rw; done
ln -s /proc/self/fd $r/dev/fd
for p; do mkdir -p "$p"; show "$p" rw; done
mount -t proc -o ro,nosuid,nodev,noexec proc $r/proc
mount -t sysfs -o ro,nosuid,nodev,noexec sysfs $r/sys
mount -t tmpfs -o nosuid,nodev,size=64m tmpfs $r/tmp
mount -t tmpfs -o nosuid,nodev,size=16m tmpfs $r/run
mount -o remount,ro $r
exec chroot $r setpriv --inh-caps=-all --bounding-set=-all,+net_admin,+net_raw,+net_bind_service sh -c "$command"
"""
SANDBOX_PATH = 'PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'
OFCTL_COMMANDS = (
    'show',
    'dump-flows',
    'dump-ports',
    'dump-ports-desc',
    'dump-tables',
    'add-flow',
    'del-flows',
    'mod-flows',
    'mod-port',
)
# only shape the output or narrow a match; --sort and --rsort also take =FIELD
OFCTL_OPTIONS = ('--names', '--no-names', '--stats', '--no-stats', '--sort', '--rsort', '--strict')
VSCTL_COMMANDS = (
    'get-fail-mode',
    'set-fail-mode',
    'get-controller',
    'set-controller',
    'del-controller',
    'list-ports',
    'list-ifaces',
)
TC_ACTIONS = ('show', 'add', 'del', 'replace', 'change')


def host_command_violation(command: str) -> str | None:
    """Why *command* may not run on a host under the shell toolset, or None."""
    if not command.strip():
        return 'empty command'
    if 'file:' in command.lower():
        return 'file: URLs are not allowed'
    try:
        stages = pipeline(command)
    except ValueError as exc:
        return str(exc)
    for program, *_ in stages:
        if program not in HOST_PROGRAMS:
            return f"'{program}' is not available on hosts; allowed: {', '.join(sorted(HOST_PROGRAMS))}"
    return None


def sandboxed(command: str, private: tuple[str, ...]) -> list[str]:
    """The argv that runs *command* in a host's sandbox (``SANDBOX``), in its first private directory."""
    home = shlex.quote(private[0] if private else '/tmp')
    inner = f'cd {home} && {command}'
    sandbox = ['unshare', '--mount', '--pid', '--fork', '--kill-child', 'sh', '-c', SANDBOX, 'nasma-sandbox']
    return ['env', '-i', SANDBOX_PATH, *sandbox, inner, *private]


class LinuxBackend(Backend):
    """Operations on Linux hosts and Open vSwitch switches; subclasses provide the network and the shell."""

    shell: Shell
    onos: Onos | None = None
    reactive: re.Pattern[str] | None = None  # flows the controller installs on its own (left out of snapshots)
    shaped: dict[str, Any]  # interface -> its link's own shaping (see ``shaping``), set by the backend at setup

    @property
    def topo(self) -> Topology:
        assert self.topology is not None, 'backend is not up'
        return self.topology

    def _host_sh(self, host: str, command: str, timeout: float = COMMAND_TIMEOUT) -> Run:
        return self.shell.host(host, ['sh', '-c', command], timeout)

    # ---- evaluator primitives ----------------------------------------------------------------------------
    async def exec(self, node: str, command: str, timeout: float = 30.0) -> ExecResult:
        if node in self.topo.switches:
            out, timed_out, code = await asyncio.to_thread(self.shell.switch, node, ['sh', '-c', command], timeout)
        else:  # a host or a router: its own namespace
            out, timed_out, code = await asyncio.to_thread(self._host_sh, node, command, timeout)
        return ExecResult(output=out, timed_out=timed_out, exit_code=code)

    async def http(
        self, host: str, method: str, url: str, body: dict[str, Any] | None = None, timeout: float = 3.0
    ) -> HttpResult:
        argv = [*CURL, '-m', str(timeout), '-X', method, '-w', '\nNASMA_HTTP=%{http_code} %{time_total}']
        if body is not None:
            argv += ['-H', 'Content-Type: application/json', '-d', json.dumps(body)]
        out, _, code = await asyncio.to_thread(self.shell.host, host, [*argv, '--url', url], timeout + 5)
        text, _, tail = out.rpartition('\nNASMA_HTTP=')
        status, _, seconds = tail.strip().partition(' ')
        if not status.isdigit() or status == '000':
            return HttpResult(
                status=None,
                body=text,
                seconds=float(seconds or 0) if _is_float(seconds) else 0.0,
                error=curl_error(code, out),
            )
        return HttpResult(status=int(status), body=text, seconds=float(seconds) if _is_float(seconds) else 0.0)

    async def start_service(self, host: str, service: str) -> None:
        if service != 'orders':
            raise NotImplementedError(f'{self.name} has no service {service!r}')
        assert self.workdir is not None
        path = f'{self.workdir}/order_service.py'
        await self.write_file(host, path, SERVICE_SOURCE.read_text())
        port = self.topo.service_port
        # without private directories, the episode's own: a repeat starts empty and nothing stays on disk
        db = f'{self.topo.private_dirs[-1]}/orders.db' if self.topo.private_dirs else f'{self.workdir}/orders.db'
        command = (
            f'python3 {path} --daemon --pidfile {self.workdir}/order_service.pid --port {port} --db {db} && sleep 1 && '
            f'curl -s --max-time 3 http://127.0.0.1:{port}/stats'
        )
        out, _, _ = await asyncio.to_thread(self._host_sh, host, command, 20)
        if '"orders"' not in out:
            raise RuntimeError(f'setup: order service did not start on {host}: {out[:200]}')
        self._orders_db = db

    async def service_state(self, host: str, service: str) -> dict[str, Any]:
        db = getattr(self, '_orders_db', '/var/lib/orders/orders.db')
        script = (
            f"import sqlite3,json; print(json.dumps([r[0] for r in sqlite3.connect('{db}')"
            ".execute('select order_id from orders')]))"
        )
        out, _, _ = await asyncio.to_thread(self.shell.host, host, ['python3', '-c', script], 15)
        try:
            return {'order_ids': sorted(json.loads(out.strip().splitlines()[-1]))}
        except (ValueError, IndexError):
            return {}

    async def write_file(self, host: str, path: str, content: str) -> None:
        directory = path.rsplit('/', 1)[0] or '/'
        command = f'mkdir -p {shlex.quote(directory)} && cat > {shlex.quote(path)}'
        out, _, code = await asyncio.to_thread(self.shell.host, host, ['sh', '-c', command], 10, content.encode())
        if code != 0:
            raise RuntimeError(f'setup: could not write {path} on {host}: {out[:200]}')

    async def snapshot(self, node: str) -> str:
        return await asyncio.to_thread(self._snapshot, node)

    def _snapshot(self, node: str) -> str:
        topo, sh = self.topo, self.shell
        if node in topo.switches:
            lines = self._flow_lines(node)
            ports = ovs.parse_port_desc(sh.switch(node, [*ovs.OFCTL, 'dump-ports-desc', node], 20).output)
            mtus = ovs.parse_mtus(sh.switch(node, ['ip', '-o', 'link', 'show'], 10).output)
            lines += [f'port {p} admin={d["admin"]} mtu={mtus.get(d["name"], "?")}' for p, d in sorted(ports.items())]
            controller = sh.switch(node, ['ovs-vsctl', 'get-controller', node], 10).output.strip() or 'none'
            mode = sh.switch(node, ['ovs-vsctl', 'get-fail-mode', node], 10).output.strip()
            lines.append(f'controller {controller} fail_mode {mode}')
            for iface in topo.interfaces(node):
                q = sh.switch(node, ['tc', 'qdisc', 'show', 'dev', iface], 10).output
                if 'netem' in q or 'tbf' in q:
                    lines.append(f'qdisc {iface} {qdisc_text(q)}')
            return '\n'.join(lines)
        # a router's routing table is mostly learned: only the routes its operator set count as its state
        routes = '' if node in topo.routers else 'ip route; '
        command = (
            f'ip -br addr; {routes}ip neigh show nud permanent; iptables -S; '
            # the host's own interfaces: /sys/class/net shows the namespace that mounted /sys, not the host's
            'for d in $(ip -o link show | cut -d: -f2 | cut -d@ -f1); do '
            'tc qdisc show dev $d | grep -E "netem|tbf"; done'
        )
        snapshot = self._host_sh(node, command, 20).output
        if node in topo.routers:
            lines = sorted(f'route {r["to"]} via {r["via"]}' for r in self._operator_routes(node))
            lines += self._speaker(node).lines() if topo.routers[node].bgp is not None else []
            snapshot += '\n'.join(['', *lines])
        return snapshot

    def _flow_lines(self, switch: str) -> list[str]:
        """The flows a snapshot of *switch* lists: what agents and faults installed, not the controller's
        reactive forwarding flows, which come and go with the traffic."""
        flows = self.shell.switch(switch, [*ovs.OFCTL, '--no-stats', '--no-names', 'dump-flows', switch], 20).output
        return sorted(
            line.strip()
            for line in flows.splitlines()[1:]
            if line.strip() and not (self.reactive and self.reactive.search(line))
        )

    # ---- operations -------------------------------------------------------------------------------------------
    async def apply(self, operation: str, params: Params) -> Result:
        handler = getattr(self, '_op_' + operation.replace('.', '_'), None)
        if handler is None:
            return Result(ok=False, output=f'{operation} is not implemented by the {self.name} backend')
        return await asyncio.to_thread(handler, params)

    @staticmethod
    def _result(
        out: str, code: int, timed_out: bool = False, ok_text: str = 'ok', limit_s: float = COMMAND_TIMEOUT, **data: Any
    ) -> Result:
        if timed_out:
            return Result(ok=False, output=out + f'\n[stopped after {limit_s:g} s]', data=data)
        return Result(ok=code == 0, output=out.strip() or ok_text if code == 0 else out.strip(), data=data)

    def _op_switch_ports(self, p: OnSwitch) -> Result:
        sh = self.shell
        desc = ovs.parse_port_desc(sh.switch(p.switch, [*ovs.OFCTL, 'dump-ports-desc', p.switch]).output)
        stats = ovs.parse_port_stats(sh.switch(p.switch, [*ovs.OFCTL, 'dump-ports', p.switch]).output)
        mtus = ovs.parse_mtus(sh.switch(p.switch, ['ip', '-o', 'link', 'show']).output)
        rows = []
        for port, d in sorted(desc.items()):
            s = stats.get(port, {})
            rows.append(
                dict(
                    port=port,
                    name=d['name'],
                    admin=d['admin'],
                    link=d['link'],
                    mtu=mtus.get(d['name']),
                    rx_packets=s.get('rx_packets', 0),
                    tx_packets=s.get('tx_packets', 0),
                    rx_bytes=s.get('rx_bytes', 0),
                    tx_bytes=s.get('tx_bytes', 0),
                    dropped=s.get('dropped', 0),
                    errors=s.get('errors', 0),
                )
            )
        text = '\n'.join(
            f'port {r["port"]} ({r["name"]}): admin={r["admin"]} link={r["link"]} mtu={r["mtu"]} '
            f'rx_packets={r["rx_packets"]} tx_packets={r["tx_packets"]} dropped={r["dropped"]}'
            for r in rows
        )
        return Result(ok=True, output=text, data={'ports': rows})

    def _op_switch_flows(self, p: FlowsRead) -> Result:
        argv = [*ovs.OFCTL, '--no-names', 'dump-flows', p.switch]
        if p.cookie:
            try:
                argv.append(f'cookie={ovs.cookie_text(p.cookie)}/-1')
            except ValueError as exc:
                return Result(ok=False, output=str(exc))
        out, timed_out, code = self.shell.switch(p.switch, argv)
        if code != 0:
            return self._result(out, code, timed_out)
        flows = sorted(ovs.parse_flows(out), key=lambda f: -f.priority)
        return Result(
            ok=True,
            output='\n'.join(f.text() for f in flows) or 'no flows',
            data={'flows': [f.model_dump(exclude_none=True) for f in flows]},
        )

    def _op_switch_config(self, p: OnSwitch) -> Result:
        sh = self.shell
        target = sh.switch(p.switch, ['ovs-vsctl', 'get-controller', p.switch]).output.strip() or None
        mode = sh.switch(p.switch, ['ovs-vsctl', 'get-fail-mode', p.switch]).output.strip() or 'standalone'
        connected = False
        if target:
            bridge = sh.switch(p.switch, [*ovs.VSCTL_JSON, '--columns=controller', 'list', 'Bridge', p.switch])
            rows = sh.switch(p.switch, [*ovs.VSCTL_JSON, '--columns=_uuid,is_connected', 'list', 'Controller'])
            connected = ovs.controller_connected(bridge.output, rows.output)
        data = {'controller': target, 'fail_mode': mode, 'connected': connected}
        return Result(
            ok=True,
            data=data,
            output=f'controller: {target or "none"}\nfail_mode: {mode}\nconnected: {str(connected).lower()}',
        )

    # ---- link shaping ---------------------------------------------------------------------------------
    def link_shaping(self, node: str, interface: str) -> tuple[float, float | None]:
        """The delay (ms) and rate (kbit/s) the topology gives the link of *interface*: (0, None) when unshaped."""
        port = interface.removeprefix(f'{node}-eth')
        link = self.topo.link_at(node, int(port)) if port.isdigit() else None
        if link is None:
            return 0, None
        return link.delay_ms or 0, None if link.rate_mbit is None else link.rate_mbit * 1000

    def root_netem(self, node: str, interface: str, args: list[str]) -> Run:
        """Make *args* the whole root qdisc of *interface* (none when empty): delete what is there, then add.

        Not ``tc qdisc replace``: on an existing netem it changes the qdisc in place, and every
        attribute it does not name (corruption, loss, a rate) keeps its old value.
        """
        run = self.shell.switch if node in self.topo.switches else self.shell.host
        out, timed_out, code = run(node, ['tc', 'qdisc', 'del', 'dev', interface, 'root'])
        if code != 0 and not ('No such file' in out or 'Cannot delete qdisc with handle of zero' in out):
            return Run(out, timed_out, code)
        if not args:
            return Run('', False, 0)
        return run(node, ['tc', 'qdisc', 'add', 'dev', interface, 'root', 'netem', *args])

    def shape_links(self) -> None:
        """Give every shaped link its delay and rate, as one root netem on each end's egress.

        Impairments are set and cleared on top of it (``qdisc.set``, ``qdisc.clear``), so they never
        remove the network's own shaping, and reads tell the two apart by the netem's settings.
        """
        self.shaped = {}
        for link in self.topo.links:
            for end in (link.a, link.b):
                args = _netem(*self.link_shaping(end.node, end.interface))
                if not args:
                    continue
                out, _, code = self.root_netem(end.node, end.interface, args)
                if code != 0:
                    raise RuntimeError(f'setup: could not shape {end.interface}: {out.strip()[:160]}')
                run = self.shell.switch if end.node in self.topo.switches else self.shell.host
                self.shaped[end.interface] = shaping(
                    run(end.node, ['tc', 'qdisc', 'show', 'dev', end.interface]).output
                )

    def _op_switch_qdiscs(self, p: OnSwitch) -> Result:
        shaped = getattr(self, 'shaped', {})
        found, design = {}, []
        for iface in self.topo.interfaces(p.switch):
            q = ' '.join(self.shell.switch(p.switch, ['tc', 'qdisc', 'show', 'dev', iface]).output.split())
            if iface in shaped and shaping(q) == shaped[iface]:
                design.append(f'{iface}: {q}')
            elif 'netem' in q or 'tbf' in q:
                found[iface] = q
        text = '\n'.join(f'{i}: {q}' for i, q in found.items()) or (
            'no impairments' if design else 'no queueing disciplines'
        )
        if design:
            text += "\nThe links' own shaping, part of the network's design:\n" + '\n'.join(design)
        return Result(ok=True, output=text, data={'qdiscs': found})

    def _op_port_set(self, p: PortSet) -> Result:
        outputs = []
        if p.admin is not None:
            out, timed_out, code = self.shell.switch(p.switch, [*ovs.OFCTL, 'mod-port', p.switch, str(p.port), p.admin])
            if code != 0:
                return self._result(out, code, timed_out)
            outputs.append(f'port {p.port} {p.admin}')
        if p.mtu is not None:
            argv = ['ip', 'link', 'set', 'dev', f'{p.switch}-eth{p.port}', 'mtu', str(p.mtu)]
            out, timed_out, code = self.shell.switch(p.switch, argv)
            if code != 0:
                return self._result(out, code, timed_out)
            outputs.append(f'port {p.port} mtu {p.mtu}')
        return Result(ok=True, output=f'{p.switch}: ' + ', '.join(outputs))

    def _op_flow_add(self, p: FlowAdd) -> Result:
        try:
            text = ovs.flow_text(p.flow)
        except ValueError as exc:
            return Result(ok=False, output=str(exc))
        out, timed_out, code = self.shell.switch(p.switch, [*ovs.OFCTL, 'add-flow', p.switch, text])
        return self._result(out, code, timed_out, ok_text=f'added on {p.switch}: {p.flow.text()}')

    def _op_flow_delete(self, p: FlowDelete) -> Result:
        argv = [*ovs.OFCTL, 'del-flows', p.switch]
        if not p.all:
            try:
                parts = [f'cookie={ovs.cookie_text(p.cookie)}/-1'] if p.cookie else []
            except ValueError as exc:
                return Result(ok=False, output=str(exc))
            if p.match:
                parts.append(ovs.match_text(p.match))
            argv.append(','.join(parts))
        out, timed_out, code = self.shell.switch(p.switch, argv)
        return self._result(out, code, timed_out, ok_text=f'deleted matching flows on {p.switch}')

    def _op_qdisc_set(self, p: QdiscSet) -> Result:
        if not (p.delay_ms is not None or p.jitter_ms or p.loss_pct or p.corrupt_pct or p.rate_kbit):
            return Result(ok=False, output='nothing to set')
        delay, rate = self.link_shaping(p.switch, p.interface)
        if p.delay_ms is not None or p.jitter_ms:
            delay += p.delay_ms or 0
        rate = min(r for r in (rate, p.rate_kbit) if r) if rate or p.rate_kbit else None
        args = _netem(delay, rate, p.jitter_ms, p.loss_pct, p.corrupt_pct, delay_set=p.delay_ms is not None)
        out, timed_out, code = self.root_netem(p.switch, p.interface, args)
        return self._result(out, code, timed_out, ok_text=f'{p.interface}: netem {" ".join(args)}')

    def _op_qdisc_clear(self, p: OnInterface) -> Result:
        args = _netem(*self.link_shaping(p.switch, p.interface))
        out, timed_out, code = self.root_netem(p.switch, p.interface, args)
        if args:
            ok_text = f"{p.interface}: impairments removed; the link's own shaping stays (netem {' '.join(args)})"
        else:
            ok_text = f'{p.interface}: queueing disciplines removed'
        return self._result(out, code, timed_out, ok_text=ok_text)

    def _op_controller_set(self, p: ControllerSet) -> Result:
        argv = (
            ['ovs-vsctl', 'set-controller', p.switch, p.target]
            if p.target
            else ['ovs-vsctl', 'del-controller', p.switch]
        )
        out, timed_out, code = self.shell.switch(p.switch, argv)
        return self._result(out, code, timed_out, ok_text=f'{p.switch}: controller {p.target or "none"}')

    def _op_fail_mode_set(self, p: FailModeSet) -> Result:
        out, timed_out, code = self.shell.switch(p.switch, ['ovs-vsctl', 'set-fail-mode', p.switch, p.mode])
        return self._result(out, code, timed_out, ok_text=f'{p.switch}: fail mode {p.mode}')

    def _op_host_interfaces(self, p: OnHost) -> Result:
        out, _, code = self.shell.host(p.host, ['ip', '-o', 'addr', 'show'])
        links = self.shell.host(p.host, ['ip', '-o', 'link', 'show']).output
        mtus = ovs.parse_mtus(links)
        rows = []
        for line in out.splitlines():
            parts = line.split()
            if len(parts) > 3 and parts[2] == 'inet' and parts[1] != 'lo':
                state = 'UP' if re.search(rf'{re.escape(parts[1])}[@:].*state UP', links) else 'DOWN'
                mac = re.search(rf'^\d+: {re.escape(parts[1])}[@:].*?link/ether ([0-9a-f:]+)', links, re.M)
                row = dict(name=parts[1], state=state, mtu=mtus.get(parts[1]), address=parts[3])
                rows.append(row | {'mac': mac.group(1) if mac else None})
        text = '\n'.join(f'{r["name"]} {r["state"]} mtu {r["mtu"]} {r["address"]} {r["mac"]}' for r in rows) or out
        return Result(ok=code == 0, output=text, data={'interfaces': rows})

    def _op_host_routes(self, p: OnHost) -> Result:
        out, timed_out, code = self.shell.host(p.host, ['ip', 'route'])
        return self._result(out, code, timed_out, routes=parse_routes(out))

    def _op_route_add(self, p: RouteAdd) -> Result:
        if refused := self.topo.route_refusal(p.host, p.to, p.via):
            return Result(ok=False, output=f'{p.host}: {refused}')
        out, timed_out, code = self._host_sh(p.host, route_command(p.to, p.via))
        return self._result(out, code, timed_out, ok_text=f'{p.host}: route {p.to} via {p.via}')

    def _op_route_delete(self, p: RouteDelete) -> Result:
        # any route an operator set (route.add marks its own static; a shell's ip route add says boot), never
        # a connected one or one BGP installed
        mine = next((r for r in self._operator_routes(p.host) if r['to'] == p.to), None)
        if mine is None:
            return Result(ok=False, output=f'{p.host}: no static route to {p.to}')
        out, timed_out, code = self._host_sh(p.host, f'ip route del {p.to} proto {mine["proto"]}')
        return self._result(out, code, timed_out, ok_text=f'{p.host}: deleted the route to {p.to}')

    def _operator_routes(self, node: str) -> list[dict[str, Any]]:
        out = self._host_sh(node, 'ip route').output
        return [r for r in parse_routes(out) if r['proto'] not in LEARNED]

    # ---- BGP (FRR), offered only where the backend has the bgp feature ------------------------------------
    def _frr_dir(self, router: str) -> str:
        """Where *router*'s zebra and bgpd keep their files (configuration, PID files, sockets)."""
        return f'{self.workdir}/frr/{router}'

    def _vtysh(self, router: str, *commands: str) -> Run:
        argv = ['vtysh', '--vty_socket', self._frr_dir(router)]
        for command in commands:
            argv += ['-c', command]
        return self.shell.host(router, argv)

    def _wait_for_bgp(self, speakers: dict[str, bgp.Speaker], timeout: float = 60) -> None:
        """Return once every router has installed the routes the model predicts, or fail setup: the
        simulator forwards by that model, so the two backends start the episode with the same routes."""
        topo = self.topo
        sessions = bgp.sessions(speakers, topo)
        table = bgp.converge(speakers, sessions)
        kernel = lambda prefix: 'default' if prefix == '0.0.0.0/0' else prefix  # noqa: E731  # as ip route prints it
        expected = {}
        for name in speakers:
            covered = {str(i.network) for i in topo.routers[name].interfaces} | {
                r.to for r in topo.routers[name].routes
            }
            routes = {(kernel(r.prefix), r.next_hop) for r in table.best[name].values() if r.next_hop}
            peers = {s.neighbor_address for s in sessions if s.router == name}
            expected[name] = (peers, {(to, via) for to, via in routes if to not in covered})
        deadline = time.monotonic() + timeout
        while True:
            found = {name: self._bgp_state(name) for name in speakers}
            if found == expected:
                return
            if time.monotonic() > deadline:
                wrong = {n: found[n] for n in speakers if found[n] != expected[n]}
                want = {n: expected[n] for n in wrong}
                raise RuntimeError(
                    f'setup: BGP did not settle in {timeout:.0f} s: (established neighbors, installed routes) '
                    f'are {wrong}, expected {want}'
                )
            time.sleep(0.5)

    def _bgp_state(self, router: str) -> tuple[set[str], set[tuple[str, str | None]]]:
        """The neighbors *router* has a session with, and the routes BGP installed in its kernel."""
        summary = self._vtysh(router, 'show bgp ipv4 unicast summary json')
        routes = self._host_sh(router, 'ip route show proto bgp')
        if summary.code != 0 or routes.code != 0:
            return set(), set()
        peers = {ip for ip, s in frr.states(summary.output, {}).items() if s['state'] == 'established'}
        return peers, {(r['to'], r['via']) for r in parse_routes(routes.output)}

    def _speaker(self, router: str) -> Speaker:
        speaker = frr.parse(self._vtysh(router, 'show running-config').output)
        if speaker is None:
            raise RuntimeError(f'{router} runs no BGP')
        return speaker

    def _op_bgp_summary(self, p: OnRouter) -> Result:
        speaker = self._speaker(p.host)
        received = {
            ip: frr.received_count(
                self._vtysh(p.host, f'show bgp ipv4 unicast neighbors {ip} received-routes json').output
            )
            for ip in speaker.peers
        }
        states = frr.states(self._vtysh(p.host, 'show bgp ipv4 unicast summary json').output, received)
        data = bgp.summary(speaker, states)
        return Result(ok=True, output=bgp.summary_text(p.host, data), data=data)

    def _op_bgp_routes(self, p: OnRouter) -> Result:
        rows = frr.routes(self._vtysh(p.host, 'show bgp ipv4 unicast json').output)
        return Result(ok=True, output=bgp.routes_text(rows), data={'routes': rows})

    def _op_bgp_neighbor_set(self, p: BgpNeighborSet) -> Result:
        speaker = self._speaker(p.host)
        shutdown = f'{"" if p.admin == "down" else "no "}neighbor {p.neighbor} shutdown'
        out, timed_out, code = self._vtysh(p.host, 'configure terminal', f'router bgp {speaker.asn}', shutdown)
        return self._result(out, code, timed_out, ok_text=f'{p.host}: neighbor {p.neighbor} admin {p.admin}')

    def _op_bgp_filter_add(self, p: BgpFilterChange) -> Result:
        return self._filter(p, add=True)

    def _op_bgp_filter_delete(self, p: BgpFilterChange) -> Result:
        return self._filter(p, add=False)

    def _filter(self, p: BgpFilterChange, add: bool) -> Result:
        """Rewrite the neighbor's prefix list with the prefix added or removed, then apply it."""
        peer = self._speaker(p.host).peers[p.neighbor]
        refused = list(peer.deny_in if p.direction == 'in' else peer.deny_out)
        if add and p.prefix not in refused:
            refused.append(p.prefix)
        elif not add:
            if p.prefix not in refused:
                return Result(ok=False, output=f'{p.host}: neighbor {p.neighbor} refuses no {p.prefix} {p.direction}')
            refused.remove(p.prefix)
        name = frr.list_name(p.neighbor, p.direction)
        commands = [
            'configure terminal',
            f'no ip prefix-list {name}',
            *frr.prefix_list(p.neighbor, p.direction, refused),
        ]
        out, timed_out, code = self._vtysh(
            p.host, *commands, 'end', f'clear bgp ipv4 unicast {p.neighbor} soft {p.direction}'
        )
        done = f'refuses {p.prefix} {p.direction}' if add else f'accepts {p.prefix} {p.direction} again'
        return self._result(out, code, timed_out, ok_text=f'{p.host}: neighbor {p.neighbor} {done}')

    def _op_bgp_announce_add(self, p: BgpAnnounceChange) -> Result:
        return self._announce(p, add=True)

    def _op_bgp_announce_delete(self, p: BgpAnnounceChange) -> Result:
        return self._announce(p, add=False)

    def _announce(self, p: BgpAnnounceChange, add: bool) -> Result:
        speaker = self._speaker(p.host)
        if not add and p.prefix not in speaker.announce:
            return Result(ok=False, output=f'{p.host}: does not announce {p.prefix}')
        network = f'{"" if add else "no "}network {p.prefix}'
        out, timed_out, code = self._vtysh(
            p.host, 'configure terminal', f'router bgp {speaker.asn}', 'address-family ipv4 unicast', network
        )
        done = f'announces {p.prefix}' if add else f'stopped announcing {p.prefix}'
        return self._result(out, code, timed_out, ok_text=f'{p.host}: {done}')

    def _op_host_firewall(self, p: OnHost) -> Result:
        out, _, code = self.shell.host(p.host, ['iptables', '-S'])
        rules = ovs.parse_firewall(out)
        return Result(ok=code == 0, output='\n'.join(rules) or 'no rules (policy ACCEPT)', data={'rules': rules})

    def _op_firewall_add(self, p: FirewallChange) -> Result:
        out, timed_out, code = self.shell.host(p.host, ovs.firewall_argv('-I', p.rule))
        return self._result(out, code, timed_out, ok_text=f'{p.host}: inserted {p.rule.text()}')

    def _op_firewall_delete(self, p: FirewallChange) -> Result:
        out, timed_out, code = self.shell.host(p.host, ovs.firewall_argv('-D', p.rule))
        return self._result(out, code, timed_out, ok_text=f'{p.host}: deleted {p.rule.text()}')

    def _op_interface_set(self, p: InterfaceSet) -> Result:
        argv = ['ip', 'link', 'set', 'dev', p.interface]
        if p.admin:
            argv.append(p.admin)
        if p.mtu:
            argv += ['mtu', str(p.mtu)]
        out, timed_out, code = self.shell.host(p.host, argv)
        return self._result(out, code, timed_out, ok_text=f'{p.interface}: updated')

    def _op_controller_view(self, p: ControllerView) -> Result:
        if self.onos is None:
            return Result(ok=False, output='no controller')
        device = self.topo.switches[p.switch].device_id
        return Result(ok=True, output=self.onos.view(p.resource, device, p.switch))

    def _op_probe_ping(self, p: Ping) -> Result:
        # 0.2 s apart, the shortest interval ping allows without root: the same echoes, without
        # making an agent wait a second between them
        argv = ['ping', '-c', str(p.count), '-i', '0.2', '-W', '2', p.destination]
        out, timed_out, _ = self.shell.host(p.host, argv, timeout=p.count * 3 + 5)
        m = re.search(r'(\d+) packets transmitted, (\d+) received', out)
        data = {}
        if m:
            sent, received = int(m.group(1)), int(m.group(2))
            data = {
                'sent': sent,
                'received': received,
                'loss_pct': round(100 * (sent - received) / sent) if sent else 0,
            }
        return Result(ok=not timed_out, output=out.strip(), data=data)

    def _op_probe_http(self, p: HttpProbe) -> Result:
        # HEAD with --head, not -X HEAD: with -X, curl still waits for a body and reports a partial transfer
        method = ['--head'] if p.method == 'HEAD' else []
        argv = [*CURL, '-m', '5', *method, '-w', '\nNASMA_HTTP=%{http_code} %{time_total}', '--url', p.url]
        out, _, code = self.shell.host(p.host, argv, timeout=10)
        body, _, tail = out.rpartition('\nNASMA_HTTP=')
        status, _, seconds = tail.strip().partition(' ')
        if not status.isdigit() or status == '000':
            reason = curl_error(code, out, 'timed out after 5 s')
            return Result(ok=True, output=f'{p.method} {p.url}: {reason}', data={'status': None})
        shown = f'\n{body[:300]}' if p.method == 'GET' else ''  # HEAD's output is the headers, not a body
        return Result(
            ok=True,
            output=f'{p.method} {p.url}: HTTP {status} in {seconds} s{shown}',
            data={'status': int(status), 'seconds': float(seconds) if _is_float(seconds) else None},
        )

    def _op_probe_traceroute(self, p: Traceroute) -> Result:
        out, timed_out, code = self.shell.host(
            p.host, ['traceroute', '-n', '-w', '1', '-q', '1', '-m', '8', p.destination], timeout=20
        )
        return self._result(out, code, timed_out, limit_s=20)

    def _op_shell_host(self, p: ShellHost) -> Result:
        if reason := host_command_violation(p.command):
            return Result(ok=False, output=f'Access denied: {reason}', denied_by='scope')
        out, timed_out, code = self.shell.host(p.host, sandboxed(p.command, tuple(self.topo.private_dirs)))
        return self._result(out or '(no output)', code, timed_out)

    def _op_shell_switch(self, p: ShellSwitch) -> Result:
        try:
            args = shlex.split(p.args)
        except ValueError as exc:
            return Result(ok=False, output=f'cannot parse args: {exc}')
        if not args:
            return Result(ok=False, output='args start with the command, e.g. dump-flows')
        command, rest = args[0], args[1:]
        others = set(self.topo.switches) - {p.switch}
        if p.program != 'tc' and any(a == '--' or a in others for a in rest):
            # ovs-vsctl runs whatever follows '--' as another command, on any bridge
            return Result(ok=False, output='one command on your own switch only', denied_by='scope')
        allowed = OFCTL_OPTIONS if p.program == 'ovs-ofctl' else ()
        if p.program != 'tc' and (
            options := [a for a in rest if a.startswith('-') and a.split('=', 1)[0] not in allowed]
        ):
            # ovs-ofctl takes options after its operands too, and some write files (--log-file, --pidfile)
            return Result(ok=False, output=f'options are not allowed: {" ".join(options)}', denied_by='scope')
        if p.program == 'ovs-ofctl':
            if command not in OFCTL_COMMANDS:
                return Result(
                    ok=False, output=f'ovs-ofctl command must be one of {", ".join(OFCTL_COMMANDS)}', denied_by='scope'
                )
            argv = [*ovs.OFCTL, command, p.switch, *rest]
        elif p.program == 'ovs-vsctl':
            if command not in VSCTL_COMMANDS:
                return Result(
                    ok=False, output=f'ovs-vsctl command must be one of {", ".join(VSCTL_COMMANDS)}', denied_by='scope'
                )
            if command == 'set-controller' and not all(
                re.fullmatch(r'(tcp|ssl):\d{1,3}(\.\d{1,3}){3}:\d{1,5}', a) for a in rest
            ):
                return Result(ok=False, output='set-controller takes targets like tcp:IP:PORT', denied_by='scope')
            argv = ['ovs-vsctl', '--timeout=10', command, p.switch, *rest]
        else:
            # tc <action> dev <interface> [args]: qdisc only, on the switch's own interfaces.
            if command not in TC_ACTIONS or len(rest) < 2 or rest[0] != 'dev':
                return Result(ok=False, output=f'use: <{"|".join(TC_ACTIONS)}> dev <interface> [args]')
            if rest[1] not in self.topo.interfaces(p.switch):
                return Result(ok=False, output=f'{rest[1]!r} is not an interface of {p.switch}', denied_by='scope')
            argv = ['tc', *(['-s'] if command == 'show' else []), 'qdisc', command, *rest]
        out, timed_out, code = self.shell.switch(p.switch, argv)
        return self._result(out or '(no output; exit status 0)', code, timed_out)


LEARNED = ('kernel', 'bgp')  # routes the machine made or BGP taught it, not ones its operator set


def parse_routes(text: str) -> list[dict[str, Any]]:
    """``ip route`` lines as {to, via, proto}: via None for a connected network, ``blackhole`` to discard."""
    rows = []
    for line in text.splitlines():
        words = line.split()
        if not words:
            continue
        blackhole = words[0] == 'blackhole'
        to = words[1] if blackhole else words[0]
        to = to if to == 'default' or '/' in to else f'{to}/32'  # the kernel prints a host route bare
        via = 'blackhole' if blackhole else words[words.index('via') + 1] if 'via' in words else None
        proto = words[words.index('proto') + 1] if 'proto' in words else 'boot'
        rows.append({'to': to, 'via': via, 'proto': proto})
    return rows


def route_command(to: str, via: str) -> str:
    """The ``ip route`` command that sets a static route, replacing one to the same destination."""
    target = f'blackhole {to}' if via == 'blackhole' else f'{to} via {via}'
    return f'ip route replace {target} proto static'


def setup_commands(topo: Topology, node: str) -> list[str]:
    """The commands that address a router and give a router or host its static routes (a host: the
    default route). Run inside the node, after its interfaces are up."""
    if node not in topo.routers:
        gateway = topo.hosts[node].gateway
        return [] if gateway is None else [route_command('default', gateway)]
    r = topo.routers[node]
    commands = [
        f'ip link set dev {node}-eth{i.port} address {i.mac} && ip addr add {i.ip} dev {node}-eth{i.port}'
        for i in r.interfaces
    ]
    # forward between interfaces, and add nothing the simulator lacks: no reverse-path filter, no redirects
    return [
        *commands,
        'sysctl -qw net.ipv4.ip_forward=1',
        # per interface too: the kernel takes the larger of all and the interface's own value
        *(
            f'sysctl -qw net.ipv4.conf.{k}.{key}=0'
            for k in ('all', 'default', *(f'{node}-eth{i.port}' for i in r.interfaces))
            for key in ('rp_filter', 'send_redirects')
        ),
        *(route_command(route.to, route.via) for route in r.routes),
    ]


def _netem(
    delay: float,
    rate_kbit: float | None,
    jitter: float | None = None,
    loss: float | None = None,
    corrupt: float | None = None,
    delay_set: bool = False,
) -> list[str]:
    """netem arguments; an empty list when there is nothing to set."""
    args = []
    if delay or jitter or delay_set:
        args += ['delay', f'{delay}ms'] + ([f'{jitter}ms'] if jitter else [])
    if loss:
        args += ['loss', f'{loss}%']
    if corrupt:
        args += ['corrupt', f'{corrupt}%']
    if rate_kbit:
        args += ['rate', f'{round(rate_kbit)}kbit']
    return args


NETEM_KEYS = frozenset({'limit', 'delay', 'distribution', 'loss', 'duplicate', 'corrupt', 'reorder', 'gap', 'rate'})
NETEM_KEYS |= {'slot', 'ecn', 'seed'}


def netem_settings(shown: str) -> dict[str, tuple[str, ...]] | None:
    """What a root netem in ``tc qdisc show`` is set to, as {setting: its words}: None when there is none.

    The seed is left out: some kernels and iproute2 versions print it, and it changes on every add.
    """
    words = shown.split()
    if 'netem' not in words:
        return None
    settings: dict[str, tuple[str, ...]] = {}
    key = None
    for word in words[words.index('netem') + 1 :]:
        if word in NETEM_KEYS:
            key = word
            settings[key] = ()
        elif key is not None:
            settings[key] += (word,)
    settings.pop('seed', None)
    return settings


def shaping(shown: str) -> Any:
    """A link's shaping in ``tc qdisc show``, to compare: a netem's settings, else a tbf's text; None for neither."""
    if (settings := netem_settings(shown)) is not None:
        return settings
    return qdisc_text(shown) if 'tbf' in shown.split() else None


def qdisc_text(shown: str) -> str:
    """``tc qdisc show`` as stable text: without the handles, counters and netem seed the kernel assigns."""
    text = ' '.join(shown.split())
    text = re.sub(r'(qdisc \S+) [0-9a-f]+:', r'\1', text)
    text = re.sub(r' seed \d+', '', text)
    return re.sub(r' refcnt \d+', '', re.sub(r'parent [0-9a-f]+:[0-9a-f]*', 'parent', text))


def _is_float(text: str) -> bool:
    try:
        float(text)
        return True
    except ValueError:
        return False
