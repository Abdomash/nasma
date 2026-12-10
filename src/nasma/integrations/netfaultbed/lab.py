"""The lab: routers, and the hosts linked to them, built on the testbed's machines and removed again.

The testbed runs its own switches and hosts. A topology can add nodes it does
not run: every router, and every host linked to a router. This module builds
those on the machines their ``ref`` names, next to the testbed's own network::

    python -m nasma.integrations.netfaultbed lab up TOPOLOGY
    python -m nasma.integrations.netfaultbed lab check TOPOLOGY
    python -m nasma.integrations.netfaultbed lab down

Each node gets a network namespace of its own, held by a sleeping process named
``mininet:<node>``, so the backend reaches it as it reaches a Mininet host. A link
between two lab nodes is a veth pair, and a link to a software switch becomes a port of
its bridge with the topology's port number. Addresses, routes and FRR start as on
Mininet (``setup_commands``, ``frr.start_commands``). Everything the lab starts
keeps its files under ``/run/nasma-lab``. ``state.json`` there lists what was made
on each machine, so ``down`` removes exactly that, and is safe to run twice.

The command lists are pure functions, so tests check them without a testbed. They
run through ``SshShell``, whose runner a test can swap.
"""

import asyncio
import json
import shlex
import time
from typing import Any

from ...environment import bgp
from ...environment.backends.linux import frr
from ...environment.backends.linux.operations import setup_commands
from ...environment.backends.linux.shell import COMMAND_TIMEOUT
from ...environment.controllers.onos import from_onos
from ...environment.operations import Flow
from ...environment.topology import Topology
from .backend import STOP_STARTED, NetFaultBedBackend
from .shell import SshShell

LAB = '/run/nasma-lab'
FRR_DIR = f'{LAB}/frr'
CHECK_PORT = 8080  # lab check's own web server on the service host; the episode's order service stays on its port
BLOCK_PRIORITY = 50000


class LabError(RuntimeError):
    pass


# ---- what to build: pure functions of the topology ------------------------------------------------------
def lab_nodes(topo: Topology) -> list[str]:
    """The nodes the lab builds: every router, and every host linked to one."""
    hosts = [h for h in topo.hosts if any(far.node in topo.routers for _, far in topo.neighbors(h))]
    return [*topo.routers, *hosts]


def _ref(topo: Topology, node: str) -> tuple[str, str]:
    kind = topo.switches if node in topo.switches else topo.hosts if node in topo.hosts else topo.routers
    machine, _, there = kind[node].ref.partition(':')
    return machine, there


def plan(topo: Topology) -> dict[str, dict[str, Any]]:
    """Per machine, what ``up`` makes there: the nodes, the bridge ports and the interfaces in the machine's
    namespace, and the MACs ONOS will learn. ``down`` reads it back from ``state.json``."""
    lab = lab_nodes(topo)
    out: dict[str, dict[str, Any]] = {}

    def on(machine: str) -> dict[str, Any]:
        return out.setdefault(machine, {'nodes': [], 'ports': [], 'interfaces': [], 'macs': []})

    for node in lab:
        machine, there = _ref(topo, node)
        if not there:
            raise ValueError(f'{node} needs a ref naming its machine, such as m1:{node}')
        on(machine)['nodes'].append(node)
    for link in topo.links:
        ends = [e for e in (link.a, link.b) if e.node in lab]
        if not ends:
            continue  # the testbed's own
        machines = {_ref(topo, e.node)[0] for e in (link.a, link.b)}
        if len(machines) != 1 or not _ref(topo, link.other(ends[0].node).node)[1]:
            raise ValueError(f'link {link.a}-{link.b}: a lab link joins two nodes on one machine')
        state = on(machines.pop())
        state['interfaces'] += [link.a.interface, link.b.interface]
        if len(ends) == 1:
            node, switch = ends[0], link.other(ends[0].node)
            state['ports'].append([_ref(topo, switch.node)[1], switch.interface])
            state['macs'].append(_mac(topo, node.node, node.port))
    return out


def _mac(topo: Topology, node: str, port: int) -> str:
    if node in topo.hosts:
        return topo.hosts[node].mac.lower()
    return next(i.mac for i in topo.routers[node].interfaces if i.port == port).lower()


def holder(node: str) -> str:
    """Starts *node*'s namespace, detached, so the SSH call returns and no parent keeps its name."""
    return f'mnexec -cdn python3 -c "import time; time.sleep(1e9)" mininet:{node} </dev/null >/dev/null 2>&1 &'


def wiring(topo: Topology, pids: dict[str, int]) -> dict[str, list[str]]:
    """Per machine, in its own namespace: the veth pairs, each lab end moved into its node, each switch end
    added to its bridge."""
    lab = lab_nodes(topo)
    out: dict[str, list[str]] = {}
    for link in topo.links:
        if link.a.node not in lab and link.b.node not in lab:
            continue
        commands = out.setdefault(_ref(topo, link.a.node)[0], [])
        commands.append(f'ip link add {link.a.interface} type veth peer name {link.b.interface}')
        for end in (link.a, link.b):
            if end.node in lab:
                commands.append(f'ip link set {end.interface} netns {pids[end.node]}')
            else:
                bridge = _ref(topo, end.node)[1]
                commands.append(f'ip link set {end.interface} up')
                commands.append(
                    f'ovs-vsctl add-port {bridge} {end.interface} -- set interface {end.interface} '
                    f'ofport_request={end.port}'
                )
    return out


def inside(topo: Topology, node: str) -> list[str]:
    """In *node*'s namespace: its interfaces up, a host's address and MAC, then what Mininet sets too."""
    interfaces = topo.interfaces(node)
    commands = ['ip link set lo up']
    if node in topo.hosts:
        h, first = topo.hosts[node], interfaces[0]
        commands += [
            f'ip link set dev {first} address {h.mac}',
            f'ip addr add {h.ip}/{topo.prefix_of(node)} dev {first}',
        ]
    commands += [f'ip link set {i} up' for i in interfaces]
    return commands + setup_commands(topo, node)


def teardown(state: dict[str, Any]) -> list[str]:
    """In a machine's namespace, after ``STOP_STARTED``: the holders (a testbed process never matches: its
    command line has no ``time.sleep``), the bridge ports, the interfaces left, and the lab directory."""
    holders = [r'time\.sleep.*mininet:' + node + '$' for node in state.get('nodes', [])]
    commands = [f'pkill -9 -f {shlex.quote(pattern)}' for pattern in holders]
    commands += [f'ovs-vsctl --if-exists del-port {bridge} {iface}' for bridge, iface in state.get('ports', [])]
    commands += [f'ip link del {iface} 2>/dev/null' for iface in state.get('interfaces', [])]
    return [*commands, f'rm -rf {LAB}', 'true']


def in_use(state: dict[str, Any]) -> str:
    """Prints what ``up`` would make that a machine has already: the lab directory, an interface (``down`` deletes
    what the state lists), or a process ``mininet:<node>`` (the backend would enter that one's namespace)."""
    script = f'[ -e {LAB} ] && echo {LAB}; for i in {" ".join(state["interfaces"])}; do '
    script += 'ip link show dev "$i" >/dev/null 2>&1 && echo "$i"; done; '
    script += f'for n in {" ".join(state["nodes"])}; do pgrep -f "mininet:$n\\$" >/dev/null && echo "mininet:$n"; done'
    return script + '; true'


def http_server() -> str:
    """lab check's web server, started once, its PID file in the lab directory (so down stops it). It may
    listen only seconds later: it first looks up its own name, and a lab host may have no name server in reach."""
    return (
        f'p=$(cat {LAB}/http.pid 2>/dev/null); if ! {{ [ -n "$p" ] && kill -0 "$p" 2>/dev/null; }}; then '
        f'mkdir -p {LAB}/www && echo lab > {LAB}/www/index.html && '
        f'(python3 -m http.server {CHECK_PORT} --directory {LAB}/www </dev/null >/dev/null 2>&1 & '
        f'echo $! > {LAB}/http.pid) && for i in $(seq 75); do '
        f'curl -s -o /dev/null http://127.0.0.1:{CHECK_PORT}/ && break; sleep 0.2; done; fi'
    )


def block_flow(prefix: str) -> Flow:
    """A drop of BGP toward *prefix*: the bgp_blocked scenario's rule."""
    return Flow(priority=BLOCK_PRIORITY, match={'tcp_dst': 179, 'ip_dst': prefix}, actions=['drop'])


# ---- running them -------------------------------------------------------------------------------------------
class Lab:
    """The lab on the testbed, through the backend's SSH shell and ONOS client (*options*: the backend's)."""

    def __init__(self, topology: Topology | None = None, **options: Any):
        self.b = b = NetFaultBedBackend(**options)
        if b.settings.frr_dir != FRR_DIR:
            raise LabError(f"set frr_dir: {FRR_DIR} in the settings: the lab keeps its routers' files there")
        self.topology = b.topology = topology
        b.ssh = b.shell = SshShell(b.settings.ssh, topology, b.runner)

    @property
    def topo(self) -> Topology:
        assert self.topology is not None, 'this lab command needs the topology'
        return self.topology

    def _on(self, machine: str, commands: list[str], input: bytes | None = None) -> str:
        out, timed_out, code = self.b.ssh.on(machine, ['sh', '-c', ' && '.join(commands)], COMMAND_TIMEOUT, input)
        if code != 0 or timed_out:
            raise LabError(f'{machine}: {out.strip()[:300] or f"exit {code}"}')
        return out

    def _inside(self, node: str, commands: list[str]) -> None:
        out, timed_out, code = self.b._host_sh(node, ' && '.join(commands))
        if code != 0 or timed_out:
            raise LabError(f'{node}: {out.strip()[:300] or f"exit {code}"}')

    def _pid(self, node: str, wait: float = 5) -> int:
        deadline = time.monotonic() + wait
        while True:
            try:
                return self.b.ssh.pid(node)
            except RuntimeError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)

    async def up(self) -> str:
        topo, b = self.topo, self.b
        if (busy := await b.orchestrator.busy()) != 'idle':
            raise LabError(f'the testbed is busy: {busy}')
        plans = plan(topo)
        for machine, state in plans.items():
            if found := self._on(machine, [in_use(state)]).split():
                raise LabError(f'{machine} has {", ".join(found)} already: run lab down, or rename the nodes')
        for machine, state in plans.items():
            self._on(machine, [f'mkdir -p {FRR_DIR}', f'cat > {LAB}/state.json'], json.dumps(state).encode())
        nodes = lab_nodes(topo)
        for node in nodes:
            self._on(b.ssh.machine_of(node), [holder(node)])
        pids = {node: self._pid(node) for node in nodes}
        for machine, commands in wiring(topo, pids).items():
            self._on(machine, commands)
        for node in nodes:
            self._inside(node, inside(topo, node))
        for router, speaker in bgp.speakers(topo).items():
            folder = b._frr_dir(router)
            await b.write_file(router, f'{folder}/zebra.conf', f'hostname {router}\n')
            await b.write_file(router, f'{folder}/bgpd.conf', frr.bgpd_conf(speaker))
            self._inside(router, frr.start_commands(folder))
        return f'up on {", ".join(sorted(plans))}: {", ".join(nodes)}'

    async def check(self) -> list[tuple[str, bool, str]]:
        """(what, ok, detail): the namespaces, BGP as the model predicts, and HTTP from the customer to the service."""
        topo, b, rows = self.topo, self.b, []
        for node in lab_nodes(topo):
            try:
                rows.append((node, True, f'PID {self._pid(node, wait=0)} on {b.ssh.machine_of(node)}'))
            except RuntimeError as exc:
                rows.append((node, False, str(exc)))
        if speakers := bgp.speakers(topo):
            try:
                await asyncio.to_thread(b._wait_for_bgp, speakers, 20)
                rows.append(('bgp', True, 'sessions established, routes as the model predicts'))
            except RuntimeError as exc:
                rows.append(('bgp', False, str(exc).removeprefix('setup: ')))
        if topo.customer and topo.service:
            self._inside(topo.service, [http_server()])
            url = f'http://{topo.hosts[topo.service].ip}:{CHECK_PORT}/'
            r = await b.http(topo.customer, 'GET', url, timeout=3)
            detail = f'GET {url} from {topo.customer}: ' + (f'HTTP {r.status}' if r.status else r.error or 'no answer')
            rows.append(('http', r.status == 200, detail))
        return rows

    async def down(self) -> str:
        b, macs, done = self.b, set(), []
        for machine in b.ssh.machines:
            shown = b.ssh.on(machine, ['sh', '-c', f'cat {LAB}/state.json 2>/dev/null; true'], 15).output
            try:
                state = json.loads(shown)
            except ValueError:
                state = {}
            b.ssh.on(machine, ['sh', '-c', STOP_STARTED, 'nasma-stop', LAB], 15)
            self._on(machine, ['; '.join(teardown(state))])
            macs |= set(state.get('macs', []))
            if state:
                done.append(machine)
        if macs:
            await asyncio.to_thread(b.controller.purge, [], macs)  # the hosts ONOS learned from our interfaces
        return f'removed the lab from {", ".join(done)}' if done else 'no lab was up'

    async def bgp_block(self, on: bool, switch: str, prefix: str) -> str:
        b, device = self.b, self.topo.switches[switch].device_id
        if (busy := await b.orchestrator.busy()) != 'idle':
            raise LabError(f'the testbed is busy: {busy}')
        flow = block_flow(prefix)
        if on:
            flow_id = b.controller.add_flow(device, b.app, flow, b.flow_table(switch))
            return f'{switch}: added ONOS flow {flow_id}: {flow.text()}'
        blocks = [r for r in b.controller.flows(device) if r.get('appId') == b.app and _is_block(from_onos(r), flow)]
        for rule in blocks:
            b.controller.delete_flow(device, str(rule['id']))
        return f'{switch}: deleted {len(blocks)} BGP blocks: ' + '; '.join(from_onos(r).text() for r in blocks)


def _is_block(rule: Flow, block: Flow) -> bool:
    """Whether *rule*, as ONOS shows it, is *block*: the same priority, BGP port, destination and drop."""
    m = rule.match
    return (
        rule.priority == block.priority
        and rule.actions == ['drop']
        and m.get('tcp_dst') == 179
        and str(m.get('ip_dst')) == str(block.match['ip_dst']).removesuffix('/32')
    )
