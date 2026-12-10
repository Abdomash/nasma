"""An in-memory network: the reference backend for tests and dry runs.

It models what agents can observe and change: port state and MTU, flow tables
(with priorities, matches and actions), controller connections and fail mode,
queueing disciplines, host interfaces and packet filters, and the order service.
A packet is walked hop by hop through the switches' flow tables; a table miss
forwards along the shortest working path (as a learning switch, or as ONOS's
reactive forwarding while the switch is connected), or drops in secure fail mode
without a controller. In standalone fail mode, a switch whose controller is set but
unreachable ignores its flows and forwards everything, as Open vSwitch fails open.

Where organizations meet at routers, a packet crosses one network at a time: the
sender picks the next hop by longest prefix match (connected networks, static
routes, a host's gateway), walks the switches to that hop's interface, and a router
repeats this until the destination, decrementing the TTL. As on Linux, setting an
interface down removes the static routes through it.

It needs no root and runs no commands, so whole episodes, including agents and
scoring, run in unit tests in seconds. It is a model, not an emulator: no ARP,
no TCP, no timing beyond configured delays. Its results report the seconds it
modelled, whatever ``time_scale`` (at most 1) waited, so a verdict does not depend on it.

Random draws (loss, jitter) come from two streams: the evaluator's traffic has
its own, so the agents' probes never shift what the workloads meet.
"""

import asyncio
import ipaddress
import json
import random
import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field

from .. import bgp
from ..operations import (
    OPERATIONS,
    BgpAnnounceChange,
    BgpFilterChange,
    BgpNeighborSet,
    ControllerSet,
    ControllerView,
    FailModeSet,
    FirewallChange,
    FirewallRule,
    Flow,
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
    Traceroute,
    covers,
    match_number,
)
from ..topology import Topology
from .base import Backend, Capabilities, Check, Control, HttpResult

PROTO_NUMBERS = {'icmp': 1, 'tcp': 6, 'udp': 17}


@dataclass
class Packet:
    src_ip: str
    dst_ip: str
    protocol: str  # tcp | udp | icmp
    sport: int = 0
    dport: int = 0
    size: int = 600
    dscp: int = 0
    src_mac: str = ''
    dst_mac: str = ''


@dataclass
class Path:
    ok: bool
    reason: str = ''
    delay_ms: float = 0.0
    loss: float = 0.0  # probability the packet is lost
    hops: list[str] = field(default_factory=list)
    rejected: bool = False  # refused by a REJECT rule (an immediate error rather than a timeout)
    routers: list[tuple[str, str]] = field(default_factory=list)  # (router, address) crossed, for traceroute


@dataclass(frozen=True)
class L3Iface:
    """An addressed interface of a host or router."""

    port: int
    address: str
    network: ipaddress.IPv4Network
    mac: str


@dataclass(frozen=True)
class RouteEntry:
    to: ipaddress.IPv4Network
    via: str | None  # next hop; None: the destination is on this network; 'blackhole': discard
    port: int | None
    proto: str  # kernel (connected) | static | bgp


@dataclass
class Iface:
    admin: bool = True
    mtu: int = 1500
    rx: int = 0
    tx: int = 0
    dropped: int = 0


class SimOptions(BaseModel):
    model_config = ConfigDict(extra='forbid')
    # at most 1: waiting longer than the modelled seconds would space probes past the scoring gap
    time_scale: float = Field(
        default=1.0, ge=0, le=1, description='multiplies simulated delays before waiting, from 0 (never wait) to 1'
    )


ORDER_ID = re.compile(r'^[A-Za-z0-9_.-]{1,64}$')  # what order_service.py accepts


class SimBackend(Backend):
    name = 'sim'
    modelled_time = True

    def __init__(self, *, control: Control | None = None, seed: int = 0, **options: Any):
        super().__init__(control)
        self.rng = random.Random(seed)  # the evaluator's traffic (http)
        self.probes = random.Random(f'{seed}:probes')  # everything else: the operations agents call
        self.time_scale = SimOptions.model_validate(options).time_scale
        self.running = False

    # ---- lifecycle -------------------------------------------------------------------------
    async def up(self, topology: Topology, control: Control) -> None:
        self.topology, self.control = topology, control
        self.ifaces: dict[tuple[str, int], Iface] = {}
        for link in topology.links:
            for end in (link.a, link.b):
                self.ifaces[(end.node, end.port)] = Iface()
        onos = control.kind == 'onos'
        self.flows: dict[str, list[Flow]] = {}
        self.controller: dict[str, str | None] = {}
        self.fail_mode: dict[str, str] = {}
        for s in topology.switches:
            if onos:
                self.flows[s] = [
                    Flow(priority=40000, match={'protocol': 'arp'}, actions=['controller'], cookie='0x10000000000000'),
                    Flow(priority=5, match={'protocol': 'ip'}, actions=['controller'], cookie='0x10000000000000'),
                ]
            else:
                self.flows[s] = [Flow(priority=0, actions=['normal'], cookie='0x0')]
            self.controller[s] = control.target
            self.fail_mode[s] = 'secure' if onos else 'standalone'
        self.qdiscs: dict[str, dict[str, Any]] = {}
        self.firewall: dict[str, list[FirewallRule]] = {n: [] for n in [*topology.hosts, *topology.routers]}
        # addressed interfaces by port: a router's, and a host's first link
        self.l3: dict[str, dict[int, L3Iface]] = {n: self._addressed(n) for n in [*topology.hosts, *topology.routers]}
        # static routes by node: a router's, and a routed host's default route; to -> via
        self.static: dict[str, dict[str, str]] = {n: {} for n in self.l3}
        for name, r in topology.routers.items():
            self.static[name] = {route.to: route.via for route in r.routes}
        for name, h in topology.hosts.items():
            if h.gateway is not None:
                self.static[name]['default'] = h.gateway
        self.bgp = bgp.speakers(topology)
        self._table: bgp.Table | None = None  # computed on demand, dropped by every change
        self.services: dict[str, dict[str, Any]] = {}
        self.files: dict[tuple[str, str], str] = {}
        self.running = True

    async def down(self) -> dict[str, Any]:
        self.running = False
        return {}

    def capabilities(self) -> Capabilities:
        ops = self.implemented()
        features = {'http', 'service:orders', 'files', 'netem', 'routers', 'bgp'}
        missing = {
            'exec': 'the simulator runs no commands',
            'k6': 'the simulator cannot run k6',
            'iperf3': 'the simulator cannot run iperf3',
        }
        if self.control.kind == 'onos':
            features.add('onos')
        else:
            missing['onos'] = 'no controller: control is standalone'
        return Capabilities(operations=ops, features=features, missing=missing)

    async def doctor(self) -> list[Check]:
        return [Check(name='simulator', ok=True, detail='in-memory, nothing to install')]

    # ---- forwarding model -------------------------------------------------------------------------
    @property
    def topo(self) -> Topology:
        assert self.topology is not None, 'backend is not up'
        return self.topology

    def _addressed(self, node: str) -> dict[int, L3Iface]:
        topo = self.topo
        if node in topo.routers:
            return {i.port: L3Iface(i.port, i.address, i.network, i.mac) for i in topo.routers[node].interfaces}
        h, ports = topo.hosts[node], topo.ports(node)
        if not ports:
            return {}
        network = ipaddress.IPv4Interface(f'{h.ip}/{topo.prefix_of(node)}').network
        return {ports[0]: L3Iface(ports[0], h.ip, network, h.mac)}

    def _working(self, node: str) -> list[L3Iface]:
        """*node*'s addressed interfaces that can carry routes: on Linux a down interface takes its routes
        with it. (A flat topology keeps its walk as it was: one subnet, so the walk says which port is down.)"""
        return [i for i in self.l3[node].values() if self.ifaces[(node, i.port)].admin or not self.topo.routed]

    def _iface_for(self, node: str, ip: str) -> L3Iface | None:
        """*node*'s working interface whose network holds *ip*."""
        address = ipaddress.ip_address(ip)
        return next((i for i in self._working(node) if address in i.network), None)

    def routes(self, node: str) -> list[RouteEntry]:
        """*node*'s routing table: connected networks, static routes, then what BGP taught it."""
        out = [RouteEntry(i.network, None, i.port, 'kernel') for i in self._working(node)]
        for to, via in self.static[node].items():
            network = ipaddress.IPv4Network('0.0.0.0/0' if to == 'default' else to)
            iface = None if via == 'blackhole' else self._iface_for(node, via)
            if via == 'blackhole' or iface is not None:
                out.append(RouteEntry(network, via, iface.port if iface else None, 'static'))
        if node in self.bgp:
            for route in self.table().best[node].values():
                if route.next_hop is not None and (iface := self._iface_for(node, route.next_hop)) is not None:
                    out.append(RouteEntry(ipaddress.IPv4Network(route.prefix), route.next_hop, iface.port, 'bgp'))
        return out

    def table(self) -> bgp.Table:
        """What BGP has settled on, given the configuration and what the network lets through now."""
        if self._table is None:
            self._table = bgp.converge(self.bgp, bgp.sessions(self.bgp, self.topo, self._session_gets_through))
        return self._table

    def _session_gets_through(self, router: str, address: str, neighbor: str, neighbor_address: str) -> bool:
        """Whether a BGP connection gets through between two routers. Either side may open it, and one
        TCP connection carries the session both ways, so the answer is the same from both ends."""
        a, b = (router, address), (neighbor, neighbor_address)
        return self._connects(a, b) or self._connects(b, a)

    def _connects(self, client: tuple[str, str], server: tuple[str, str]) -> bool:
        """Whether *client* can open a TCP connection to *server*'s port 179: its packets get there and the
        replies get back. Counts nothing and draws nothing: looking at routing state must not change it."""
        ends = [(*client, 40179), (*server, 179)]
        for (src, src_ip, sport), (dst, dst_ip, dport) in (ends, ends[::-1]):
            packet = Packet(src_ip, dst_ip, 'tcp', sport, dport, size=100)
            if self._firewall_blocks(src, 'OUTPUT', packet) or self._firewall_blocks(dst, 'INPUT', packet):
                return False
            out, into = self._port_of(src, src_ip), self._port_of(dst, dst_ip)
            packet.src_mac, packet.dst_mac = self._mac((src, out)), self._mac((dst, into))
            if not self._segment(src, out, (dst, into), packet, Path(ok=False), dry=True):
                return False
        return True

    def _port_of(self, node: str, address: str) -> int:
        return next(i.port for i in self.l3[node].values() if i.address == address)

    def lookup(self, node: str, ip: str) -> RouteEntry | None:
        """The route *node* uses toward *ip*: the longest prefix, then connected before static before BGP."""
        address = ipaddress.ip_address(ip)
        order = {'kernel': 0, 'static': 1, 'bgp': 2}
        matches = [r for r in self.routes(node) if address in r.to]
        return min(matches, key=lambda r: (-r.to.prefixlen, order[r.proto]), default=None)

    def source_ip(self, node: str, destination: str) -> str:
        """The address a packet from *node* toward *destination* leaves with: a host's own, a router's
        egress interface's."""
        if _loopback(destination):
            return '127.0.0.1'
        interfaces = self.l3[node]
        if node in self.topo.hosts or self.topo.address_owner(destination) is None:  # nowhere: any will do
            return self.topo.hosts[node].ip if node in self.topo.hosts else next(iter(interfaces.values())).address
        route = self.lookup(node, destination)
        return interfaces[route.port if route and route.port in interfaces else next(iter(interfaces))].address

    def connected(self, switch: str) -> bool:
        target = self.controller.get(switch)
        return self.control.kind == 'onos' and target is not None and target == self.control.target

    def _link_usable(self, node: str, port: int) -> tuple[str, int] | None:
        """The far end of the link at *node*:*port*, if both ends are administratively up."""
        link = self.topo.link_at(node, port)
        if link is None:
            return None
        far = link.b if (link.a.node, link.a.port) == (node, port) else link.a
        if not self.ifaces[(node, port)].admin or not self.ifaces[(far.node, far.port)].admin:
            return None
        return far.node, far.port

    def _shortest_port(self, switch: str, target: tuple[str, int | None], came_from: int) -> int | None:
        """First port on a working shortest path from *switch* to *target* (reactive or learning)."""
        queue: deque[tuple[str, int | None]] = deque([(switch, None)])
        seen = {switch}
        while queue:
            node, first = queue.popleft()
            for port, _ in self.topo.neighbors(node):
                if node == switch and port == came_from and len(self.topo.ports(switch)) > 1:
                    continue
                far = self._link_usable(node, port)
                if far is None:
                    continue
                far_node, far_port = far
                hop = first if first is not None else port
                if far_node == target[0] and target[1] in (None, far_port):
                    return hop
                if far_node in seen or far_node not in self.topo.switches:
                    continue
                seen.add(far_node)
                queue.append((far_node, hop))
        return None

    @staticmethod
    def _in(ip: str, spec: str) -> bool:
        try:
            return ipaddress.ip_address(ip) in ipaddress.ip_network(spec, strict=False)
        except ValueError:
            return False

    def _matches(self, flow: Flow, packet: Packet, in_port: int) -> bool:
        m = flow.match
        proto = m.get('protocol')
        if proto == 'arp':
            return False  # data packets only
        if proto in ('tcp', 'udp', 'icmp') and packet.protocol != proto:
            return False
        if 'ip_proto' in m and match_number('ip_proto', m['ip_proto']) != PROTO_NUMBERS.get(packet.protocol):
            return False
        if 'eth_type' in m and match_number('eth_type', m['eth_type']) != 0x0800:
            return False
        if 'in_port' in m and match_number('in_port', m['in_port']) != in_port:
            return False
        if 'ip_src' in m and not self._in(packet.src_ip, str(m['ip_src'])):
            return False
        if 'ip_dst' in m and not self._in(packet.dst_ip, str(m['ip_dst'])):
            return False
        if 'ip_dscp' in m and match_number('ip_dscp', m['ip_dscp']) != packet.dscp:
            return False
        if 'eth_src' in m and str(m['eth_src']).lower() != packet.src_mac:
            return False
        if 'eth_dst' in m and str(m['eth_dst']).lower() != packet.dst_mac:
            return False
        for key, value in (('tcp_src', packet.sport), ('tcp_dst', packet.dport)):
            if key in m and (packet.protocol != 'tcp' or match_number(key, m[key]) != value):
                return False
        for key, value in (('udp_src', packet.sport), ('udp_dst', packet.dport)):
            if key in m and (packet.protocol != 'udp' or match_number(key, m[key]) != value):
                return False
        return True

    def _firewall_blocks(self, host: str, chain: str, packet: Packet) -> FirewallRule | None:
        for rule in self.firewall.get(host, []):
            if rule.chain != chain:
                continue
            if rule.protocol and rule.protocol != packet.protocol:
                continue
            if rule.source and not self._in(packet.src_ip, rule.source):
                continue
            if rule.destination and not self._in(packet.dst_ip, rule.destination):
                continue
            if rule.dport and rule.dport != packet.dport:
                continue
            return None if rule.action == 'ACCEPT' else rule
        return None

    def _egress(
        self, node: str, port: int, path: Path, packet: Packet, dry: bool = False, rng: random.Random | None = None
    ) -> bool:
        iface = self.ifaces[(node, port)]
        if packet.size > iface.mtu:
            if not dry:
                iface.dropped += 1
            path.reason = f'{node}-eth{port}: packet larger than MTU {iface.mtu}'
            return False
        q = self.qdiscs.get(f'{node}-eth{port}')
        if dry:  # only what is certain: a connection does not survive losing every packet
            return not q or max(q.get('loss_pct') or 0, q.get('corrupt_pct') or 0) < 100
        iface.tx += 1
        link = self.topo.link_at(node, port)  # its own shaping, as Mininet gives each end, then any impairment
        rates = [q.get('rate_kbit') if q else None, link.rate_mbit * 1000 if link and link.rate_mbit else None]
        path.delay_ms += (link.delay_ms or 0) if link else 0
        if q:
            path.delay_ms += (q.get('delay_ms') or 0) + (rng or self.probes).uniform(0, q.get('jitter_ms') or 0)
            for key in ('loss_pct', 'corrupt_pct'):
                p = (q.get(key) or 0) / 100
                path.loss = 1 - (1 - path.loss) * (1 - p)
        if rate := min((r for r in rates if r), default=None):
            path.delay_ms += 4000 * 8 / rate  # a small transaction's bytes, in ms
        return True

    def walk(self, src: str, packet: Packet, rng: random.Random | None = None) -> Path:
        """Send *packet* from the host or router *src*, one network at a time, to whoever has its address."""
        topo = self.topo
        path = Path(ok=False, hops=[src])
        dst = self._receiver(src, packet.dst_ip)
        if dst is None:
            path.reason = f'no host has {packet.dst_ip}'
            return path
        if (rule := self._firewall_blocks(src, 'OUTPUT', packet)) is not None:
            path.reason, path.rejected = f'{src}: firewall {rule.text()}', rule.action == 'REJECT'
            return path
        if dst == src:  # loopback or its own address: delivered inside the machine
            if (rule := self._firewall_blocks(src, 'INPUT', packet)) is not None:
                path.reason, path.rejected = f'{src}: firewall {rule.text()}', rule.action == 'REJECT'
                return path
            path.ok = True
            return path
        if not topo.ports(src):
            path.reason = f'{src} has no link'
            return path
        node = src
        for ttl in range(64, 0, -1):
            route = self.lookup(node, packet.dst_ip)
            if route is None:
                path.reason = f'{node}: no route to {packet.dst_ip}'
                return path
            if route.via == 'blackhole':
                path.reason = f'{node}: route {route.to} discards it (blackhole)'
                return path
            assert route.port is not None
            hop = topo.address_owner(route.via or packet.dst_ip)
            if hop is None:
                path.reason = f'{node}: next hop {route.via} does not answer'
                return path
            out = self.l3[node][route.port]
            packet.src_mac = out.mac
            packet.dst_mac = self._mac(hop)
            if not self._segment(node, route.port, hop, packet, path, rng=rng):
                return path
            node = hop[0]
            if node == dst:
                if (rule := self._firewall_blocks(node, 'INPUT', packet)) is not None:
                    path.reason, path.rejected = f'{node}: firewall {rule.text()}', rule.action == 'REJECT'
                    return path
                path.ok = True
                return path
            if node not in topo.routers:
                path.reason = f'delivered to {node}, not {dst}'
                return path
            if ttl == 1:
                path.reason = f'{node}: TTL exceeded (a routing loop)'
                return path
            path.routers.append((node, route.via))  # type: ignore[arg-type]  # not the destination: a next hop
        path.reason = 'routing loop'
        return path

    def _receiver(self, sender: str, ip: str) -> str | None:
        """The node a packet from *sender* to *ip* is delivered to: *sender* itself for a loopback address."""
        if _loopback(ip):
            return sender
        owner = self.topo.address_owner(ip)
        return owner[0] if owner else None

    def _mac(self, hop: tuple[str, int | None]) -> str:
        node, port = hop
        if port is None:
            return self.topo.hosts[node].mac
        return self.l3[node][port].mac

    def _segment(
        self,
        node: str,
        out_port: int,
        target: tuple[str, int | None],
        packet: Packet,
        path: Path,
        dry: bool = False,
        rng: random.Random | None = None,
    ) -> bool:
        """Carry *packet* from *node*'s port across the switches to *target* (a node, and a router's port).
        A *dry* walk counts nothing and draws nothing: it only asks whether the packet would get there."""
        topo = self.topo
        for _ in range(64):
            if not self.ifaces[(node, out_port)].admin:
                path.reason = f'{node}-eth{out_port} is down'
                return False
            if not self._egress(node, out_port, path, packet, dry, rng):
                return False
            far = self._link_usable(node, out_port)
            if far is None:
                path.reason = f'link at {node}-eth{out_port} is down'
                return False
            node, in_port = far
            if not dry:
                self.ifaces[(node, in_port)].rx += 1
            path.hops.append(node)
            if node not in topo.switches:
                if node == target[0] and target[1] in (None, in_port):
                    return True
                path.reason = f'delivered to {node}, not {target[0]}'
                return False
            next_port = self._forward(node, in_port, packet, target, path, dry)
            if next_port is None:
                return False
            out_port = next_port
        path.reason = 'forwarding loop'
        return False

    def _forward(
        self, switch: str, in_port: int, packet: Packet, target: tuple[str, int | None], path: Path, dry: bool = False
    ) -> int | None:
        flows = sorted(self.flows[switch], key=lambda f: -f.priority)
        flow = next((f for f in flows if self._matches(f, packet, in_port)), None)
        connected = self.connected(switch)
        controller = self.controller.get(switch)
        standalone = self.fail_mode[switch] == 'standalone'
        if controller is not None and not connected and standalone:
            # OVS fails open: a hidden flow (priority 0xf0f0f0, above any OpenFlow priority) sends
            # everything to the learning switch until the controller is back.
            flow, actions = None, ['normal']
        elif flow is None:
            if connected or standalone:
                actions = ['normal']
            else:
                lost = 'no controller' if controller is None else 'controller unreachable'
                path.reason = f'{switch}: table miss with {lost} (fail mode {self.fail_mode[switch]})'
                return None
        else:
            if not dry:
                flow.packets = (flow.packets or 0) + 1
            actions = flow.actions
        for action in actions:
            name, _, arg = action.partition(':')
            if name == 'set_dscp':
                packet.dscp = int(arg)
                continue
            if name == 'drop':
                path.reason = f'{switch}: dropped by flow {flow.text() if flow else ""}'.strip()
                return None
            if name == 'output':
                port = int(arg)
                if port not in self.topo.ports(switch):
                    path.reason = f'{switch}: flow outputs to port {port}, which does not exist'
                    return None
                return port
            if name == 'controller' and not connected:
                path.reason = f'{switch}: sent to the controller, but it is not connected'
                return None
            if name in ('normal', 'flood', 'controller'):
                port = self._shortest_port(switch, target, in_port)
                if port is None:
                    path.reason = f'{switch}: no working path toward {target[0]}'
                return port
        path.reason = f'{switch}: flow has no output action'
        return None

    def round_trip(self, src_host: str, packet: Packet, rng: random.Random | None = None) -> tuple[Path, Path]:
        forward = self.walk(src_host, packet, rng)
        if not forward.ok:
            return forward, Path(ok=False, reason='no forward path')
        dst = self._receiver(src_host, packet.dst_ip) or ''
        reply = Packet(
            src_ip=packet.dst_ip,
            dst_ip=packet.src_ip,
            protocol=packet.protocol,
            sport=packet.dport,
            dport=packet.sport,
            size=packet.size,
        )
        return forward, self.walk(dst, reply, rng)

    async def _wait(self, seconds: float) -> None:
        if self.time_scale > 0 and seconds > 0:
            await asyncio.sleep(seconds * self.pace * self.time_scale)

    # ---- evaluator primitives ------------------------------------------------------------------------
    async def http(
        self, host: str, method: str, url: str, body: dict[str, Any] | None = None, timeout: float = 3.0
    ) -> HttpResult:
        parsed = urlparse(url)
        ip, port = parsed.hostname or '', _port(parsed)
        packet = Packet(self.source_ip(host, ip), ip, 'tcp', sport=40000 + self.rng.randrange(20000), dport=port)
        forward, reply = self.round_trip(host, packet, self.rng)
        if not (forward.ok and reply.ok):
            failed = forward if not forward.ok else reply
            if failed.rejected:
                return HttpResult(status=None, error=f'connection refused ({failed.reason})', seconds=0.01)
            await self._wait(timeout)
            return HttpResult(status=None, error=f'timed out ({failed.reason})', seconds=timeout)
        seconds = 2 * (forward.delay_ms + reply.delay_ms) / 1000 + 0.002
        lost = self.rng.random() < 1 - (1 - forward.loss) * (1 - reply.loss)
        if lost or seconds > timeout:
            await self._wait(timeout)
            return HttpResult(status=None, error='timed out (packets lost or delayed)', seconds=timeout)
        await self._wait(seconds)
        service = self.services.get(self._receiver(host, ip) or '')
        if service is None or service['port'] != port:
            return HttpResult(status=None, error='connection refused (nothing listening)', seconds=seconds)
        if parsed.scheme == 'https':
            return HttpResult(status=None, error=f'TLS handshake failed ({PLAIN})', seconds=seconds)
        status, text = _orders(service, 'GET' if method == 'HEAD' else method, parsed.path, body)
        return HttpResult(status=status, body='' if method == 'HEAD' else text, seconds=seconds)

    async def start_service(self, host: str, service: str) -> None:
        if service != 'orders':
            raise NotImplementedError(f'the simulator has no service {service!r}')
        self.services[host] = {'name': 'orders', 'port': self.topo.service_port, 'orders': {}}

    async def service_state(self, host: str, service: str) -> dict[str, Any]:
        state = self.services.get(host)
        if state is None:
            return {}
        return {'order_ids': sorted(state['orders'])}

    async def write_file(self, host: str, path: str, content: str) -> None:
        self.files[(host, path)] = content

    async def snapshot(self, node: str) -> str:
        topo = self.topo
        lines = []
        if node in topo.switches:
            for f in sorted(self.flows[node], key=lambda f: (-f.priority, f.text())):
                lines.append('flow ' + f.model_copy(update={'packets': None}).text())
            for p in topo.ports(node):
                i = self.ifaces[(node, p)]
                lines.append(f'port {p} admin={"up" if i.admin else "down"} mtu={i.mtu}')
            lines.append(f'controller {self.controller[node]} fail_mode {self.fail_mode[node]}')
        else:
            for p in topo.ports(node):
                i = self.ifaces[(node, p)]
                lines.append(f'interface {node}-eth{p} admin={"up" if i.admin else "down"} mtu={i.mtu}')
            lines += [f'firewall {r.text()}' for r in self.firewall[node]]
            # what the operator configured (a routed host's gateway too), not what the network taught it
            lines += [f'route {to} via {via}' for to, via in sorted(self.static[node].items())]
            lines += self.bgp[node].lines() if node in self.bgp else []
        for iface in topo.interfaces(node):
            if iface in self.qdiscs:
                lines.append(f'qdisc {iface} {json.dumps(self.qdiscs[iface], sort_keys=True)}')
        return '\n'.join(lines)

    # ---- operations --------------------------------------------------------------------------------------
    async def apply(self, operation: str, params: Params) -> Result:
        handler = getattr(self, '_op_' + operation.replace('.', '_'), None)
        if handler is None:
            return Result(ok=False, output=f'{operation} is not implemented by the simulator')
        if OPERATIONS[operation].writes:  # any change may change what BGP learns: work it out again when asked
            self._table = None
        return handler(params)

    def _port_lines(self, switch: str) -> tuple[str, list[dict[str, Any]]]:
        rows = []
        for p in self.topo.ports(switch):
            i = self.ifaces[(switch, p)]
            link_up = self._link_usable(switch, p) is not None
            rows.append(
                dict(
                    port=p,
                    name=f'{switch}-eth{p}',
                    admin='up' if i.admin else 'down',
                    link='up' if link_up else 'down',
                    mtu=i.mtu,
                    rx_packets=i.rx,
                    tx_packets=i.tx,
                    dropped=i.dropped,
                )
            )
        text = '\n'.join(
            f'port {r["port"]} ({r["name"]}): admin={r["admin"]} link={r["link"]} mtu={r["mtu"]} '
            f'rx_packets={r["rx_packets"]} tx_packets={r["tx_packets"]} dropped={r["dropped"]}'
            for r in rows
        )
        return text, rows

    def _op_switch_ports(self, p: OnSwitch) -> Result:
        text, rows = self._port_lines(p.switch)
        return Result(ok=True, output=text, data={'ports': rows})

    def _op_switch_flows(self, p: FlowsRead) -> Result:
        flows = [
            f
            for f in sorted(self.flows[p.switch], key=lambda f: -f.priority)
            if p.cookie is None or _same_cookie(f.cookie, p.cookie)
        ]
        return Result(
            ok=True,
            output='\n'.join(f.text() for f in flows) or 'no flows',
            data={'flows': [f.model_dump(exclude_none=True) for f in flows]},
        )

    def _op_switch_config(self, p: OnSwitch) -> Result:
        data = {
            'controller': self.controller[p.switch],
            'fail_mode': self.fail_mode[p.switch],
            'connected': self.connected(p.switch),
        }
        return Result(
            ok=True,
            output=f'controller: {data["controller"] or "none"}\nfail_mode: '
            f'{data["fail_mode"]}\nconnected: {str(data["connected"]).lower()}',
            data=data,
        )

    def _op_switch_qdiscs(self, p: OnSwitch) -> Result:
        found = {i: self.qdiscs[i] for i in self.topo.interfaces(p.switch) if i in self.qdiscs}
        design = []
        for port in self.topo.ports(p.switch):
            link = self.topo.link_at(p.switch, port)
            if link and (link.delay_ms or link.rate_mbit):
                shaping = {'delay_ms': link.delay_ms, 'rate_kbit': link.rate_mbit * 1000 if link.rate_mbit else None}
                design.append(f'{p.switch}-eth{port}: {_qdisc_text(shaping)}')
        text = '\n'.join(f'{i}: {_qdisc_text(q)}' for i, q in found.items())
        text = text or ('no impairments' if design else 'no queueing disciplines')
        if design:
            text += "\nThe links' own shaping, part of the network's design:\n" + '\n'.join(design)
        return Result(ok=True, output=text, data={'qdiscs': found})

    def _op_port_set(self, p: PortSet) -> Result:
        iface = self.ifaces[(p.switch, p.port)]
        if p.admin is not None:
            iface.admin = p.admin == 'up'
        if p.mtu is not None:
            iface.mtu = p.mtu
        return Result(
            ok=True, output=f'{p.switch} port {p.port}: admin={"up" if iface.admin else "down"} mtu={iface.mtu}'
        )

    def _op_flow_add(self, p: FlowAdd) -> Result:
        flow = p.flow.model_copy(update={'packets': 0})
        self.flows[p.switch] = [
            f
            for f in self.flows[p.switch]
            if not (f.priority == flow.priority and covers(f.match, flow.match) and covers(flow.match, f.match))
        ]
        self.flows[p.switch].append(flow)
        return Result(ok=True, output=f'added on {p.switch}: {flow.text()}')

    def _op_flow_delete(self, p: FlowDelete) -> Result:
        def doomed(f: Flow) -> bool:
            if p.all:
                return True
            if p.cookie is not None and not _same_cookie(f.cookie, p.cookie):
                return False
            return p.match is None or covers(p.match, f.match)

        before = len(self.flows[p.switch])
        self.flows[p.switch] = [f for f in self.flows[p.switch] if not doomed(f)]
        return Result(ok=True, output=f'deleted {before - len(self.flows[p.switch])} flows on {p.switch}')

    def _op_qdisc_set(self, p: QdiscSet) -> Result:
        q = p.model_dump(exclude={'switch', 'interface'}, exclude_none=True)
        self.qdiscs[p.interface] = q
        return Result(ok=True, output=f'{p.interface}: {_qdisc_text(q)}')

    def _op_qdisc_clear(self, p: OnInterface) -> Result:
        self.qdiscs.pop(p.interface, None)
        return Result(ok=True, output=f'{p.interface}: queueing disciplines removed')

    def _op_controller_set(self, p: ControllerSet) -> Result:
        self.controller[p.switch] = p.target
        return Result(ok=True, output=f'{p.switch}: controller {p.target or "none"}')

    def _op_fail_mode_set(self, p: FailModeSet) -> Result:
        self.fail_mode[p.switch] = p.mode
        return Result(ok=True, output=f'{p.switch}: fail mode {p.mode}')

    def _op_host_interfaces(self, p: OnHost) -> Result:
        if p.host in self.topo.routers:
            addressed = [(i.port, i.address, i.network.prefixlen, i.mac) for i in self.l3[p.host].values()]
        else:  # every link of a host carries its one address
            h = self.topo.hosts[p.host]
            addressed = [(port, h.ip, self.topo.prefix_of(p.host), h.mac) for port in self.topo.ports(p.host)]
        rows = []
        for port, address, length, mac in addressed:
            i = self.ifaces[(p.host, port)]
            rows.append(
                dict(
                    name=f'{p.host}-eth{port}',
                    state='UP' if i.admin else 'DOWN',
                    mtu=i.mtu,
                    address=f'{address}/{length}',
                    mac=mac,
                )
            )
        text = '\n'.join(f'{r["name"]} {r["state"]} mtu {r["mtu"]} {r["address"]} {r["mac"]}' for r in rows)
        return Result(ok=True, output=text, data={'interfaces': rows})

    def _op_host_routes(self, p: OnHost) -> Result:
        lines, rows = [], []
        for r in sorted(self.routes(p.host), key=lambda r: (r.to.prefixlen != 0, r.to)):
            to = 'default' if r.to.prefixlen == 0 else str(r.to)
            rows.append({'to': to, 'via': r.via, 'proto': r.proto})
            if not self.topo.routed:
                lines.append(f'{to} dev {p.host}-eth{r.port} scope link')
            elif r.via == 'blackhole':
                lines.append(f'blackhole {to} proto static')
            elif r.via is None:
                iface = self.l3[p.host][r.port]  # type: ignore[index]  # a connected route has its port
                lines.append(f'{to} dev {p.host}-eth{r.port} proto kernel scope link src {iface.address}')
            else:
                lines.append(f'{to} via {r.via} dev {p.host}-eth{r.port} proto {r.proto}')
        return Result(ok=True, output='\n'.join(lines), data={'routes': rows})

    def _op_route_add(self, p: RouteAdd) -> Result:
        if refused := self.topo.route_refusal(p.host, p.to, p.via):
            return Result(ok=False, output=f'{p.host}: {refused}')
        if p.via != 'blackhole' and self._iface_for(p.host, p.via) is None:  # behind an interface that is down
            return Result(ok=False, output=f'{p.host}: its interface to next hop {p.via} is down')
        self.static[p.host][p.to] = p.via
        return Result(ok=True, output=f'{p.host}: route {p.to} via {p.via}')

    def _op_route_delete(self, p: RouteDelete) -> Result:
        if self.static[p.host].pop(p.to, None) is None:
            return Result(ok=False, output=f'{p.host}: no static route to {p.to}')
        return Result(ok=True, output=f'{p.host}: deleted the route to {p.to}')

    def _op_bgp_summary(self, p: OnRouter) -> Result:
        table, states = self.table(), {}
        up = {s.neighbor_address for s in table.established if s.router == p.host}
        for ip in self.bgp[p.host].peers:
            states[ip] = {
                'state': 'established' if ip in up else 'down',
                'received': len(table.received.get(p.host, {}).get(ip, [])),
                'accepted': len(table.accepted.get(p.host, {}).get(ip, [])),
                'advertised': len(table.advertised.get(p.host, {}).get(ip, [])),
            }
        data = bgp.summary(self.bgp[p.host], states)
        return Result(ok=True, output=bgp.summary_text(p.host, data), data=data)

    def _op_bgp_routes(self, p: OnRouter) -> Result:
        rows = bgp.route_rows(self.table(), p.host)
        return Result(ok=True, output=bgp.routes_text(rows), data={'routes': rows})

    def _op_bgp_neighbor_set(self, p: BgpNeighborSet) -> Result:
        self.bgp[p.host].peers[p.neighbor].admin = p.admin
        return Result(ok=True, output=f'{p.host}: neighbor {p.neighbor} admin {p.admin}')

    def _op_bgp_filter_add(self, p: BgpFilterChange) -> Result:
        peer = self.bgp[p.host].peers[p.neighbor]
        refused = peer.deny_in if p.direction == 'in' else peer.deny_out
        if p.prefix not in refused:
            refused.append(p.prefix)
        return Result(ok=True, output=f'{p.host}: neighbor {p.neighbor} refuses {p.prefix} {p.direction}')

    def _op_bgp_filter_delete(self, p: BgpFilterChange) -> Result:
        peer = self.bgp[p.host].peers[p.neighbor]
        refused = peer.deny_in if p.direction == 'in' else peer.deny_out
        if p.prefix not in refused:
            return Result(ok=False, output=f'{p.host}: neighbor {p.neighbor} refuses no {p.prefix} {p.direction}')
        refused.remove(p.prefix)
        return Result(ok=True, output=f'{p.host}: neighbor {p.neighbor} accepts {p.prefix} {p.direction} again')

    def _op_bgp_announce_add(self, p: BgpAnnounceChange) -> Result:
        if p.prefix not in self.bgp[p.host].announce:
            self.bgp[p.host].announce.append(p.prefix)
        return Result(ok=True, output=f'{p.host}: announces {p.prefix}')

    def _op_bgp_announce_delete(self, p: BgpAnnounceChange) -> Result:
        if p.prefix not in self.bgp[p.host].announce:
            return Result(ok=False, output=f'{p.host}: does not announce {p.prefix}')
        self.bgp[p.host].announce.remove(p.prefix)
        return Result(ok=True, output=f'{p.host}: stopped announcing {p.prefix}')

    def _op_host_firewall(self, p: OnHost) -> Result:
        rules = [r.text() for r in self.firewall[p.host]]
        return Result(ok=True, output='\n'.join(rules) or 'no rules (policy ACCEPT)', data={'rules': rules})

    def _op_firewall_add(self, p: FirewallChange) -> Result:
        self.firewall[p.host].insert(0, p.rule)
        return Result(ok=True, output=f'{p.host}: inserted {p.rule.text()}')

    def _op_firewall_delete(self, p: FirewallChange) -> Result:
        if p.rule not in self.firewall[p.host]:
            return Result(ok=False, output=f'{p.host}: no rule {p.rule.text()}')
        self.firewall[p.host].remove(p.rule)
        return Result(ok=True, output=f'{p.host}: deleted {p.rule.text()}')

    def _op_interface_set(self, p: InterfaceSet) -> Result:
        port = int(p.interface.rsplit('eth', 1)[1])
        iface = self.ifaces[(p.host, port)]
        if p.admin is not None:
            iface.admin = p.admin == 'up'
        if p.admin == 'down':  # as on Linux: the static routes through it are gone, and stay gone
            network = self.l3[p.host][port].network if port in self.l3[p.host] else None
            for to, via in list(self.static[p.host].items()):
                if network is not None and via != 'blackhole' and ipaddress.ip_address(via) in network:
                    del self.static[p.host][to]
        if p.mtu is not None:
            iface.mtu = p.mtu
        return Result(ok=True, output=f'{p.interface}: {"UP" if iface.admin else "DOWN"} mtu {iface.mtu}')

    def _op_controller_view(self, p: ControllerView) -> Result:
        switches = [p.switch]
        rows: list[str] = []
        for s in switches:
            device = self.topo.switches[s].device_id
            if p.resource == 'devices':
                rows.append(f'{device} available={str(self.connected(s)).lower()}')
            elif p.resource == 'ports':
                rows += [f'{device} port {r["port"]} enabled={r["admin"] == "up"}' for r in self._port_lines(s)[1]]
            elif p.resource == 'flows':
                rows += [f'{device} {f.text()}' for f in self.flows[s]] if self.connected(s) else []
            elif p.resource == 'hosts':
                for port, far in self.topo.neighbors(s):
                    if far.node in self.topo.hosts:
                        h = self.topo.hosts[far.node]
                        rows.append(f'{h.mac} [{h.ip}] at ({device}, {port})')
            else:
                for port, far in self.topo.neighbors(s):
                    if far.node in self.topo.switches and self._link_usable(s, port):
                        rows.append(f'{device}/{port} -> {self.topo.switches[far.node].device_id}/{far.port} ACTIVE')
        return Result(ok=True, output='\n'.join(rows) or f'no {p.resource}')

    def _op_probe_ping(self, p: Ping) -> Result:
        src_ip = self.source_ip(p.host, p.destination)
        received, rtts = 0, []
        reason = ''
        for _ in range(p.count):
            forward, reply = self.round_trip(p.host, Packet(src_ip, p.destination, 'icmp', size=84))
            if forward.ok and reply.ok and self.probes.random() >= 1 - (1 - forward.loss) * (1 - reply.loss):
                received += 1
                rtts.append(forward.delay_ms + reply.delay_ms + 0.05)
            else:
                reason = (forward.reason if not forward.ok else reply.reason) or 'lost'
        loss = round(100 * (p.count - received) / p.count)
        text = f'{p.count} packets transmitted, {received} received, {loss}% packet loss'
        if rtts:
            text += f'\nrtt avg = {sum(rtts) / len(rtts):.3f} ms'
        return Result(
            ok=True, output=text, data={'sent': p.count, 'received': received, 'loss_pct': loss, 'reason': reason}
        )

    def _op_probe_http(self, p: HttpProbe) -> Result:
        # Probes must not sleep for timeouts inside the synchronous handler; evaluate the path directly.
        parsed = urlparse(p.url)
        ip, port = parsed.hostname or '', _port(parsed)
        src_ip = self.source_ip(p.host, ip)
        forward, reply = self.round_trip(p.host, Packet(src_ip, ip, 'tcp', sport=50000, dport=port))
        if not (forward.ok and reply.ok):
            failed = forward if not forward.ok else reply
            error = 'connection refused' if failed.rejected else 'timed out after 5 s'
            return Result(ok=True, output=f'{p.method} {p.url}: {error}', data={'status': None})
        if self.probes.random() < 1 - (1 - forward.loss) * (1 - reply.loss):  # as http() draws its loss
            return Result(ok=True, output=f'{p.method} {p.url}: timed out after 5 s', data={'status': None})
        service = self.services.get(self._receiver(p.host, ip) or '')
        if service is None or service['port'] != port:
            return Result(ok=True, output=f'{p.method} {p.url}: connection refused', data={'status': None})
        if parsed.scheme == 'https':
            return Result(ok=True, output=f'{p.method} {p.url}: TLS handshake failed ({PLAIN})', data={'status': None})
        seconds = 2 * (forward.delay_ms + reply.delay_ms) / 1000 + 0.002
        if seconds > 5:
            return Result(ok=True, output=f'{p.method} {p.url}: timed out after 5 s', data={'status': None})
        status, body = _orders(service, 'GET', parsed.path or '/', None)  # HEAD: GET's status, no body
        shown = f'\n{body[:300]}' if p.method == 'GET' else ''
        return Result(
            ok=True,
            output=f'{p.method} {p.url}: HTTP {status} in {seconds:.3f} s{shown}',
            data={'status': status, 'seconds': seconds},
        )

    def _op_probe_traceroute(self, p: Traceroute) -> Result:
        """Each router on the way answers if its reply finds a way back, as with ``traceroute -m 8``."""
        source = self.source_ip(p.host, p.destination)
        forward, reply = self.round_trip(p.host, Packet(source, p.destination, 'udp', sport=33434, dport=33434))
        if not self.topo.routed:  # one subnet: the destination is the only hop, as this always printed
            if forward.ok:
                return Result(ok=True, output=f' 1  {p.destination}  {forward.delay_ms + 0.05:.3f} ms')
            return Result(ok=True, output=' 1  * * *\n 2  * * *\n 3  * * *')
        lines = []
        for router, address in forward.routers[:MAX_HOPS]:
            back = self.walk(router, Packet(address, source, 'icmp'))
            lines.append(f'{address}  {0.05 * (len(lines) + 1):.3f} ms' if back.ok else '* * *')
        if forward.ok and reply.ok and len(lines) < MAX_HOPS:
            lines.append(f'{p.destination}  {forward.delay_ms + reply.delay_ms + 0.05:.3f} ms')
        elif not forward.ok or not reply.ok:
            lines += ['* * *'] * (MAX_HOPS - len(lines))
        header = f'traceroute to {p.destination} ({p.destination}), {MAX_HOPS} hops max, 60 byte packets'
        numbered = [f'{n:2d}  {line}' for n, line in enumerate(lines, start=1)]
        return Result(ok=True, output='\n'.join([header, *numbered]))


MAX_HOPS = 8  # what the Linux backend passes traceroute (-m 8)
PLAIN = 'the service speaks plain HTTP'


def _loopback(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_loopback
    except ValueError:
        return False


def _port(url: Any) -> int:
    """The port a parsed URL names, or its scheme's default."""
    return url.port or (443 if url.scheme == 'https' else 80)


def _same_cookie(a: str | None, b: str) -> bool:
    try:
        return int(a or '0', 16) == int(b, 16)
    except ValueError:
        return False


def _qdisc_text(q: dict[str, Any]) -> str:
    parts = []
    if q.get('delay_ms') is not None or q.get('jitter_ms'):
        parts.append(f'netem delay {q.get("delay_ms") or 0}ms' + (f' {q["jitter_ms"]}ms' if q.get('jitter_ms') else ''))
    if q.get('loss_pct'):
        parts.append(f'loss {q["loss_pct"]}%')
    if q.get('corrupt_pct'):
        parts.append(f'corrupt {q["corrupt_pct"]}%')
    if q.get('rate_kbit'):
        parts.append(f'rate {q["rate_kbit"]}kbit')
    return ' '.join(parts)


def _orders(service: dict[str, Any], method: str, path: str, body: dict[str, Any] | None) -> tuple[int, str]:
    """The order service's HTTP behaviour (same contract as order_service.py)."""
    orders: dict[str, dict[str, Any]] = service['orders']
    if method == 'GET' and path in ('', '/'):
        return 200, '<html><body><h1>Acme order service</h1></body></html>\n'
    if method == 'GET' and path == '/stats':
        return 200, json.dumps({'orders': len(orders)})
    if method == 'GET' and path.startswith('/orders/'):
        order = orders.get(path.removeprefix('/orders/'))
        return (200, json.dumps(order)) if order else (404, json.dumps({'error': 'unknown order'}))
    if method == 'POST' and path == '/orders':
        b = body or {}
        order_id, sku, quantity = b.get('order_id'), b.get('sku'), b.get('quantity')
        if not (
            isinstance(order_id, str)
            and ORDER_ID.match(order_id)
            and isinstance(sku, str)
            and sku
            and isinstance(quantity, int)
            and 0 < quantity <= 1000
        ):
            return 422, json.dumps({'error': 'invalid order'})
        if order_id in orders:
            return 409, json.dumps({'error': 'duplicate order'})
        orders[order_id] = {'order_id': order_id, 'sku': sku, 'quantity': quantity}
        return 201, json.dumps(orders[order_id])
    return 404, json.dumps({'error': 'not found'})
