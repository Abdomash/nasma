"""BGP between organizations: what a router is configured with, and a small model of what it learns.

The simulator forwards by this model, and Mininet's setup waits until FRR has learned what the model
predicts, so the two backends agree on routes or the episode does not start. The model covers what
NASMA's BGP faults need and no more:

- eBGP only, between neighbors on a connected network, over one IPv4 unicast table;
- a router announces its ``announce`` prefixes whether or not it can reach them (FRR runs with
  ``no bgp network import-check``) and passes on the best route it learned for every other prefix,
  except back to the neighbor it came from;
- a route passed on over a shared network keeps its next hop when that next hop is on the same
  network (a third-party next hop, as at an Internet exchange): traffic then goes straight to the
  router that has the network, not through the one that passed the route on;
- a neighbor's ``deny_in`` and ``deny_out`` refuse a prefix and every more-specific one inside it;
- a router refuses a route whose AS path holds its own AS;
- the best route is the router's own, then the shortest AS path, then the lowest router id of the
  neighbor that sent it (FRR runs with ``bgp bestpath compare-routerid``), then the lowest address.

There are no timers: the model is the state FRR settles in, not how long it takes to get there.
"""

import ipaddress
from collections.abc import Callable
from dataclasses import dataclass, field

from .topology import Topology


@dataclass
class Peer:
    """One neighbor as a router is configured for it."""

    asn: int
    admin: str = 'up'  # up | down (FRR: neighbor shutdown)
    deny_in: list[str] = field(default_factory=list)
    deny_out: list[str] = field(default_factory=list)


@dataclass
class Speaker:
    """A router's BGP configuration."""

    asn: int
    router_id: str
    announce: list[str]
    peers: dict[str, Peer]  # by neighbor address

    @classmethod
    def of(cls, topology: Topology, router: str) -> 'Speaker':
        r = topology.routers[router]
        assert r.bgp is not None and topology.orgs[r.org].asn is not None
        return cls(
            asn=topology.orgs[r.org].asn,  # type: ignore[arg-type]
            router_id=r.bgp.router_id or r.interfaces[0].address,
            announce=list(r.bgp.announce),
            peers={n.ip: Peer(n.asn, 'up', list(n.deny_in), list(n.deny_out)) for n in r.bgp.neighbors},
        )

    def lines(self) -> list[str]:
        """The configuration in a normalized form: what a snapshot of the router compares."""
        out = [f'bgp asn {self.asn} router-id {self.router_id}']
        out += [f'bgp announce {p}' for p in sorted(self.announce, key=ipaddress.ip_network)]
        for ip in sorted(self.peers, key=ipaddress.ip_address):
            peer = self.peers[ip]
            out.append(f'bgp neighbor {ip} asn {peer.asn} admin {peer.admin}')
            out += [f'bgp neighbor {ip} deny in {p}' for p in sorted(peer.deny_in, key=ipaddress.ip_network)]
            out += [f'bgp neighbor {ip} deny out {p}' for p in sorted(peer.deny_out, key=ipaddress.ip_network)]
        return out


def speakers(topology: Topology) -> dict[str, Speaker]:
    return {name: Speaker.of(topology, name) for name, r in topology.routers.items() if r.bgp is not None}


@dataclass(frozen=True)
class Session:
    """An established session, seen from *router*: its address on the shared network and the neighbor's."""

    router: str
    address: str
    neighbor: str
    neighbor_address: str
    network: str  # the network they share


@dataclass(frozen=True)
class Route:
    prefix: str
    as_path: tuple[int, ...]
    next_hop: str | None  # None: the router's own
    neighbor: str | None  # the address it came from

    @property
    def neighbor_ip(self) -> ipaddress.IPv4Address:
        return ipaddress.IPv4Address(self.neighbor or '0.0.0.0')


@dataclass
class Table:
    """What every router learned: its best routes, and per neighbor what came in and what went out."""

    best: dict[str, dict[str, Route]]
    received: dict[str, dict[str, list[Route]]]  # router -> neighbor address -> before deny_in
    accepted: dict[str, dict[str, list[Route]]]  # router -> neighbor address -> after deny_in
    advertised: dict[str, dict[str, list[str]]]  # router -> neighbor address -> prefixes sent
    established: list[Session]


def denied(prefix: str, filters: list[str]) -> bool:
    """Whether *prefix* is one of *filters* or inside one."""
    network = ipaddress.ip_network(prefix)
    return any(network.subnet_of(ipaddress.ip_network(f)) for f in filters)  # type: ignore[arg-type]


def sessions(
    config: dict[str, Speaker],
    topology: Topology,
    reachable: Callable[[str, str, str, str], bool] = lambda *_: True,
) -> list[Session]:
    """The sessions that come up: both routers configure each other with the right AS, neither has the
    neighbor shut down, and *reachable*(router, address, neighbor, neighbor_address) says BGP's TCP
    connection gets through the network between them."""
    out = []
    for name, me in config.items():
        for ip, peer in me.peers.items():
            owner = topology.address_owner(ip)
            if owner is None or owner[0] not in config:
                continue
            far = config[owner[0]]
            mine = next(i for i in topology.routers[name].interfaces if ipaddress.ip_address(ip) in i.network)
            back = far.peers.get(mine.address)
            if back is None or back.asn != me.asn or peer.asn != far.asn or 'down' in (peer.admin, back.admin):
                continue
            if reachable(name, mine.address, owner[0], ip):
                out.append(Session(name, mine.address, owner[0], ip, str(mine.network)))
    return out


def converge(config: dict[str, Speaker], established: list[Session]) -> Table:
    """The routes every router settles on over the *established* sessions."""
    own = {r: {p: Route(p, (), None, None) for p in s.announce} for r, s in config.items()}
    best: dict[str, dict[str, Route]] = {r: dict(routes) for r, routes in own.items()}
    for _ in range(4 * len(config) + 4):  # a path grows by one AS per round, and holds no AS twice
        received = {r: {s.neighbor_address: [] for s in established if s.router == r} for r in config}
        accepted = {r: {ip: [] for ip in neighbors} for r, neighbors in received.items()}
        advertised = {r: {ip: [] for ip in neighbors} for r, neighbors in received.items()}
        for s in established:  # s.router sends to s.neighbor
            sender, receiver = config[s.router], config[s.neighbor]
            for prefix, route in sorted(best[s.router].items()):
                if route.neighbor == s.neighbor_address or denied(prefix, sender.peers[s.neighbor_address].deny_out):
                    continue
                advertised[s.router][s.neighbor_address].append(prefix)
                path = (sender.asn, *route.as_path)
                if receiver.asn in path:
                    continue
                shared = route.next_hop is not None and ipaddress.ip_address(route.next_hop) in ipaddress.ip_network(
                    s.network
                )
                sent = Route(prefix, path, route.next_hop if shared else s.address, s.address)
                received[s.neighbor].setdefault(s.address, []).append(sent)
                if not denied(prefix, receiver.peers[s.address].deny_in):
                    accepted[s.neighbor].setdefault(s.address, []).append(sent)
        router_id = {s.address: ipaddress.ip_address(config[s.router].router_id) for s in established}  # by sender
        new: dict[str, dict[str, Route]] = {}
        for r, by_neighbor in accepted.items():
            new[r] = dict(own[r])
            candidates: dict[str, list[Route]] = {}
            for routes in by_neighbor.values():
                for route in routes:
                    candidates.setdefault(route.prefix, []).append(route)
            for prefix, routes in candidates.items():
                if prefix not in new[r]:
                    # the shortest AS path, then the lowest router id of the sender, then the lowest address
                    new[r][prefix] = min(
                        routes, key=lambda x: (len(x.as_path), router_id[x.neighbor or ''], x.neighbor_ip)
                    )
        if new == best:
            return Table(best, received, accepted, advertised, established)
        best = new
    raise RuntimeError('BGP did not settle: a model bug, since eBGP with AS-path loop checks always does')


# ---- what the bgp.* operations return, the same on every backend --------------------------------------
def summary(speaker: Speaker, states: dict[str, dict[str, object]]) -> dict[str, object]:
    """bgp.summary's data: the configuration, and per neighbor *states* (state and route counts)."""
    neighbors = []
    for ip in sorted(speaker.peers, key=ipaddress.ip_address):
        peer = speaker.peers[ip]
        known = states.get(ip, {})
        neighbors.append(
            {
                'neighbor': ip,
                'asn': peer.asn,
                'admin': peer.admin,
                'state': known.get('state', 'down'),
                'deny_in': sorted(peer.deny_in, key=ipaddress.ip_network),
                'deny_out': sorted(peer.deny_out, key=ipaddress.ip_network),
                'received': known.get('received', 0),
                'accepted': known.get('accepted', 0),
                'advertised': known.get('advertised', 0),
            }
        )
    announce = sorted(speaker.announce, key=ipaddress.ip_network)
    return {'asn': speaker.asn, 'router_id': speaker.router_id, 'announce': announce, 'neighbors': neighbors}


def summary_text(router: str, data: dict[str, object]) -> str:
    announce = ', '.join(data['announce']) or 'nothing'  # type: ignore[arg-type]
    lines = [f'BGP on {router}: AS {data["asn"]}, router id {data["router_id"]}, announces {announce}']
    for n in data['neighbors']:  # type: ignore[attr-defined]
        refused = f'refused in: {", ".join(n["deny_in"]) or "none"}; refused out: {", ".join(n["deny_out"]) or "none"}'
        lines.append(
            f'neighbor {n["neighbor"]} AS {n["asn"]}: admin {n["admin"]}, session {n["state"]}, '
            f'{n["received"]} routes received, {n["accepted"]} accepted, {n["advertised"]} advertised; {refused}'
        )
    return '\n'.join(lines)


def routes_text(rows: list[dict[str, object]]) -> str:
    """bgp.routes's text: one line per route, the best one marked with ``>``."""
    if not rows:
        return 'no BGP routes'
    lines = []
    for r in rows:
        path = ' '.join(map(str, r['as_path'])) or '(none)'  # type: ignore[call-overload]
        hop = r['next_hop'] or 'this router'
        origin = f'from {r["neighbor"]}' if r['neighbor'] else 'announced here'
        lines.append(f'{">" if r["best"] else " "} {r["prefix"]} via {hop}, AS path {path}, {origin}')
    return '\n'.join(lines)


def route_rows(table: Table, router: str) -> list[dict[str, object]]:
    """Every route *router* holds (its own and those it accepted), as bgp.routes's rows."""
    best = table.best.get(router, {})
    held = [r for r in best.values() if r.neighbor is None]
    held += [r for routes in table.accepted.get(router, {}).values() for r in routes]
    return [
        {
            'prefix': r.prefix,
            'next_hop': r.next_hop,
            'as_path': list(r.as_path),
            'neighbor': r.neighbor,
            'best': best.get(r.prefix) == r,
        }
        for r in sorted(held, key=lambda r: (ipaddress.ip_network(r.prefix), r.neighbor or ''))
    ]
