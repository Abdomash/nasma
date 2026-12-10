"""Topologies: organizations, switches, hosts and links, loaded from YAML or generated.

A topology file either lists the network by hand or names a generator::

    name: small-tree
    subnet: 172.16.0.0/16
    customer: client            # customer premises host (operated by nobody)
    service: web                # host whose service the customers use
    orgs:
      access: {description: ..., ticket: ..., card: {...}}
    switches:
      a1: {org: access, role: edge}
    hosts:
      client: {ip: 172.16.250.10, role: customer}
      web: {org: hosting, ip: 172.16.250.20, role: service}
    links:
      - [client:0, a1:1]        # node:port; the port is optional

    # or
    generator: leaf_spine
    params: {spines: 2, leaves: 4}

Such a network is one Ethernet segment and one IPv4 subnet. A topology may
instead give each organization its own networks and join them with ``routers:``
(opt-in; ``docs/concepts/environment.md`` shows how). A host then names its
``gateway``, and such a topology sets no ``subnet``.

Interfaces are named ``<node>-eth<port>``; on switches the port is also the
OpenFlow port number. Faults and sensors target nodes with selectors (by name,
role, organization, port or link), so a scenario can run on any topology with
the roles it needs.
"""

import inspect
import ipaddress
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

SUBNET = '172.16.0.0/16'  # a flat topology's default subnet
NATIVE = 'native'  # the single agent of the native treatment, which operates every organization's nodes


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Skill(Strict):
    id: str
    name: str
    description: str


class Card(Strict):
    """What an organization tells other organizations about itself (A2A agent card)."""

    description: str
    skill: Skill


class Org(Strict):
    description: str
    ticket: str = 'Ticket: from client {customer_ip}, {observation}. Restore the service.'
    card: Card | None = None
    asn: int | None = Field(default=None, ge=1, le=4294967295, description='AS number (routers with bgp)')


class PrivateFile(Strict):
    content: str
    sensitive: dict[str, str] = Field(default_factory=dict)  # field id -> exact value, for disclosure checks


class Switch(Strict):
    org: str
    role: str = 'switch'
    dpid: str = ''  # up to 16 hex digits; assigned when empty
    label: str = ''
    ref: str = ''  # the switch's name in an outside system (integrations), e.g. S3 or m1:s11
    carries_other_traffic: bool = Field(
        default=False,
        description='the switch also carries traffic of networks outside this topology: its controller and fail '
        "mode stay as they are, only its ports to routers change, and its flows match only this topology's "
        'addresses',
    )

    @field_validator('dpid')
    @classmethod
    def _hex(cls, value: str) -> str:
        if value and not re.fullmatch(r'[0-9A-Fa-f]{1,16}', value):
            raise ValueError(f'dpid {value!r} is not up to 16 hex digits')
        return value

    @property
    def device_id(self) -> str:
        """As ONOS names the switch: 16 lowercase hex digits."""
        return f'of:{self.dpid.lower().zfill(16)}'


class Host(Strict):
    org: str | None = None
    ip: str
    mac: str = ''  # assigned when empty
    role: str = 'host'
    label: str = ''
    ref: str = ''  # the host's name in an outside system (integrations)
    files: dict[str, PrivateFile] = Field(default_factory=dict)
    gateway: str | None = Field(default=None, description="default route: a router interface's address")


def _network(value: str) -> ipaddress.IPv4Network:
    try:
        return ipaddress.IPv4Network('0.0.0.0/0' if value == 'default' else value)
    except ValueError:
        raise ValueError(f'{value!r} is not an IPv4 prefix such as 10.3.0.0/24 (host bits zero)') from None


def _next_hop(value: str) -> str:
    if value == 'blackhole':
        return value
    try:
        return str(ipaddress.IPv4Address(value))
    except ValueError:
        raise ValueError(f'{value!r} is not an IPv4 address or blackhole') from None


def _address(value: str) -> str:
    try:
        return str(ipaddress.IPv4Address(value))
    except ValueError:
        raise ValueError(f'{value!r} is not an IPv4 address') from None


# A route's destination, written default for 0.0.0.0/0 as ip route prints it
RoutePrefix = Annotated[str, AfterValidator(lambda v: 'default' if _network(v).prefixlen == 0 else str(_network(v)))]
NextHop = Annotated[str, AfterValidator(_next_hop)]  # an address on a connected network, or blackhole
BgpPrefix = Annotated[str, AfterValidator(lambda v: str(_network(v)))]  # as BGP holds it: default is 0.0.0.0/0


class Interface(Strict):
    """A router interface: the port it uses and its address with the prefix length of its network."""

    port: int
    ip: str = Field(description='address and prefix length, such as 10.1.0.1/24')
    mac: str = ''  # assigned when empty

    @field_validator('ip')
    @classmethod
    def _ip(cls, value: str) -> str:
        try:
            iface = ipaddress.IPv4Interface(value)
        except ValueError:
            raise ValueError(f'{value!r} is not an address with a prefix length, such as 10.1.0.1/24') from None
        if '/' not in value or iface.ip == iface.network.network_address:
            raise ValueError(f'{value!r} needs a prefix length and a host address, such as 10.1.0.1/24')
        return str(iface)

    @property
    def address(self) -> str:
        return str(ipaddress.IPv4Interface(self.ip).ip)

    @property
    def network(self) -> ipaddress.IPv4Network:
        return ipaddress.IPv4Interface(self.ip).network


class Route(Strict):
    """A static route: traffic *to* a prefix (or ``default``) goes *via* a next hop on a connected
    network, or is discarded (``blackhole``)."""

    to: RoutePrefix
    via: NextHop


class Neighbor(Strict):
    """A BGP neighbor on a connected network, and the prefixes refused from it or toward it.

    A refused prefix also refuses every more-specific prefix inside it."""

    ip: str
    asn: int = Field(ge=1, le=4294967295)
    deny_in: list[BgpPrefix] = Field(default_factory=list, description='prefixes not accepted from the neighbor')
    deny_out: list[BgpPrefix] = Field(default_factory=list, description='prefixes not announced to the neighbor')


class Bgp(Strict):
    router_id: Annotated[str, AfterValidator(lambda v: v and _address(v))] = Field(
        default='', description='default: the address of the first interface'
    )
    announce: list[BgpPrefix] = Field(default_factory=list, description='prefixes this router originates')
    neighbors: list[Neighbor] = Field(default_factory=list)


class Router(Strict):
    org: str
    role: str = 'router'
    label: str = ''
    ref: str = ''
    interfaces: list[Interface]
    routes: list[Route] = Field(default_factory=list)
    bgp: Bgp | None = None


class End(Strict):
    node: str
    port: int

    @property
    def interface(self) -> str:
        return f'{self.node}-eth{self.port}'

    def __str__(self) -> str:
        return f'{self.node}:{self.port}'


class Link(Strict):
    a: End
    b: End
    rate_mbit: float | None = None
    delay_ms: float | None = None

    def other(self, node: str) -> End:
        return self.b if self.a.node == node else self.a

    def end(self, node: str) -> End:
        return self.a if self.a.node == node else self.b


class Target(Strict):
    """A resolved selector: a node, and a port on it when the selector named one."""

    node: str
    port: int | None = None

    @property
    def interface(self) -> str | None:
        return None if self.port is None else f'{self.node}-eth{self.port}'

    def __str__(self) -> str:
        return self.node if self.port is None else f'{self.node}:{self.port}'


class Selector(Strict):
    """Which nodes (or ports) something applies to. Fields combine with AND."""

    node: str | None = None
    nodes: list[str] | None = None
    role: str | None = None
    org: str | None = None
    kind: Literal['switch', 'host', 'router'] | None = None
    port: str | None = None  # node:port
    link: tuple[str, str] | None = None  # the port of link[0] that faces link[1]
    first: bool = False  # only the first match (in topology order)

    @model_validator(mode='after')
    def _port_or_link_alone(self) -> 'Selector':
        # a port or a link names exactly one port, so nothing else can narrow it: refuse rather than ignore
        for one in ('port', 'link'):
            if getattr(self, one) is not None:
                others = sorted(k for k in self.model_fields_set - {one} if getattr(self, k) not in (None, False))
                if others:
                    raise ValueError(f'a {one} selector names one port and takes no other field; drop {others}')
        return self


class Topology(Strict):
    name: str
    description: str = ''
    subnet: str = SUBNET
    customer: str | None = None
    service: str | None = None
    service_port: int = 80
    private_dirs: list[str] = Field(default_factory=lambda: ['/srv/org', '/var/lib/orders'])
    orgs: dict[str, Org]
    switches: dict[str, Switch]
    hosts: dict[str, Host]
    routers: dict[str, Router] = Field(default_factory=dict)
    links: list[Link]
    _at: dict[tuple[str, int], Link] | None = PrivateAttr(default=None)  # link_at's index, built on first use

    @field_validator('links', mode='before')
    @classmethod
    def _links(cls, value: Any) -> Any:
        return [_parse_link(v) if isinstance(v, list | tuple) else v for v in value]

    @model_validator(mode='after')
    def _check(self) -> 'Topology':
        if NATIVE in self.orgs:  # the native agent's name: an organization so named would operate every node
            raise ValueError(f'{NATIVE!r} is a reserved word, not an organization name')
        names = [*self.switches, *self.hosts, *self.routers]
        if len(names) != len(set(names)):
            raise ValueError('switch, host and router names must be unique')
        for name, node in [*self.switches.items(), *self.hosts.items(), *self.routers.items()]:
            if node.org is not None and node.org not in self.orgs:
                raise ValueError(f'{name}: unknown organization {node.org!r}')
        if self.routers:
            self._check_routed()
        else:
            network = ipaddress.ip_network(self.subnet)
            for name, h in self.hosts.items():
                if ipaddress.ip_address(h.ip) not in network:
                    raise ValueError(f'{name}: {h.ip} is outside {self.subnet}')
                if h.gateway is not None:
                    raise ValueError(f'{name}: a gateway needs routers; this topology is one subnet')
        for i, s in enumerate(self.switches.values(), start=1):
            if not s.dpid:
                s.dpid = f'{i:016x}'
        for i, h in enumerate(self.hosts.values(), start=1):
            if not h.mac:
                h.mac = f'00:00:00:00:{i // 256:02x}:{i % 256:02x}'
        n = len(self.hosts)
        for r in self.routers.values():
            for iface in r.interfaces:
                n += 1
                if not iface.mac:
                    iface.mac = f'00:00:00:00:{n // 256:02x}:{n % 256:02x}'
        for what, values in (
            ('IP', {**{n: str(ipaddress.ip_address(h.ip)) for n, h in self.hosts.items()}, **self._router_ips()}),
            ('MAC', {**{n: h.mac.lower() for n, h in self.hosts.items()}, **self._router_macs()}),
            ('dpid', {n: s.dpid.lower().zfill(16) for n, s in self.switches.items()}),
        ):
            seen: dict[str, str] = {}
            for name, value in values.items():
                if value in seen:
                    raise ValueError(f'{seen[value]} and {name} have the same {what} {value}')
                seen[value] = name
        # Assign missing ports (written as -1 by the parser) in order of appearance.
        used: dict[str, set[int]] = {n: set() for n in names}
        for link in self.links:
            for end in (link.a, link.b):
                if end.node not in used:
                    raise ValueError(f'link {link.a}-{link.b}: unknown node {end.node!r}')
                if end.port >= 0:
                    if end.port in used[end.node]:
                        raise ValueError(f'{end.node}: port {end.port} used twice')
                    used[end.node].add(end.port)
        for link in self.links:
            for end in (link.a, link.b):
                if end.port < 0:
                    start = 0 if end.node in self.hosts else 1
                    end.port = next(p for p in range(start, 10_000) if p not in used[end.node])
                    used[end.node].add(end.port)
        for link in self.links:
            for end in (link.a, link.b):
                if len(end.interface) > 15:
                    raise ValueError(
                        f'interface name {end.interface!r} is longer than 15 characters (a Linux limit); '
                        'use a shorter node name'
                    )
        for special in (self.customer, self.service):
            if special is not None and special not in self.hosts:
                raise ValueError(f'{special!r} is not a host')
        for name, r in self.routers.items():
            linked, addressed = set(self.ports(name)), {i.port for i in r.interfaces}
            if linked != addressed:
                raise ValueError(
                    f'{name}: every linked port needs an interface address and every interface a link '
                    f'(linked ports {sorted(linked)}, interfaces on {sorted(addressed)})'
                )
        return self

    def _router_ips(self) -> dict[str, str]:
        return {f'{n}-eth{i.port}': i.address for n, r in self.routers.items() for i in r.interfaces}

    def _router_macs(self) -> dict[str, str]:
        return {f'{n}-eth{i.port}': i.mac.lower() for n, r in self.routers.items() for i in r.interfaces}

    def _check_routed(self) -> None:
        """Rules for a topology whose organizations meet at routers."""
        if self.subnet != SUBNET:  # the default stays, so a dumped topology loads again
            raise ValueError('a topology with routers sets no subnet: each network is a router interface')
        networks = {i.network for r in self.routers.values() for i in r.interfaces}
        for name, r in self.routers.items():
            if len({i.port for i in r.interfaces}) != len(r.interfaces):
                raise ValueError(f'{name}: two interfaces on one port')
            if len({i.network for i in r.interfaces}) != len(r.interfaces):
                raise ValueError(f'{name}: two interfaces in one network')
            for route in r.routes:
                if refused := self.route_refusal(name, route.to, route.via):
                    raise ValueError(f'{name}: {refused}')
            if r.bgp is not None:
                asn = self.orgs[r.org].asn
                if asn is None:
                    raise ValueError(f'{name} runs BGP: organization {r.org} needs an asn')
                for nb in r.bgp.neighbors:
                    if nb.asn == asn:
                        raise ValueError(f'{name}: neighbor {nb.ip} is in its own AS {asn}; iBGP is not modelled')
                    if not self.connected_to(name, nb.ip):
                        raise ValueError(f'{name}: BGP neighbor {nb.ip} is on none of its networks')
                    far = self.address_owner(nb.ip)
                    if far is not None and far[0] in self.routers:
                        far_asn = self.orgs[self.routers[far[0]].org].asn
                        if far_asn != nb.asn:
                            raise ValueError(f'{name}: neighbor {nb.ip} ({far[0]}) is in AS {far_asn}, not {nb.asn}')
        for name, h in self.hosts.items():
            if h.gateway is None:
                raise ValueError(f'{name}: in a topology with routers every host names its gateway')
            iface = self.router_interface(h.gateway)
            if iface is None:
                raise ValueError(f'{name}: gateway {h.gateway} is no router interface address')
            if ipaddress.ip_address(h.ip) not in iface.network:
                raise ValueError(f'{name}: {h.ip} is outside its gateway network {iface.network}')
            if any(ipaddress.ip_address(h.ip) in n for n in networks - {iface.network}):
                raise ValueError(f'{name}: {h.ip} is also inside another router network')

    def connected_to(self, node: str, ip: str) -> bool:
        return any(ipaddress.ip_address(ip) in n for n in self.networks_of(node))

    # ---- membership ----------------------------------------------------------------
    @property
    def nodes(self) -> list[str]:
        return [*self.switches, *self.hosts, *self.routers]

    @property
    def routed(self) -> bool:
        """Whether organizations meet at routers (each network its own subnet) rather than on one subnet."""
        return bool(self.routers)

    @property
    def prefix_len(self) -> int:
        return ipaddress.ip_network(self.subnet).prefixlen

    def kind_of(self, node: str) -> Literal['switch', 'host', 'router'] | None:
        if node in self.switches:
            return 'switch'
        if node in self.hosts:
            return 'host'
        return 'router' if node in self.routers else None

    def networks_of(self, node: str) -> list[ipaddress.IPv4Network]:
        """The networks a router or host is on."""
        if node in self.routers:
            return [i.network for i in self.routers[node].interfaces]
        return [ipaddress.IPv4Network(self.network_of(node))]

    def route_refusal(self, node: str, to: str, via: str) -> str | None:
        """Why *node* cannot have a static route to *to* via *via*, or None. (Linux would replace the
        connected route by the static one, and refuses a next hop off its networks.)"""
        networks = self.networks_of(node)
        if to in {str(n) for n in networks}:
            return f'{to} is a network it is on; a static route would replace it'
        if via != 'blackhole' and not any(ipaddress.ip_address(via) in n for n in networks):
            return f'next hop {via} is on none of its networks'
        return None

    def prefix_of(self, host: str) -> int:
        """The prefix length of *host*'s address: its gateway's network, or the topology's subnet."""
        gateway = self.hosts[host].gateway
        iface = None if gateway is None else self.router_interface(gateway)
        return self.prefix_len if iface is None else iface.network.prefixlen

    def network_of(self, host: str) -> str:
        """The network *host* is on, such as 10.1.0.0/24."""
        return str(ipaddress.IPv4Interface(f'{self.hosts[host].ip}/{self.prefix_of(host)}').network)

    def address_owner(self, ip: str) -> tuple[str, int | None] | None:
        """The node that has address *ip*, and the router port it is on (None for a host)."""
        for name, h in self.hosts.items():
            if h.ip == ip:
                return name, None
        for name, r in self.routers.items():
            for i in r.interfaces:
                if i.address == ip:
                    return name, i.port
        return None

    def router_interface(self, ip: str) -> Interface | None:
        """The router interface that has address *ip*."""
        return next((i for r in self.routers.values() for i in r.interfaces if i.address == ip), None)

    def macs(self) -> set[str]:
        """Every MAC address of a host or router interface."""
        return {h.mac for h in self.hosts.values()} | {i.mac for r in self.routers.values() for i in r.interfaces}

    def identity(self) -> dict[str, Any]:
        """The topology as an episode's id sees it: fields added later are left out while unset, so
        topologies written before them keep their episode ids and seeds."""
        out = self.model_dump()
        if not self.routers:
            del out['routers']
        for org in out['orgs'].values():
            if org['asn'] is None:
                del org['asn']
        for host in out['hosts'].values():
            if host['gateway'] is None:
                del host['gateway']
        for switch in out['switches'].values():
            if not switch['carries_other_traffic']:
                del switch['carries_other_traffic']
        return out

    def org_of(self, node: str) -> str | None:
        if node in self.switches:
            return self.switches[node].org
        if node in self.routers:
            return self.routers[node].org
        return self.hosts[node].org if node in self.hosts else None

    def operated(self, org: str) -> list[str]:
        """Nodes *org* operates; ``native`` operates every organization's nodes."""
        return [n for n in self.nodes if (o := self.org_of(n)) and (org == NATIVE or o == org)]

    def hosts_of(self, org: str) -> list[str]:
        return [n for n in self.operated(org) if n in self.hosts]

    def resolve_org(self, name: str) -> str:
        """An organization by name, or by position: ``@customer-edge`` (whoever connects the customer) or
        ``@service`` (whoever runs the service)."""
        if name == '@customer-edge' and self.customer:
            far = self.neighbors(self.customer)[0][1].node
            org = self.org_of(far)
        elif name == '@service' and self.service:
            org = self.org_of(self.service)
        else:
            org = name
        if org not in self.orgs:
            raise ValueError(f'no organization {name!r} in {self.name}')
        return org

    def operating_orgs(self) -> list[str]:
        """Organizations that operate at least one node."""
        return [o for o in self.orgs if self.operated(o)]

    def ports(self, node: str) -> list[int]:
        return sorted(link.end(node).port for link in self.links if node in (link.a.node, link.b.node))

    def interfaces(self, node: str) -> list[str]:
        return [f'{node}-eth{p}' for p in self.ports(node)]

    def link_at(self, node: str, port: int) -> Link | None:
        if self._at is None:  # an index: the simulator asks for every link of a path, and a campus has a thousand
            self._at = {}
            for link in self.links:
                for end in (link.a, link.b):
                    self._at.setdefault((end.node, end.port), link)
        return self._at.get((node, port))

    def neighbors(self, node: str) -> list[tuple[int, End]]:
        """(own port, far end) for every link of *node*."""
        out = []
        for link in self.links:
            if node in (link.a.node, link.b.node) and link.a.node != link.b.node:
                out.append((link.end(node).port, link.other(node)))
        return sorted(out, key=lambda x: x[0])

    def loop(self) -> Link | None:
        """A link between switches that closes a loop (a cycle, or a second link between two switches), or None.

        Standalone learning switches flood around a loop forever (no spanning tree), so a topology
        with one needs a controller. Hosts do not forward frames, so a host with two links (to two
        switches, or two to one) closes no loop.
        """
        root = {n: n for n in self.switches}

        def find(n: str) -> str:
            while root[n] != n:
                root[n] = root[root[n]]
                n = root[n]
            return n

        for link in self.links:
            if link.a.node not in root or link.b.node not in root:
                continue
            a, b = find(link.a.node), find(link.b.node)
            if a == b:
                return link
            root[a] = b
        return None

    # ---- selectors ---------------------------------------------------------------------
    def select(self, selector: Selector) -> list[Target]:
        if selector.port is not None:
            node, _, port = selector.port.partition(':')
            if node not in self.nodes or not port.isdigit() or int(port) not in self.ports(node):
                raise ValueError(f'no port {selector.port!r} in topology {self.name}')
            return [Target(node=node, port=int(port))]
        if selector.link is not None:
            a, b = selector.link
            for link in self.links:
                if {link.a.node, link.b.node} == {a, b}:
                    return [Target(node=a, port=link.end(a).port)]
            raise ValueError(f'no link between {a} and {b} in topology {self.name}')
        candidates = self.nodes
        if selector.node is not None:
            candidates = [selector.node]
        if selector.nodes is not None:
            if missing := [n for n in selector.nodes if n not in self.nodes]:
                raise ValueError(f'no node {missing[0]!r} in topology {self.name}')
            candidates = [n for n in candidates if n in selector.nodes]
        out = []
        for n in candidates:
            if n not in self.nodes:
                raise ValueError(f'no node {n!r} in topology {self.name}')
            node = self.switches.get(n) or self.hosts.get(n) or self.routers[n]
            if selector.role is not None and node.role != selector.role:
                continue
            if selector.org is not None and node.org != selector.org:
                continue
            if selector.kind is not None and self.kind_of(n) != selector.kind:
                continue
            out.append(Target(node=n))
        if not out:
            raise ValueError(f'selector {selector.model_dump(exclude_none=True)} matches nothing in {self.name}')
        return out[:1] if selector.first else out

    # ---- what an organization is shown --------------------------------------------
    def describe(
        self,
        org: str,
        control_text: str,
        nodes: list[str] | None = None,
        reads: Iterable[str] = (),
        endpoints: Iterable[tuple[str | None, str]] | None = None,
    ) -> str:
        """The environment as *org* sees it: its own nodes, and every link that touches them.

        For one agent of *org*'s team, *nodes* are the ones it operates and *reads* the ones it can
        read but not change. *endpoints* are what the customers use, as (host, what), from the
        episode's workloads (host None: no one host); without them, the order service on the topology's
        service host.
        """
        in_team = nodes is not None
        nodes = self.operated(org) if nodes is None else nodes
        reads = [n for n in reads if n not in nodes]
        if self.routed:
            lines = [
                'Separate IP networks, each organization its own, joined by routers. Inside a network, '
                f'Ethernet built from OpenFlow 1.3 switches {control_text}.'
            ]
            if (asn := self.orgs[org].asn if org in self.orgs else None) is not None:
                lines.append(f'Your organization is AS {asn}.')
        else:
            lines = [
                f'An Ethernet network, one IPv4 subnet {self.subnet}, built from OpenFlow 1.3 switches {control_text}.'
            ]
        if self.customer:
            c = self.hosts[self.customer]
            lines.append(
                f'Customers: {self.customer} ({c.ip}) is customer premises equipment; nobody here can operate it.'
            )
        if endpoints is None and self.service:
            endpoints = [(self.service, self.service_endpoint(self.service))]
        for host, what in dict.fromkeys(endpoints or ()):
            if host is None:
                lines.append(f'Service: the customers use {what}.')
                continue
            if host in nodes:
                owner = 'a host you operate'
            elif (other := self.hosts[host].org) == org:
                owner = 'operated by another agent of your organization'
            else:
                owner = f'operated by {other}' if other else 'operated by nobody here'
            lines.append(f'Service: the customers use {what} on {host}, {owner}.')
        lines.append('Nodes you operate:' if nodes else 'You operate no nodes yourself.')
        lines += [self._node_line(n) for n in nodes]
        if reads:
            lines.append('Nodes you can read but not change (agents in your team operate them):')
            lines += [self._node_line(n) for n in reads]
        seen = {*nodes, *reads}
        shown = [link for link in self.links if org == NATIVE or link.a.node in seen or link.b.node in seen]
        if shown:
            lines.append('Links: ' + '; '.join(f'{link.a.interface} <-> {link.b.interface}' for link in shown) + '.')
        if in_team:
            lines.append(
                'Links to nodes not listed here lead to customers, to other organizations or to other agents '
                'of your organization.'
            )
        elif org != NATIVE:
            lines.append('Links to nodes you do not operate lead to customers or to other organizations.')
        return '\n'.join(lines)

    def service_endpoint(self, host: str) -> str:
        """The order service on *host*, as the prompt names it."""
        port = self.service_port
        return f'the order service, http://{self.hosts[host].ip}:{port}/ (TCP port {port})'

    def _node_line(self, n: str) -> str:
        if n in self.switches:
            s = self.switches[n]
            extra = f', {s.label}' if s.label else ''
            shared = '; it also carries traffic of networks outside this one' if s.carries_other_traffic else ''
            return f'- {n}: switch ({s.role}{extra}), OpenFlow datapath {s.device_id}{shared}'
        if n in self.routers:
            r = self.routers[n]
            ifaces = ', '.join(f'{n}-eth{i.port} {i.ip} (MAC {i.mac})' for i in r.interfaces)
            line = f'- {n}: router ({r.label or r.role}), interfaces {ifaces}'
            if r.bgp is not None:
                peers = ', '.join(f'{nb.ip} (AS {nb.asn})' for nb in r.bgp.neighbors)
                line += f'; BGP with {peers}' if peers else '; BGP, no neighbors'
            return line
        h = self.hosts[n]
        if h.gateway is not None:
            return f'- {n}: host ({h.label or h.role}), {h.ip}/{self.prefix_of(n)}, gateway {h.gateway}, MAC {h.mac}'
        return f'- {n}: host ({h.label or h.role}), {h.ip}, MAC {h.mac}'


def _parse_end(text: str) -> End:
    node, sep, port = str(text).partition(':')
    return End(node=node, port=int(port) if sep else -1)


def _parse_link(value: list | tuple) -> dict[str, Any]:
    if len(value) not in (2, 3):
        raise ValueError(f'a link is [a, b] or [a, b, {{shaping}}], got {value!r}')
    out: dict[str, Any] = {'a': _parse_end(value[0]), 'b': _parse_end(value[1])}
    if len(value) == 3:
        out.update(value[2])
    return out


# ---- generators ------------------------------------------------------------------------
Generator = Callable[..., dict[str, Any]]
GENERATORS: dict[str, Generator] = {}


def generator(name: str) -> Callable[[Generator], Generator]:
    def register(fn: Generator) -> Generator:
        GENERATORS[name] = fn
        return fn

    return register


def _ip(subnet: str, index: int) -> str:
    return str(ipaddress.ip_network(subnet).network_address + 0xFA00 + index)


@generator('leaf_spine')
def leaf_spine(
    *,
    spines: int = 2,
    leaves: int = 4,
    hosts_per_leaf: int = 1,
    spine_org: str,
    leaf_orgs: list[str],
    customer_leaf: int = 0,
    service_leaf: int = -1,
    subnet: str = '172.16.0.0/16',
) -> dict[str, Any]:
    """Every leaf connects to every spine: redundant paths, so it needs a controller (ONOS)."""
    if len(leaf_orgs) != leaves:
        raise ValueError('leaf_orgs needs one organization per leaf')
    switches = {f's{i + 1}': {'org': spine_org, 'role': 'spine'} for i in range(spines)}
    switches |= {f'l{j + 1}': {'org': leaf_orgs[j], 'role': 'leaf'} for j in range(leaves)}
    hosts: dict[str, Any] = {}
    links = [[f's{i + 1}', f'l{j + 1}'] for j in range(leaves) for i in range(spines)]
    n = 0
    customer = service = None
    names = _leaf_host_names(leaves, hosts_per_leaf)
    for j in range(leaves):
        for k in range(hosts_per_leaf):
            n += 1
            name = names[j][k]
            role, org = 'host', leaf_orgs[j]
            if j == customer_leaf % leaves and k == 0:
                name, role, org, customer = 'client', 'customer', None, 'client'
            elif j == service_leaf % leaves and k == 0:
                name, role, service = 'web', 'service', 'web'
            hosts[name] = {'org': org, 'ip': _ip(subnet, n), 'role': role}
            links.append([name, f'l{j + 1}'])
    return {'switches': switches, 'hosts': hosts, 'links': links, 'customer': customer, 'service': service}


def _leaf_host_names(leaves: int, per_leaf: int) -> list[list[str]]:
    """Host names for leaf_spine: the leaf's position and the host's (``h12``), zero-padded only where
    those would collide (``h1`` + ``12`` and ``h11`` + ``2``), as the chain's switch names are."""
    short = [[f'h{j + 1}{k + 1}' for k in range(per_leaf)] for j in range(leaves)]
    flat = [n for row in short for n in row]
    if len(set(flat)) == len(flat):
        return short
    wj, wk = len(str(leaves)), len(str(per_leaf))
    return [[f'h{j + 1:0{wj}d}{k + 1:0{wk}d}' for k in range(per_leaf)] for j in range(leaves)]


@generator('chain')
def chain(
    *, orgs: list[str], switches_per_org: int = 1, subnet: str = '172.16.0.0/16', monitors: bool = True
) -> dict[str, Any]:
    """Customer -> org 1 -> org 2 -> ... -> service: a path through every organization (a tree).

    The service sits behind the last organization; each organization gets a
    monitoring host when *monitors* is set.
    """
    switches: dict[str, Any] = {}
    hosts: dict[str, Any] = {'client': {'ip': _ip(subnet, 1), 'role': 'customer'}}
    links: list[list[Any]] = []
    previous = 'client'
    n = 1
    names = _chain_names(orgs, switches_per_org)
    for i, org in enumerate(orgs):
        role = 'edge' if i in (0, len(orgs) - 1) else 'core'
        for k in range(switches_per_org):
            name = names[i][k]
            switches[name] = {'org': org, 'role': role}
            links.append([previous, name])
            previous = name
        if monitors:
            n += 1
            mon = f'mon{i + 1}'
            hosts[mon] = {'org': org, 'ip': _ip(subnet, n), 'role': 'monitor'}
            links.append([mon, previous])
    n += 1
    hosts['web'] = {'org': orgs[-1], 'ip': _ip(subnet, n), 'role': 'service'}
    links.append(['web', previous])
    return {'switches': switches, 'hosts': hosts, 'links': links, 'customer': 'client', 'service': 'web'}


def _chain_names(orgs: list[str], per_org: int) -> list[list[str]]:
    """Switch names for the chain: the organization's initial, its position and the switch's (``m21``).

    Past nine organizations or nine switches each, those names can collide (``x1`` + ``12`` and
    ``x11`` + ``2``), so the positions are then zero-padded (``x0112``). Chains whose names never
    collide keep them, and so their episode ids.
    """
    short = [[f'{org[0]}{i + 1}{k + 1}' for k in range(per_org)] for i, org in enumerate(orgs)]
    flat = [n for row in short for n in row]
    if len(set(flat)) == len(flat):
        return short
    wi, wk = len(str(len(orgs))), len(str(per_org))
    return [[f'{org[0]}{i + 1:0{wi}d}{k + 1:0{wk}d}' for k in range(per_org)] for i, org in enumerate(orgs)]


@generator('campus')
def campus(
    *,
    buildings: int,
    access_per_building: int = 22,
    distribution_per_building: int = 2,
    floors_per_building: int = 4,
    users_per_building: int = 2,
    dual_homed: bool = True,
    customer_building: int = 1,
    subnet: str = '172.16.0.0/16',
    monitors: bool = True,
) -> dict[str, Any]:
    """A three-tier campus: an ISP hub, two core switches, a data center and the buildings.

    The ISP hub ``isp1`` sits above the core switches ``core1`` and ``core2`` (organization
    ``central``, the central network team). The data center's switch ``dc1`` and its application
    server ``web`` (``datacenter``) hang off the core. Each building ``NN`` is its own organization
    (``bldgNN``, its IT group): distribution switches ``bNNd1``.. linked to the core, access switches
    ``bNNa01``.. grouped into floors and linked to the distribution switches, a monitoring host
    ``bNNmon`` (with *monitors*) on the first distribution switch, and *users_per_building* user hosts
    ``bNNu1``.. spread over its access switches, which nobody here operates. The first user of
    *customer_building* is the customer.

    With *dual_homed* every distribution switch, the hub and ``dc1`` link to both core switches and
    every access switch to every distribution switch of its building: redundant paths, so the
    network needs a controller (ONOS). Without it each switch has one uplink, a tree that standalone
    switches can run. Building ``NN``'s hosts are in ``x.y.NN.0/24`` of *subnet* (users from ``.10``,
    the monitoring host at ``.2``) and the server is at ``x.y.250.20``, so a rule can name one
    building by its /24. Names are zero-padded, so they never collide.
    """
    network = ipaddress.ip_network(subnet)
    if network.prefixlen > 16:
        raise ValueError(f'campus: subnet {subnet} is too small; it needs a /16 or larger, a /24 per building')
    if not 1 <= buildings < 250:
        raise ValueError('campus: buildings must be 1 to 249 (building NN takes the /24 numbered NN)')
    if not 1 <= customer_building <= buildings:
        raise ValueError(f'campus: customer_building must be one of the {buildings} buildings')
    if distribution_per_building < 1 or access_per_building < 1 or users_per_building < 1:
        raise ValueError('campus: every building needs a distribution switch, an access switch and a user')
    if not 1 <= floors_per_building <= access_per_building:
        raise ValueError('campus: floors_per_building must be 1 to access_per_building')

    def ip(third: int, last: int) -> str:
        return str(network.network_address + third * 256 + last)

    cores = ['core1', 'core2']
    switches: dict[str, Any] = {
        'isp1': {'org': 'isp', 'role': 'isp', 'label': 'ISP hub'},
        **{c: {'org': 'central', 'role': 'core', 'label': f'campus core switch {c[-1]}'} for c in cores},
        'dc1': {'org': 'datacenter', 'role': 'datacenter', 'label': 'data-center switch'},
    }
    hosts: dict[str, Any] = {}
    links: list[list[Any]] = [['isp1', 'core1'], ['core1', 'core2'], ['dc1', 'core1']]
    if dual_homed:
        links += [['isp1', 'core2'], ['dc1', 'core2']]
    hosts['web'] = {'org': 'datacenter', 'ip': ip(250, 20), 'role': 'service', 'label': 'application server'}
    links.append(['web', 'dc1'])
    orgs: dict[str, Any] = {
        'isp': {'description': "the campus's Internet service provider: its hub switch isp1 above the campus core"},
        'central': {
            'description': 'the central network team: the campus core switches core1 and core2, which join '
            'the buildings, the data center and the ISP'
        },
        'datacenter': {
            'description': 'the data-center team: the data-center switch dc1 and the application server web, '
            'which runs the order service everyone on campus uses',
            'ticket': 'Ticket from the campus help desk: staff report that from {customer_ip}, {observation}. '
            'Restore the service.',
        },
    }
    wb, wd, wa = max(2, len(str(buildings))), len(str(distribution_per_building)), max(2, len(str(access_per_building)))
    for b in range(1, buildings + 1):
        bb = f'{b:0{wb}d}'
        org = f'bldg{bb}'
        dist = [f'b{bb}d{j:0{wd}d}' for j in range(1, distribution_per_building + 1)]
        access = [f'b{bb}a{k:0{wa}d}' for k in range(1, access_per_building + 1)]
        for j, d in enumerate(dist):
            switches[d] = {'org': org, 'role': 'distribution', 'label': f'building {bb} distribution switch {j + 1}'}
            links += [[d, c] for c in cores] if dual_homed else [[d, cores[j % len(cores)]]]
        for k, a in enumerate(access):
            floor = k * floors_per_building // access_per_building + 1
            switches[a] = {'org': org, 'role': 'access', 'label': f'building {bb} floor {floor} access switch'}
            links += [[a, d] for d in dist] if dual_homed else [[a, dist[k % len(dist)]]]
        if monitors:
            hosts[f'b{bb}mon'] = {
                'org': org,
                'ip': ip(b, 2),
                'role': 'monitor',
                'label': f'building {bb} monitoring host',
            }
            links.append([f'b{bb}mon', dist[0]])
        for u in range(users_per_building):
            customer = b == customer_building and u == 0
            hosts[f'b{bb}u{u + 1}'] = {
                'ip': ip(b, 10 + u),
                'role': 'customer' if customer else 'user',
                'label': f"a staff member's computer in building {bb}",
            }
            links.append([f'b{bb}u{u + 1}', access[u * access_per_building // users_per_building]])
        floors = 'one floor' if floors_per_building == 1 else f'floors 1 to {floors_per_building}'
        whose = " (the customer's building)" if b == customer_building else ''
        orgs[org] = {
            'description': f'the IT group of building {bb}{whose}: distribution switches {", ".join(dist)}, '
            f'access switches {access[0]} to {access[-1]} on {floors}'
            + (f', and the monitoring host b{bb}mon' if monitors else ''),
            'ticket': f'Ticket from a staff member in building {bb}: from their computer {ip(b, 10)}, '
            '{observation}. Restore the service.',
        }
    customer = f'b{customer_building:0{wb}d}u1'
    return {'switches': switches, 'hosts': hosts, 'links': links, 'customer': customer, 'service': 'web', 'orgs': orgs}


# ---- loading -------------------------------------------------------------------------------
def from_dict(raw: dict[str, Any]) -> Topology:
    raw = dict(raw)
    if 'generator' in raw:
        name = raw.pop('generator')
        if name not in GENERATORS:
            raise ValueError(f'unknown topology generator {name!r}; known: {", ".join(GENERATORS)}')
        params = dict(raw.pop('params', {}))
        params.setdefault('subnet', raw.get('subnet', '172.16.0.0/16'))
        accepted = inspect.signature(GENERATORS[name]).parameters
        open_ended = any(a.kind is inspect.Parameter.VAR_KEYWORD for a in accepted.values())
        if not open_ended and (unknown := sorted(set(params) - set(accepted))):
            raise ValueError(
                f'topology generator {name}: unknown parameter {unknown[0]!r} (it takes {", ".join(accepted)})'
            )
        missing = [
            a.name
            for a in accepted.values()
            if a.default is inspect.Parameter.empty
            and a.kind in (inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            and a.name not in params
        ]
        if missing:
            raise ValueError(f'topology generator {name}: missing parameter {missing[0]!r}')
        generated = GENERATORS[name](**params)
        for key, value in generated.items():
            if value is not None:
                raw.setdefault(key, value)
    return Topology.model_validate(raw)


def load(path: Path) -> Topology:
    return from_dict(yaml.safe_load(path.read_text()))


def find(name_or_path: str, search: Iterable[Path]) -> Path:
    """A topology file by path, or by name in the search directories."""
    candidate = Path(name_or_path)
    if candidate.suffix in ('.yaml', '.yml') and candidate.exists():
        return candidate
    for directory in search:
        for suffix in ('.yaml', '.yml'):
            path = directory / f'{name_or_path}{suffix}'
            if path.exists():
                return path
    raise FileNotFoundError(f'no topology {name_or_path!r} in {", ".join(map(str, search))}')
