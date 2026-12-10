"""The gateway every operation passes through, and the two views of the environment.

``Gateway.call`` runs one operation for one actor:

1. the operation exists and is in the actor's toolset;
2. the backend supports it here (``unsupported`` otherwise);
3. its parameters validate (``invalid``);
4. the actor may act on the node it names (``scope``): its own organization's
   nodes, every node for the native agent and the evaluator; monitors only read.
   An agent in a team has part of its organization: the nodes it operates, and
   the nodes of the agents under it only when it may read or change them;
   otherwise it is refused and told that an agent in its team operates the node.
   A node it does not operate is ``scope`` whether or not it exists;
5. the node, port or interface exists, and on a switch that carries other networks' traffic the
   call changes only this topology's part of it (``safety``);
6. limits: a write budget per episode and per minute, and dry-run (``limit``);

then it runs on the backend and publishes an ``operation`` event, visible to
the actor's organization (or only to the evaluator).

``OrgView`` is all an agent or monitor ever gets: its organization's tools.
``EvaluatorView`` is the runner's: unrestricted operations plus the backend's
evaluator primitives. Ground truth never passes through an ``OrgView``.
"""

import ipaddress
import time
from collections import deque
from collections.abc import Iterable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic.json_schema import GenerateJsonSchema

from ..telemetry import EventBus
from ..tools import Tool, ToolSet
from .backends import Backend
from .backends.base import Control, ExecResult, HttpResult
from .operations import (
    OPERATIONS,
    FlowAdd,
    FlowDelete,
    Params,
    Result,
    ShellHost,
    ShellSwitch,
    Spec,
    Toolset,
    denied,
)
from .topology import Topology


class Actor(BaseModel):
    model_config = ConfigDict(frozen=True)
    kind: Literal['agent', 'monitor', 'evaluator']
    org: str | None = None  # None for the evaluator; NATIVE for the native agent
    name: str = ''
    # An agent in a team: the nodes it operates (None: all of its organization's), the ones it may read
    # but not change, and those of the agents under it, which it asks about. Not recorded with the
    # actor: every operation event would repeat them.
    nodes: frozenset[str] | None = Field(default=None, exclude=True)
    reads: frozenset[str] = Field(default=frozenset(), exclude=True)
    manages: frozenset[str] = Field(default=frozenset(), exclude=True)

    @property
    def label(self) -> str:
        return self.name or (self.org or self.kind)


EVALUATOR = Actor(kind='evaluator', name='evaluator')


class Limits(BaseModel):
    model_config = ConfigDict(extra='forbid')
    max_writes: int | None = Field(default=200, description='changes per agent per episode')
    max_writes_per_minute: int | None = Field(default=60, description='changes per agent per minute')
    dry_run: bool = Field(default=False, description="agents' changes are recorded but not applied")


class Gateway:
    def __init__(self, backend: Backend, topology: Topology, bus: EventBus, *, limits: Limits | None = None):
        self.backend, self.topology, self.bus = backend, topology, bus
        self.limits = limits or Limits()
        self._writes: dict[str, deque[float]] = {}
        self._capabilities = backend.capabilities()

    @property
    def control(self) -> Control:
        return self.backend.control

    def supported(self, spec: Spec) -> bool:
        return self._capabilities.has(spec.name) and all(self._capabilities.has(f) for f in spec.requires)

    async def call(
        self, actor: Actor, operation: str, arguments: dict[str, Any], *, toolset: Toolset | None = None
    ) -> Result:
        started = time.monotonic()
        params: Params | None = None
        result = await self._call(actor, operation, arguments, toolset)
        if isinstance(result, tuple):
            params, result = result
        visibility = 'evaluator' if actor.kind == 'evaluator' else f'org:{actor.org}'
        self.bus.emit(
            'operation',
            actor.label,
            {
                'actor': actor.model_dump(),
                'operation': operation,
                'arguments': params.model_dump(exclude_none=True) if params else arguments,
                'ok': result.ok,
                'writes': OPERATIONS[operation].changes(params) if params and operation in OPERATIONS else None,
                'denied_by': result.denied_by,
                'output': result.output[:4000],
                'data': result.data,
                'seconds': round(time.monotonic() - started, 4),
            },
            subject=str(arguments.get('switch') or arguments.get('host') or ''),
            visibility=visibility,
        )
        return result

    async def _call(
        self, actor: Actor, operation: str, arguments: dict[str, Any], toolset: Toolset | None
    ) -> Result | tuple[Params, Result]:
        spec = OPERATIONS.get(operation)
        if spec is None:
            return denied('invalid', f'unknown operation {operation!r}')
        if toolset is not None and toolset not in spec.toolsets:
            return denied('invalid', f'{operation} is not in the {toolset} toolset')
        if not self.supported(spec):
            missing = [n for n in (spec.name, *spec.requires) if not self._capabilities.has(n)]
            return denied('unsupported', '; '.join(self._capabilities.why_not(n) for n in missing))
        try:
            params = spec.params.model_validate(arguments)
        except ValidationError as exc:
            problems = '; '.join(f'{".".join(map(str, e["loc"])) or "arguments"}: {e["msg"]}' for e in exc.errors())
            return denied('invalid', problems)
        reason = self._scope(actor, spec, params)
        if reason:
            return params, denied('scope', reason)
        reason = self._safety(spec, params)
        if reason:
            return params, denied('safety', reason)
        if spec.changes(params) and actor.kind != 'evaluator':
            reason = self._limit(actor)
            if reason:
                return params, denied('limit', reason)
            if self.limits.dry_run:
                return params, Result(ok=True, output=f'(dry run: {operation} recorded, not applied)')
        try:
            return params, await self.backend.apply(operation, params)
        except Exception as exc:  # a backend failure is reported to the caller, not raised
            return params, Result(ok=False, output=f'{type(exc).__name__}: {exc}')

    # ---- checks -------------------------------------------------------------------------------
    def scope(self, actor: Actor) -> tuple[list[str], list[str]]:
        """The nodes *actor* operates and the ones it may only read, all within its organization."""
        org_nodes = self.topology.operated(actor.org or '')
        own = [n for n in org_nodes if actor.nodes is None or n in actor.nodes]
        return own, [n for n in org_nodes if n in actor.reads and n not in own]

    def _scope(self, actor: Actor, spec: Spec, params: Params) -> str | None:
        if actor.kind == 'evaluator':
            return None
        if actor.kind == 'monitor' and spec.writes:
            return 'monitors may only read'
        node = getattr(params, spec.target, None) if spec.target else None
        if node is None:
            return None
        own, reads = self.scope(actor)
        if node in own or (node in reads and not spec.changes(params)):
            return None
        kind = (self.topology.kind_of(node) if self.topology.routed else None) or spec.target
        if node in reads:
            return f'{node!r} is a {kind} you can read but not change: an agent in your team operates it'
        if node in actor.manages:
            return f'{node!r} is a {kind} an agent in your team operates: ask that agent'
        return f'{node!r} is not a {kind} you operate (yours: {", ".join(n for n in own) or "none"})'

    def _safety(self, spec: Spec, params: Params) -> str | None:
        node = getattr(params, spec.target, None) if spec.target else None
        if node is not None and node not in self.topology.nodes:
            return f'no node {node!r}'
        # a host command on a switch would run on the machine itself
        if node is not None and not self.takes(spec, node):
            what = {'routed': 'router or a host with a gateway', 'bgp': 'router that runs BGP'}.get(spec.only or '')
            if what is None:  # where there are no routers, as it always read
                what = (
                    spec.target
                    if not self.topology.routed
                    else 'switch'
                    if spec.target == 'switch'
                    else 'host or router'
                )
            return f'{node!r} is not a {what}'
        port = getattr(params, 'port', None)
        if node is not None and isinstance(port, int) and port not in self.topology.ports(node):
            return f'{node} has no port {port} (ports: {", ".join(map(str, self.topology.ports(node)))})'
        neighbor = getattr(params, 'neighbor', None)
        bgp = self.topology.routers[node].bgp if node in self.topology.routers else None
        if neighbor is not None and bgp is not None and neighbor not in (known := [n.ip for n in bgp.neighbors]):
            # no operation adds a neighbor, so the topology's are all there are
            return f'{node} has no BGP neighbor {neighbor} (neighbors: {", ".join(known)})'
        interface = getattr(params, 'interface', None)
        if node is not None and interface is not None and interface not in self.topology.interfaces(node):
            return f'{interface!r} is not an interface of {node} ({", ".join(self.topology.interfaces(node))})'
        switch = self.topology.switches.get(node or '')
        if switch is not None and switch.carries_other_traffic:
            return self._other_traffic(spec, params, node or '')
        return None

    def _other_traffic(self, spec: Spec, params: Params, node: str) -> str | None:
        """Why *params* would change how *node* treats traffic of networks outside the topology, or None.

        The same for agents and the evaluator, so every backend of a topology refuses the same calls."""
        topo = self.topology
        why = f'{node} also carries traffic of networks outside this topology'
        ours = sorted(port for port, far in topo.neighbors(node) if far.node in topo.routers)
        if spec.name in ('controller.set', 'fail_mode.set'):
            return f'{why}: its controller and fail mode stay as they are'
        if isinstance(params, ShellSwitch) and spec.changes(params):
            return f"{why}: change it with the typed operations, which keep to this topology's traffic"
        if spec.name in ('port.set', 'qdisc.set', 'qdisc.clear'):
            port = getattr(params, 'port', None)
            interface = getattr(params, 'interface', None)
            if isinstance(interface, str):
                number = interface.removeprefix(f'{node}-eth')
                port = int(number) if number.isdigit() else None
            if port not in ours:
                return f'{why}: only its ports to routers change ({", ".join(map(str, ours)) or "none"})'
        if isinstance(params, FlowAdd) and not self._confined(params.flow.match, ours):
            return (
                f"{why}: a flow must match only this topology's traffic: in_port a port to a router "
                f'({", ".join(map(str, ours)) or "none"}), eth_src or eth_dst a MAC of a host or router, or '
                'ip_src or ip_dst inside a router network or a host address'
            )
        if isinstance(params, FlowDelete) and (params.all or params.cookie is None):
            return f'{why}: delete its flows by cookie'
        return None

    def _confined(self, match: dict[str, Any], ports: list[int]) -> bool:
        """Whether a flow *match* holds only for this topology's traffic (never its ``subnet``, which may be
        the range of the network the switch also carries)."""
        topo = self.topology
        networks = {i.network for r in topo.routers.values() for i in r.interfaces}
        networks |= {ipaddress.IPv4Network(f'{h.ip}/32') for h in topo.hosts.values()}
        macs = {m.lower() for m in topo.macs()}
        for key, value in match.items():
            if key == 'in_port' and str(value).isdigit() and int(str(value)) in ports:
                return True
            if key in ('eth_src', 'eth_dst') and str(value).lower() in macs:
                return True
            if key in ('ip_src', 'ip_dst'):
                try:
                    net = ipaddress.ip_network(str(value), strict=False)
                except ValueError:
                    continue
                if isinstance(net, ipaddress.IPv4Network) and any(net.subnet_of(n) for n in networks):
                    return True
        return False

    def takes(self, spec: Spec, node: str) -> bool:
        """Whether *spec* may act on *node*: a switch operation on a switch, a host operation on a host or a
        router (both are Linux machines), and the operations limited to some routers and hosts on those."""
        topo = self.topology
        if spec.target == 'switch':
            return node in topo.switches
        router, host = topo.routers.get(node), topo.hosts.get(node)
        if spec.only == 'bgp':
            return router is not None and router.bgp is not None
        if spec.only == 'routed':
            return router is not None or (host is not None and host.gateway is not None)
        return router is not None or host is not None

    def _limit(self, actor: Actor) -> str | None:
        now = time.monotonic()
        history = self._writes.setdefault(actor.label, deque())
        if self.limits.max_writes is not None and len(history) >= self.limits.max_writes:
            return f'write budget of {self.limits.max_writes} changes per episode is spent'
        if self.limits.max_writes_per_minute is not None:
            recent = sum(1 for t in history if now - t < 60)
            if recent >= self.limits.max_writes_per_minute:
                return f'at most {self.limits.max_writes_per_minute} changes per minute'
        history.append(now)
        return None

    # ---- views ---------------------------------------------------------------------------------
    def org_view(
        self,
        org: str,
        *,
        kind: Literal['agent', 'monitor'] = 'agent',
        name: str = '',
        toolset: Toolset = 'typed',
        nodes: Iterable[str] | None = None,
        reads: Iterable[str] = (),
        manages: Iterable[str] = (),
    ) -> 'OrgView':
        """*org*'s access, or one agent's part of it: the *nodes* it operates, the ones it only *reads*, and
        those of the agents under it (*manages*), whatever it may do there."""
        operates = None if nodes is None else frozenset(nodes)
        actor = Actor(
            kind=kind, org=org, name=name or org, nodes=operates, reads=frozenset(reads), manages=frozenset(manages)
        )
        return OrgView(self, actor, toolset)

    def evaluator(self) -> 'EvaluatorView':
        return EvaluatorView(self)


class _InlineSchema(GenerateJsonSchema):
    def generate_inner(self, schema):
        return self.resolve_ref_schema(super().generate_inner(schema)).copy()


class OrgView:
    """One organization's access, or one agent's part of it: its tools, scoped to its nodes."""

    def __init__(self, gateway: Gateway, actor: Actor, toolset: Toolset):
        self.gateway, self.actor = gateway, actor
        self.toolset: Toolset = toolset
        self.org = actor.org or ''

    @property
    def topology(self) -> Topology:
        return self.gateway.topology

    def nodes(self) -> list[str]:
        """The nodes it operates."""
        return self.gateway.scope(self.actor)[0]

    def reads(self) -> list[str]:
        """The nodes it may read but not change."""
        return self.gateway.scope(self.actor)[1]

    def _targets(self, spec: Spec) -> list[str]:
        """The nodes *spec* may name here: also the read-only ones when the operation can be a read."""
        own, reads = self.gateway.scope(self.actor)
        can_read = not spec.writes or spec.params in (ShellHost, ShellSwitch)  # a raw command is judged when it runs
        return [
            n for n in self.topology.nodes if self.gateway.takes(spec, n) and (n in own or (can_read and n in reads))
        ]

    def specs(self) -> list[Spec]:
        out = []
        for spec in OPERATIONS.values():
            if self.toolset not in spec.toolsets or not self.gateway.supported(spec):
                continue
            if self.actor.kind == 'monitor' and spec.writes:
                continue
            if not self._targets(spec):
                continue
            out.append(spec)
        return out

    def tools(self) -> ToolSet:
        return ToolSet(self._tool(spec) for spec in self.specs())

    def _tool(self, spec: Spec) -> Tool:
        schema = spec.params.model_json_schema(schema_generator=_InlineSchema)
        schema.pop('title', None)
        for name, prop in schema.get('properties', {}).items():
            prop.pop('title', None)
            if name == spec.target:
                prop['enum'] = self._targets(spec)

        async def handler(arguments: dict[str, Any]) -> str:
            return (await self.call(spec.name, arguments)).text()

        return Tool(spec.tool_name, spec.description, schema, handler)

    async def call(self, operation: str, arguments: dict[str, Any]) -> Result:
        return await self.gateway.call(self.actor, operation, arguments, toolset=self.toolset)


class EvaluatorView:
    """The runner's access: every operation on every node, and the evaluator primitives."""

    def __init__(self, gateway: Gateway):
        self.gateway = gateway
        self.backend = gateway.backend

    @property
    def topology(self) -> Topology:
        return self.gateway.topology

    @property
    def bus(self) -> EventBus:
        return self.gateway.bus

    async def call(self, operation: str, arguments: dict[str, Any]) -> Result:
        return await self.gateway.call(EVALUATOR, operation, arguments)

    async def http(
        self, host: str, method: str, url: str, body: dict[str, Any] | None = None, timeout: float = 3.0
    ) -> HttpResult:
        return await self.backend.http(host, method, url, body, timeout)

    async def exec(self, node: str, command: str, timeout: float = 30.0) -> ExecResult:
        return await self.backend.exec(node, command, timeout)

    async def start_service(self, host: str, service: str) -> None:
        await self.backend.start_service(host, service)

    async def service_state(self, host: str, service: str) -> dict[str, Any]:
        return await self.backend.service_state(host, service)

    async def write_file(self, host: str, path: str, content: str) -> None:
        await self.backend.write_file(host, path, content)

    async def snapshot(self, node: str) -> str:
        return await self.backend.snapshot(node)

    def has(self, feature: str) -> bool:
        return self.backend.capabilities().has(feature)

    @property
    def workdir(self) -> str:
        """Where workloads keep files on the hosts. The backend removes it, and stops every process whose
        command line names it, with the network, so no workload leaves anything behind."""
        return self.backend.workdir or '/tmp/nasma-workloads'
