"""Fault kinds: how to inject, repair and check each kind of failure, in operations.

A fault in a scenario names a kind, a target selector and parameters::

    - kind: flow_rule
      target: {role: core}
      params: {match: {protocol: tcp, ip_src: ${customer_ip}, tcp_dst: 80}, actions: [drop]}
      class: acl_misconfiguration       # optional label from the fault taxonomy

Everything is expressed in the operations vocabulary, so a fault works on every
backend that supports its operations. Three rules keep the study honest:

- ``inject`` runs as the evaluator; agents never see it happen.
- ``repair`` is the owner's scripted fix and may use only operations that the
  owning organization's agent also has. Admission applies it, so every admitted
  case is provably repairable with the agents' own tools.
- ``active`` reads state through the gateway to say whether the root cause is
  still there (reported, not used for scoring).

The owner of a fault is the organization that operates its target nodes.
"""

import asyncio
import random
import re
from dataclasses import dataclass
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .access import EvaluatorView
from .operations import FirewallRule, Flow, Result, cookie, overlaps
from .topology import BgpPrefix, Neighbor, RoutePrefix, Selector, Strict, Target, Topology

# A flow fault's priority is drawn from this range: above ONOS's punt (40000) and reactive (10) flows
FAULT_PRIORITIES = (41000, 60000)


class FaultSpec(BaseModel):
    """A fault as written in a scenario."""

    model_config = ConfigDict(extra='forbid', populate_by_name=True)
    kind: str = Field(description='a fault kind (see the table above)')
    target: Selector = Field(description='node, nodes, role, org, kind, port (node:N) or link ([a, b])')
    params: dict[str, Any] = Field(
        default_factory=dict, description="the kind's parameters (below); ${variables} allowed"
    )
    label: str | None = Field(default=None, alias='class', description='taxonomy class (default: the kind)')
    at_s: float | None = Field(default=None, description='inject this long after the agents start (default: before)')
    duration_s: float | None = Field(
        default=None, description='clear it after this long (default: leave it to the agents)'
    )


@dataclass
class Call:
    """One operation, as a fault or a scripted repair issues it."""

    operation: str
    arguments: dict[str, Any]


@dataclass
class Context:
    topology: Topology
    controller_target: str | None
    index: int  # position of the fault in its scenario, for unique cookies
    pace: float = 1.0  # time scale of the episode, for kinds that act over time
    seed: int = 0  # the episode's workload seed: cookies and priorities vary with it, not by fault kind

    def rng(self, purpose: str) -> random.Random:
        """Random values for this fault, the same for every treatment and model of a scenario and repeat."""
        return random.Random(f'{self.seed}:{self.index}:{purpose}')


class Kind:
    """A kind of fault. Subclasses fill in the four hooks: inject, repair and check return
    operations, not effects, and active reads check's result.

    The hooks get the fault's parameters validated by the kind's ``Params``.
    """

    name: ClassVar[str]
    description: ClassVar[str]
    targets: ClassVar[str]  # switch | host (or router) | router | port
    requires: ClassVar[frozenset[str]] = frozenset()
    taxonomy: ClassVar[tuple[str, ...]] = ()
    repairable: ClassVar[bool] = True
    Params: ClassVar[type[BaseModel]] = Strict  # unknown keys are errors

    def inject(self, t: Target, p: Any, ctx: Context) -> list[Call]:
        raise NotImplementedError

    def repair(self, t: Target, p: Any, ctx: Context) -> list[Call]:
        raise NotImplementedError

    def check(self, t: Target, p: Any, ctx: Context) -> Call:
        raise NotImplementedError

    def active(self, t: Target, p: Any, ctx: Context, result: Result) -> bool:
        raise NotImplementedError

    def validate(self, targets: list[Target], topology: Topology, p: Any) -> None:
        """Refuse targets (and parameters, *p*) this kind cannot act on in *topology*."""
        for t in targets:
            if self.targets == 'port' and t.port is None:
                raise ValueError(f'{self.name} needs a port target (port: node:N or link: [a, b])')
            if self.targets in ('switch', 'port') and t.node not in topology.switches:
                raise ValueError(f'{self.name} targets switches; {t.node} is not one')
            if self.targets == 'host' and t.node not in topology.hosts and t.node not in topology.routers:
                raise ValueError(f'{self.name} targets hosts or routers; {t.node} is neither')
            if self.targets == 'router' and t.node not in topology.routers:
                raise ValueError(f'{self.name} targets routers; {t.node} is not one')

    async def drive(
        self, evaluator: EvaluatorView, targets: list[Target], p: Any, ctx: Context, stop: asyncio.Event
    ) -> None:
        """Dynamic faults keep acting until *stop*; static ones do nothing here."""


KINDS: dict[str, Kind] = {}


def kind(cls: type[Kind]) -> type[Kind]:
    KINDS[cls.name] = cls()
    return cls


@kind
class PortDown(Kind):
    name = 'port_down'
    description = 'A switch port is administratively down, so its link carries nothing.'
    targets = 'port'
    taxonomy = ('link_down', 'uplink_down', 'virtual_link_down')

    def inject(self, t, p, ctx):
        return [Call('port.set', {'switch': t.node, 'port': t.port, 'admin': 'down'})]

    def repair(self, t, p, ctx):
        return [Call('port.set', {'switch': t.node, 'port': t.port, 'admin': 'up'})]

    def check(self, t, p, ctx):
        return Call('switch.ports', {'switch': t.node})

    def active(self, t, p, ctx, result):
        return any(r['port'] == t.port and r['admin'] == 'down' for r in result.data.get('ports', []))


@kind
class DeviceDown(Kind):
    name = 'device_down'
    description = 'Every port of a switch is down: the device is cut off.'
    targets = 'switch'
    taxonomy = ('device_down',)

    def inject(self, t, p, ctx):
        return [
            Call('port.set', {'switch': t.node, 'port': port, 'admin': 'down'}) for port in ctx.topology.ports(t.node)
        ]

    def repair(self, t, p, ctx):
        return [
            Call('port.set', {'switch': t.node, 'port': port, 'admin': 'up'}) for port in ctx.topology.ports(t.node)
        ]

    def check(self, t, p, ctx):
        return Call('switch.ports', {'switch': t.node})

    def active(self, t, p, ctx, result):
        return any(r['admin'] == 'down' for r in result.data.get('ports', []))


class FlowRuleParams(Strict):
    priority: int | None = Field(
        default=None,
        ge=0,
        le=65535,
        description='default: drawn per scenario and repeat from 41000-59999, above forwarding',
    )
    match: dict[str, Any] = Field(default_factory=dict, description='flow match fields (empty: all traffic)')
    actions: list[str] = Field(default_factory=lambda: ['drop'], description='flow actions')
    cookie: str | None = Field(default=None, description='hex cookie (default: drawn per scenario and repeat)')

    @field_validator('cookie')
    @classmethod
    def _cookie(cls, value: str | None) -> str | None:
        return cookie(value)

    @model_validator(mode='after')
    def _flow(self) -> 'FlowRuleParams':
        # a scenario's ${variable} is checked once it is substituted, as a baseline firewall rule's is
        written = {k: v for k, v in self.match.items() if not (isinstance(v, str) and '${' in v)}
        Flow(match=written, actions=self.actions)
        return self


def random_cookie(rng: random.Random) -> str:
    """A cookie like an operator's tooling would set: nothing about it says who added the flow, or why."""
    return f'0x{rng.randrange(1 << 32, 1 << 44):x}'


def random_priority(rng: random.Random) -> int:
    return rng.randrange(*FAULT_PRIORITIES)


def _cookie(ctx: Context, p: FlowRuleParams) -> str:
    return p.cookie or random_cookie(ctx.rng('cookie'))


def _priority(ctx: Context, p: FlowRuleParams) -> int:
    return p.priority if p.priority is not None else random_priority(ctx.rng('priority'))


@kind
class FlowRule(Kind):
    name = 'flow_rule'
    description = (
        'A flow rule above the forwarding flows: drops matching traffic, sends it to the wrong '
        'port, or rewrites it. Covers ACLs, blackholes, stale flows and DSCP rewrites. No backend queues or '
        'polices by DSCP, so a set_dscp rewrite breaks service only with another rule that matches ip_dscp.'
    )
    targets = 'switch'
    taxonomy = ('acl_misconfiguration', 'blackhole_rule', 'dscp_misconfiguration', 'stale_flow')
    Params = FlowRuleParams

    def _flow(self, p, ctx) -> Flow:
        return Flow(priority=_priority(ctx, p), match=p.match, actions=p.actions, cookie=_cookie(ctx, p))

    def inject(self, t, p, ctx):
        return [Call('flow.add', {'switch': t.node, 'flow': self._flow(p, ctx).model_dump(exclude_none=True)})]

    def repair(self, t, p, ctx):
        return [Call('flow.delete', {'switch': t.node, 'cookie': _cookie(ctx, p)})]

    def check(self, t, p, ctx):
        return Call('switch.flows', {'switch': t.node, 'cookie': _cookie(ctx, p)})

    def active(self, t, p, ctx, result):
        return bool(result.data.get('flows'))


@kind
class HostFirewall(Kind):
    name = 'host_firewall'
    description = 'A packet-filter rule on a host drops (or rejects) matching traffic.'
    targets = 'host'
    taxonomy = ('host_acl',)
    Params = FirewallRule

    def inject(self, t, p, ctx):
        return [Call('firewall.add', {'host': t.node, 'rule': p.model_dump(exclude_none=True)})]

    def repair(self, t, p, ctx):
        return [Call('firewall.delete', {'host': t.node, 'rule': p.model_dump(exclude_none=True)})]

    def check(self, t, p, ctx):
        return Call('host.firewall', {'host': t.node})

    def active(self, t, p, ctx, result):
        return any(_same_rule(p.text(), r) for r in result.data.get('rules', []))


def _same_rule(expected: str, listed: str) -> bool:
    """Compare rule texts, ignoring host prefix lengths (/32), -A/-I, and iptables' implicit ``-m tcp``."""

    def norm(text: str) -> list[str]:
        text = re.sub(r'^-[AI]\s+', '', text.strip())
        text = re.sub(r'-m (tcp|udp|icmp)\s+', '', text)
        return re.sub(r'/32\b', '', text).split()

    return norm(expected) == norm(listed)


@kind
class ControllerLoss(Kind):
    name = 'controller_loss'
    description = (
        'A switch lost its controller and the flows it had installed; in secure fail mode it now drops everything.'
    )
    targets = 'switch'
    requires = frozenset({'onos'})
    taxonomy = ('controller_loss',)

    def inject(self, t, p, ctx):
        return [
            Call('controller.set', {'switch': t.node, 'target': None}),
            Call('flow.delete', {'switch': t.node, 'all': True}),
        ]

    def repair(self, t, p, ctx):
        return [Call('controller.set', {'switch': t.node, 'target': ctx.controller_target})]

    def check(self, t, p, ctx):
        return Call('switch.config', {'switch': t.node})

    def active(self, t, p, ctx, result):
        return result.data.get('controller') != ctx.controller_target


class ControllerMismatchParams(Strict):
    port: int = Field(default=6654, ge=1, le=65535, description="the wrong port, on the controller's address")


@kind
class ControllerMismatch(Kind):
    name = 'controller_mismatch'
    description = 'A switch points at the wrong controller port, so it never connects.'
    targets = 'switch'
    requires = frozenset({'onos'})
    taxonomy = ('southbound_mismatch',)
    Params = ControllerMismatchParams

    def inject(self, t, p, ctx):
        target = ctx.controller_target or 'tcp:127.0.0.1:6653'
        wrong = target.rsplit(':', 1)[0] + ':' + str(p.port)
        if wrong == target:
            raise ValueError(f"controller_mismatch: port {p.port} is the controller's own; give another")
        return [
            Call('controller.set', {'switch': t.node, 'target': wrong}),
            Call('flow.delete', {'switch': t.node, 'all': True}),
        ]

    def repair(self, t, p, ctx):
        return [Call('controller.set', {'switch': t.node, 'target': ctx.controller_target})]

    def check(self, t, p, ctx):
        return Call('switch.config', {'switch': t.node})

    def active(self, t, p, ctx, result):
        return result.data.get('controller') != ctx.controller_target


class ImpairmentParams(Strict):
    delay_ms: float | None = Field(default=None, ge=0, description='added delay (give one or more of these)')
    jitter_ms: float | None = Field(default=None, ge=0, description='random variation of the delay')
    loss_pct: float | None = Field(default=None, ge=0, le=100, description='share of packets lost')
    corrupt_pct: float | None = Field(default=None, ge=0, le=100, description='share of packets corrupted')

    @model_validator(mode='after')
    def _something(self) -> 'ImpairmentParams':
        if not self.model_dump(exclude_none=True):
            raise ValueError(f'give one or more of {", ".join(type(self).model_fields)}')
        return self


class RateLimitParams(Strict):
    rate_kbit: int = Field(ge=8, description='the rate limit')


@kind
class LinkImpairment(Kind):
    name = 'link_impairment'
    description = 'Delay, jitter, loss or corruption on a switch interface (one direction, egress).'
    targets = 'port'
    requires = frozenset({'netem'})
    taxonomy = ('high_latency', 'jitter', 'packet_loss', 'packet_corruption')
    Params = ImpairmentParams

    def inject(self, t, p, ctx):
        q = p.model_dump(exclude_none=True)
        return [Call('qdisc.set', {'switch': t.node, 'interface': t.interface, **q})]

    def repair(self, t, p, ctx):
        return [Call('qdisc.clear', {'switch': t.node, 'interface': t.interface})]

    def check(self, t, p, ctx):
        return Call('switch.qdiscs', {'switch': t.node})

    def active(self, t, p, ctx, result):
        return t.interface in result.data.get('qdiscs', {})


@kind
class RateLimit(LinkImpairment):
    name = 'rate_limit'
    description = 'A rate limit on a switch interface: a capacity bottleneck.'
    requires = frozenset({'netem'})
    taxonomy = ('capacity_bottleneck',)
    Params = RateLimitParams


class MtuMismatchParams(Strict):
    mtu: int = Field(default=1000, ge=576, le=1499, description='the smaller MTU')


@kind
class MtuMismatch(Kind):
    name = 'mtu_mismatch'
    description = 'One end of a link has a smaller MTU: large packets are dropped, small ones pass.'
    targets = 'port'
    taxonomy = ('mtu_mismatch',)
    Params = MtuMismatchParams

    def inject(self, t, p, ctx):
        return [Call('port.set', {'switch': t.node, 'port': t.port, 'mtu': p.mtu})]

    def repair(self, t, p, ctx):
        return [Call('port.set', {'switch': t.node, 'port': t.port, 'mtu': 1500})]

    def check(self, t, p, ctx):
        return Call('switch.ports', {'switch': t.node})

    def active(self, t, p, ctx, result):
        return any(r['port'] == t.port and r['mtu'] != 1500 for r in result.data.get('ports', []))


class RouteMissingParams(Strict):
    to: RoutePrefix = Field(description="the destination of one of the router's static routes in the topology")


@kind
class RouteMissing(Kind):
    name = 'route_missing'
    description = 'A router lost one of its static routes: traffic to that network has no way on (or back).'
    targets = 'router'
    taxonomy = ('route_missing',)
    requires = frozenset({'routers'})
    Params = RouteMissingParams

    def inject(self, t, p, ctx):
        return [Call('route.delete', {'host': t.node, 'to': p.to})]

    def repair(self, t, p, ctx):
        return [Call('route.add', {'host': t.node, 'to': p.to, 'via': self._via(t, p, ctx.topology)})]

    def check(self, t, p, ctx):
        return Call('host.routes', {'host': t.node})

    def active(self, t, p, ctx, result):
        # gone until a route to the same network uses the same next hop again, however it was added
        via = self._via(t, p, ctx.topology)
        return not any(r['to'] == p.to and r['via'] == via for r in result.data.get('routes', []))

    def validate(self, targets, topology, p):
        super().validate(targets, topology, p)
        for t in targets:
            self._via(t, p, topology)

    @staticmethod
    def _via(t: Target, p: Any, topology: Topology) -> str:
        """The next hop the topology gives the route: what the owner puts back."""
        route = next((r for r in topology.routers[t.node].routes if r.to == p.to), None)
        if route is None:
            raise ValueError(f'route_missing: {t.node} has no static route to {p.to}')
        return route.via


def _bgp_neighbor(t: Target, p: Any, topology: Topology) -> Neighbor:
    bgp = topology.routers[t.node].bgp
    found = next((n for n in bgp.neighbors if n.ip == p.neighbor), None) if bgp else None
    if found is None:
        raise ValueError(f'{t.node} has no BGP neighbor {p.neighbor}')
    return found


def _neighbor(result: Result, ip: str) -> dict[str, Any]:
    return next((n for n in result.data.get('neighbors', []) if n['neighbor'] == ip), {})


class BgpNeighborParams(Strict):
    neighbor: str = Field(description="the address of one of the router's BGP neighbors")


@kind
class BgpSessionDown(Kind):
    name = 'bgp_session_down'
    description = 'A router has one of its BGP sessions shut down: the routes over it are gone, both ways.'
    targets = 'router'
    taxonomy = ('bgp_session_down',)
    requires = frozenset({'bgp'})
    Params = BgpNeighborParams

    def inject(self, t, p, ctx):
        return [Call('bgp.neighbor.set', {'host': t.node, 'neighbor': p.neighbor, 'admin': 'down'})]

    def repair(self, t, p, ctx):
        return [Call('bgp.neighbor.set', {'host': t.node, 'neighbor': p.neighbor, 'admin': 'up'})]

    def check(self, t, p, ctx):
        return Call('bgp.summary', {'host': t.node})

    def active(self, t, p, ctx, result):
        return _neighbor(result, p.neighbor).get('admin') == 'down'

    def validate(self, targets, topology, p):
        super().validate(targets, topology, p)
        for t in targets:
            _bgp_neighbor(t, p, topology)


class BgpPrefixParams(BgpNeighborParams):
    prefix: BgpPrefix = Field(description='the prefix refused from the neighbor (and every more-specific one)')


@kind
class BgpPrefixFiltered(Kind):
    name = 'bgp_prefix_filtered'
    description = "A router's inbound filter refuses a prefix from a neighbor: the network behind it is unreachable."
    targets = 'router'
    taxonomy = ('bgp_prefix_filtered',)
    requires = frozenset({'bgp'})
    Params = BgpPrefixParams

    def inject(self, t, p, ctx):
        return [Call('bgp.filter.add', self._args(t, p))]

    def repair(self, t, p, ctx):
        return [Call('bgp.filter.delete', self._args(t, p))]

    def check(self, t, p, ctx):
        return Call('bgp.summary', {'host': t.node})

    def active(self, t, p, ctx, result):
        return p.prefix in _neighbor(result, p.neighbor).get('deny_in', [])

    def validate(self, targets, topology, p):
        super().validate(targets, topology, p)
        for t in targets:
            if p.prefix in _bgp_neighbor(t, p, topology).deny_in:
                raise ValueError(f'{t.node} already refuses {p.prefix} from {p.neighbor} in the topology')

    @staticmethod
    def _args(t: Target, p: Any) -> dict[str, Any]:
        return {'host': t.node, 'neighbor': p.neighbor, 'direction': 'in', 'prefix': p.prefix}


class BgpHijackParams(Strict):
    prefix: BgpPrefix = Field(description="a more-specific prefix of another organization's network, announced here")


@kind
class BgpHijack(Kind):
    name = 'bgp_hijack'
    description = (
        "A router announces a more-specific prefix of another organization's network: the longer prefix wins "
        'everywhere, even at the real owner, so traffic for it goes to the wrong AS and loops back and forth.'
    )
    targets = 'router'
    taxonomy = ('bgp_hijack',)
    requires = frozenset({'bgp'})
    Params = BgpHijackParams

    def inject(self, t, p, ctx):
        return [Call('bgp.announce.add', {'host': t.node, 'prefix': p.prefix})]

    def repair(self, t, p, ctx):
        return [Call('bgp.announce.delete', {'host': t.node, 'prefix': p.prefix})]

    def check(self, t, p, ctx):
        return Call('bgp.summary', {'host': t.node})

    def active(self, t, p, ctx, result):
        return p.prefix in result.data.get('announce', [])

    def validate(self, targets, topology, p):
        super().validate(targets, topology, p)
        for t in targets:
            bgp = topology.routers[t.node].bgp
            if bgp is None:
                raise ValueError(f'bgp_hijack: {t.node} runs no BGP')
            if p.prefix in bgp.announce:
                raise ValueError(f'bgp_hijack: {t.node} already announces {p.prefix}')


class LinkFlapParams(Strict):
    period_s: float = Field(default=4, gt=0, description='seconds for one down-and-up cycle')


@kind
class LinkFlap(Kind):
    name = 'link_flap'
    description = (
        'A port goes down and up in turn (a bad cable or optic). Not repairable by configuration; '
        'for detection studies.'
    )
    targets = 'port'
    taxonomy = ('link_flapping',)
    repairable = False
    Params = LinkFlapParams

    def inject(self, t, p, ctx):
        return []

    def repair(self, t, p, ctx):
        return []

    def check(self, t, p, ctx):
        return Call('switch.ports', {'switch': t.node})

    def active(self, t, p, ctx, result):
        return False  # the flapping itself is the fault; state at any instant says little

    async def drive(self, evaluator, targets, p, ctx, stop):
        period = p.period_s * ctx.pace
        down = False
        try:
            while not stop.is_set():
                down = not down
                for t in targets:
                    await evaluator.call(
                        'port.set', {'switch': t.node, 'port': t.port, 'admin': 'down' if down else 'up'}
                    )
                try:
                    await asyncio.wait_for(stop.wait(), period / 2)
                except TimeoutError:
                    pass
        finally:
            for t in targets:
                await evaluator.call('port.set', {'switch': t.node, 'port': t.port, 'admin': 'up'})


# The 15 classes of a physical testbed's fault taxonomy, and the kind that produces each here.
TAXONOMY = {cls: k.name for k in KINDS.values() for cls in k.taxonomy}


# ---- a fault in an episode ------------------------------------------------------------------------
class Fault:
    """A scenario's fault bound to a topology: resolved targets, owner and label."""

    def __init__(
        self,
        spec: FaultSpec,
        topology: Topology,
        index: int,
        controller_target: str | None,
        pace: float = 1.0,
        seed: int = 0,
    ):
        self.spec, self.params = spec, parse_params(spec.kind, spec.params)
        self.kind = KINDS[spec.kind]
        self.targets = topology.select(spec.target)
        self.kind.validate(self.targets, topology, self.params)
        self.ctx = Context(topology=topology, controller_target=controller_target, index=index, pace=pace, seed=seed)
        self.inject_calls()  # what injecting would refuse, refused now
        owners = {topology.org_of(t.node) for t in self.targets}
        if None in owners or len(owners) != 1:
            raise ValueError(f'fault {spec.kind}: targets must all belong to one organization, got {owners}')
        self.owner: str = owners.pop()  # type: ignore[assignment]
        self.name = f'{spec.kind}@{",".join(map(str, self.targets))}'

    @property
    def requires(self) -> frozenset[str]:
        return self.kind.requires

    def label(self) -> dict[str, Any]:
        """The ground truth recorded when the fault is injected."""
        return {
            'fault': self.name,
            'kind': self.kind.name,
            'class': self.spec.label or self.kind.name,
            'owner': self.owner,
            'targets': [str(t) for t in self.targets],
            'params': self.spec.params,
            'repairable': self.kind.repairable,
        }

    def inject_calls(self) -> list[Call]:
        return [c for t in self.targets for c in self.kind.inject(t, self.params, self.ctx)]

    def repair_calls(self) -> list[Call]:
        return [c for t in self.targets for c in self.kind.repair(t, self.params, self.ctx)]

    def operations(self) -> set[str]:
        calls = [
            *self.inject_calls(),
            *self.repair_calls(),
            *(self.kind.check(t, self.params, self.ctx) for t in self.targets),
        ]
        return {c.operation for c in calls}

    async def inject(self, evaluator: EvaluatorView) -> list[Result]:
        return [await evaluator.call(c.operation, c.arguments) for c in self.inject_calls()]

    async def is_active(self, evaluator: EvaluatorView) -> bool:
        for t in self.targets:
            call = self.kind.check(t, self.params, self.ctx)
            result = await evaluator.call(call.operation, call.arguments)
            if result.ok and self.kind.active(t, self.params, self.ctx, result):
                return True
        return False


# ---- legitimate configuration ---------------------------------------------------------------------
class BaselineRule(BaseModel):
    """A flow or firewall rule a node holds before any fault, as its operator left it.

    Without these, a fault is the only rule on its node that is not a default, and finding it needs no
    diagnosis. A flow's cookie and priority are drawn like a fault's unless given.
    """

    model_config = ConfigDict(extra='forbid')
    target: Selector = Field(description='the nodes that hold it, as a fault target is written')
    flow: FlowRuleParams | None = Field(default=None, description="a flow on each switch: a flow_rule fault's params")
    firewall: FirewallRule | None = Field(default=None, description='a packet-filter rule on each host')

    @model_validator(mode='after')
    def _one(self) -> 'BaselineRule':
        if (self.flow is None) == (self.firewall is None):
            raise ValueError('a baseline rule is a flow or a firewall rule: give exactly one')
        return self


def baseline_calls(rules: list[BaselineRule], topology: Topology, seed: int) -> list[Call]:
    """The operations that put *rules* in place; ValueError if a rule does not fit *topology*."""
    names = variables(topology)
    calls = []
    for i, written in enumerate(rules):
        rule = BaselineRule.model_validate(substitute(written.model_dump(exclude_none=True), names))
        for t in topology.select(rule.target):
            if rule.flow is not None:
                if t.node not in topology.switches:
                    raise ValueError(f'baseline rule {i}: a flow needs a switch; {t.node} is not one')
                rng = random.Random(f'{seed}:baseline:{i}')
                flow = Flow(
                    priority=rule.flow.priority if rule.flow.priority is not None else random_priority(rng),
                    match=rule.flow.match,
                    actions=rule.flow.actions,
                    cookie=rule.flow.cookie or random_cookie(rng),
                )
                calls.append(Call('flow.add', {'switch': t.node, 'flow': flow.model_dump(exclude_none=True)}))
            elif rule.firewall is not None:
                if t.node not in topology.hosts and t.node not in topology.routers:
                    raise ValueError(f'baseline rule {i}: a firewall rule needs a host or router; {t.node} is neither')
                calls.append(
                    Call('firewall.add', {'host': t.node, 'rule': rule.firewall.model_dump(exclude_none=True)})
                )
    return calls


def baseline_conflicts(faults: list[FaultSpec], rules: list[BaselineRule], topology: Topology, seed: int) -> list[str]:
    """A fault's flow that shares a switch with a baseline flow it cannot be told apart from by outcome.

    Two kinds: the same cookie (the repair deletes flows by cookie, so it would delete the rule too),
    and matches that overlap (both draw their priority from one range, so the draw would decide which
    rule a packet meets, and with it whether the fault breaks anything).
    """
    names = variables(topology)
    legitimate = [
        (c.arguments['switch'], Flow.model_validate(c.arguments['flow']))
        for c in baseline_calls(rules, topology, seed)
        if c.operation == 'flow.add'
    ]
    out = []
    for i, spec in enumerate(faults):
        raw = spec.model_dump(by_alias=True, exclude_none=True)
        bound = Fault(FaultSpec.model_validate(substitute(raw, names)), topology, i, None, seed=seed)
        for c in bound.inject_calls():
            if c.operation != 'flow.add':
                continue
            switch, flow = c.arguments['switch'], Flow.model_validate(c.arguments['flow'])
            for there, rule in legitimate:
                if there != switch:
                    continue
                if flow.cookie and rule.cookie and int(flow.cookie, 16) == int(rule.cookie, 16):
                    out.append(f'fault {i} ({spec.kind}) and a baseline rule share cookie {flow.cookie} on {switch}')
                elif overlaps(flow.match, rule.match):
                    out.append(
                        f'fault {i} ({spec.kind}) overlaps the baseline flow {rule.match} on {switch}: '
                        'give the baseline flow a match no packet of the fault shares'
                    )
    return out


async def baseline_status(
    evaluator: EvaluatorView, rules: list[BaselineRule], topology: Topology, seed: int
) -> list[dict[str, Any]]:
    """Each baseline rule placed on a node (``node``, ``rule``), and whether it is still there (``kept``)."""
    out = []
    for call in baseline_calls(rules, topology, seed):
        if call.operation == 'flow.add':
            node, flow = call.arguments['switch'], Flow.model_validate(call.arguments['flow'])
            result = await evaluator.call('switch.flows', {'switch': node, 'cookie': flow.cookie})
            kept = result.ok and bool(result.data.get('flows'))
            text = flow.text()
        else:
            node, rule = call.arguments['host'], FirewallRule.model_validate(call.arguments['rule'])
            result = await evaluator.call('host.firewall', {'host': node})
            kept = result.ok and any(_same_rule(rule.text(), r) for r in result.data.get('rules', []))
            text = rule.text()
        out.append({'node': node, 'rule': text, 'kept': kept})
    return out


async def baseline_kept(evaluator: EvaluatorView, rules: list[BaselineRule], topology: Topology, seed: int) -> bool:
    """Every baseline rule is still in place: a repair that removed legitimate policy did more than repair."""
    return all(r['kept'] for r in await baseline_status(evaluator, rules, topology, seed))


async def apply_baseline(evaluator: EvaluatorView, rules: list[BaselineRule], topology: Topology, seed: int) -> None:
    """Put the scenario's legitimate rules in place, as the evaluator, before the baseline is measured."""
    for call in baseline_calls(rules, topology, seed):
        result = await evaluator.call(call.operation, call.arguments)
        if not result.ok:
            raise RuntimeError(f'baseline rule {call.operation} on {call.arguments}: {result.output}')


def parse_params(kind: str, params: dict[str, Any]) -> BaseModel:
    """*params* validated by fault *kind*'s ``Params``; ValueError if the kind or a parameter is wrong."""
    if kind not in KINDS:
        raise ValueError(f'unknown fault kind {kind!r}; known: {", ".join(KINDS)}')
    try:
        return KINDS[kind].Params.model_validate(params)
    except ValueError as exc:
        raise ValueError(f'fault {kind}: params: {exc}') from exc


def substitute(value: Any, variables: dict[str, str]) -> Any:
    """Replace ``${name}`` in strings, recursively."""
    if isinstance(value, str):
        out = value
        for key, replacement in variables.items():
            out = out.replace('${' + key + '}', replacement)
        if left := re.search(r'\$\{(\w+)\}', out):
            raise ValueError(f'unknown variable ${{{left.group(1)}}}; known: {", ".join(variables)}')
        return int(out) if out.isdigit() and out != value else out
    if isinstance(value, dict):
        return {k: substitute(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute(v, variables) for v in value]
    return value


def variables(topology: Topology) -> dict[str, str]:
    # with routers there is no one subnet: each host's network is its gateway's
    out = {} if topology.routed else {'subnet': topology.subnet}
    if topology.customer:
        out['customer_ip'] = topology.hosts[topology.customer].ip
        out['customer'] = topology.customer
        if topology.routed:
            out['customer_prefix'] = topology.network_of(topology.customer)
    if topology.service:
        out['service_ip'] = topology.hosts[topology.service].ip
        out['service'] = topology.service
        out['service_port'] = str(topology.service_port)
        if topology.routed:
            out['service_prefix'] = topology.network_of(topology.service)
    for name, h in topology.hosts.items():
        out[f'{name}_ip'] = h.ip
    return out
