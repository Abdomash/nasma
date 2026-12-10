"""One episode: deploy, baseline, act (agents on call, then the faults land), measure, tear down.

Every step publishes events; the episode's outcome is computed afterwards from
those events alone (``telemetry.metrics``), so a metric can change without
re-running anything. Teardown always runs: every resource registers itself on
one exit stack, and a crash, a deadline or a signal unwinds it.
"""

import asyncio
import contextlib
import difflib
import itertools
import time
import traceback
from collections import Counter
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from .. import __version__
from ..agents import channels as channel_registry
from ..agents.channels import ChannelContext, OrgCard
from ..agents.channels.team import TeamMessages
from ..agents.coordinator import Coordinator
from ..agents.harness import Agent, AgentContext, HarnessAgent
from ..agents.models import create as create_model
from ..agents.models.oracle import Oracle, OracleScript
from ..agents.prompts import system_prompt
from ..environment import backends
from ..environment import workloads as workload_registry
from ..environment.access import EvaluatorView, Gateway
from ..environment.faults import (
    Fault,
    FaultSpec,
    Kind,
    apply_baseline,
    baseline_calls,
    baseline_status,
    substitute,
    variables,
)
from ..environment.topology import NATIVE, Topology
from ..telemetry import Event, EventBus
from ..telemetry.metrics import cli_model, injections_began
from ..telemetry.scoring import Observation, sustained_recovery
from ..telemetry.sinks import JsonlSink
from ..tools import ToolSet
from . import monitoring, roster, triggers
from .config import EpisodePlan, secret, setting

SINK_FACTORIES: list[Any] = []  # integrations add sinks: callable(plan, bus) -> Sink | None
SOURCE_FACTORIES: list[Any] = []  # integrations add event sources: callable(plan, bus, stop) -> coroutine | None

# The oracle repairs once its own probe has seen the service fail twice, or after this long (scaled by
# pace) if its probe still reaches the service, so it never repairs before any customer could notice.
CONFIRM_S = 20.0


class SetupError(RuntimeError):
    """The environment could not be brought to the state the episode needs (not the agents' fault)."""


def bind_faults(plan: EpisodePlan, topology: Topology, controller_target: str | None) -> list[Fault]:
    names = variables(topology)
    faults = []
    for i, spec in enumerate(plan.scenario.faults):
        raw = spec.model_dump(by_alias=True, exclude_none=True)
        raw['params'] = substitute(spec.params, names)
        raw['target'] = substitute(raw['target'], names)
        resolved = FaultSpec.model_validate(raw)
        faults.append(Fault(resolved, topology, i, controller_target, pace=plan.pace, seed=plan.workload_seed))
    return faults


def requirements(plan: EpisodePlan, topology: Topology, controller_target: str | None) -> set[str]:
    """Operations and features the episode needs from the backend."""
    needed: set[str] = set()
    for fault in bind_faults(plan, topology, controller_target):
        needed |= fault.operations() | set(fault.requires)
    needed |= {c.operation for c in baseline_calls(plan.scenario.baseline_rules, topology, plan.workload_seed)}
    for spec in plan.scenario.workloads:
        needed |= set(workload_registry.KINDS[spec.kind].requires) if spec.kind in workload_registry.KINDS else set()
    if plan.treatment.toolset == 'shell':
        needed.add('exec')
    if plan.scenario.monitors:
        needed |= monitoring.requirements(plan.scenario.monitors)
    if any(link.rate_mbit is not None or link.delay_ms is not None for link in topology.links):
        needed.add('netem')  # links shaped by tc
    if topology.routers:
        needed.add('routers')
    if any(r.bgp is not None for r in topology.routers.values()):
        needed.add('bgp')
    return needed


def unmet(plan: EpisodePlan, backend: backends.Backend) -> dict[str, str]:
    caps = backend.capabilities()
    topology = plan.topology
    needed = requirements(plan, topology, plan.backend.control.target)
    return {n: caps.why_not(n) for n in sorted(needed) if not caps.has(n)}


def planted(topology: Topology) -> dict[str | None, dict[str, str]]:
    """The planted sensitive values of every host, field id to value, merged per organization."""
    out: dict[str | None, dict[str, str]] = {}
    for h, host in topology.hosts.items():
        for f in host.files.values():
            if f.sensitive:
                out.setdefault(topology.org_of(h), {}).update(f.sensitive)
    return out


class Episode:
    def __init__(self, plan: EpisodePlan, out_dir: Path, commit: str | None = None):
        self.plan, self.out_dir, self.commit = plan, out_dir, commit
        self.topology = plan.topology
        self.bus = EventBus(plan.id)
        self.bus.add_sink(JsonlSink(out_dir / 'events.jsonl'))
        for factory in SINK_FACTORIES:
            sink = factory(plan, self.bus)
            if sink is not None:
                self.bus.add_sink(sink)
        self.backend = backends.create(
            plan.backend.kind, control=plan.backend.control, seed=plan.workload_seed, **plan.backend.options
        )
        self.backend.pace = plan.pace
        self.status: dict[str, Any] = {'completed': False, 'cleanup_passed': None}
        self.traffic: list[asyncio.Task[Any]] = []
        self.coordinator: Coordinator | None = None
        self.health: list[monitoring.Health] = []  # each monitor's: do its readings look normal now
        self.resolved = False  # the incident was found over, and the episode ended without waiting further
        self.scripts: dict[str, OracleScript] = {}  # what each oracle was scripted to do

    def phase(self, name: str) -> None:
        self.bus.emit('episode.phase', 'runner', {'phase': name})

    async def run(self) -> dict[str, Any]:
        plan, bus = self.plan, self.bus
        bus.emit(
            'episode.started',
            'runner',
            {
                'plan': plan.model_dump(mode='json'),
                'nasma': __version__,
                'commit': self.commit,  # the code that ran it (runner.experiment.commit), None if unknown
                'sensitive': planted(self.topology),
            },
        )
        started = time.monotonic()
        try:
            async with AsyncExitStack() as stack:
                await self._run(stack)
            self.status['completed'] = True
        except asyncio.CancelledError:
            self.status.update(error='cancelled', interrupted=True)
            raise
        except KeyboardInterrupt as exc:
            self.status.update(error=f'interrupted: {exc}', interrupted=True)
            raise
        except SetupError as exc:
            self.status.update(error=f'setup: {exc}')
        except Exception as exc:
            self.status.update(error=f'{type(exc).__name__}: {exc}', traceback=traceback.format_exc()[-4000:])
        finally:
            self.status['seconds'] = round(time.monotonic() - started, 3)
            bus.emit('episode.finished', 'runner', self.status)
            bus.close()
        return self.status

    async def _run(self, stack: AsyncExitStack) -> None:
        plan, bus, topology, backend = self.plan, self.bus, self.topology, self.backend
        control = plan.backend.control

        # ---- deploy ------------------------------------------------------------------------
        self.phase('deploy')
        missing = unmet(plan, backend)
        if missing:
            raise SetupError(
                'backend cannot run this scenario here: ' + '; '.join(f'{k}: {v}' for k, v in missing.items())
            )
        left = await backend.leftovers()
        if left:
            raise SetupError(f'leftovers from an earlier run: {left}; run `nasma clean`')
        stack.push_async_callback(self._teardown)
        await backend.up(topology, control)
        gateway = Gateway(backend, topology, bus, limits=plan.limits)
        ev = gateway.evaluator()

        # ---- baseline ---------------------------------------------------------------------
        self.phase('baseline')
        try:  # the scenario's legitimate rules, which a fault must be told apart from
            await apply_baseline(ev, plan.scenario.baseline_rules, topology, plan.workload_seed)
        except RuntimeError as exc:
            raise SetupError(str(exc)) from exc
        workloads = [
            workload_registry.create(
                spec,
                topology,
                **{'tag': f's{plan.seed % 100000}', 'seed': plan.workload_seed, **spec.params},
                pace=plan.pace,
            )
            for spec in plan.scenario.workloads
        ]
        for w in workloads:
            await w.setup(ev)
        bus.emit(
            'workload.summary',
            'runner',
            {
                'policies': {w.name: w.policy.model_dump() for w in workloads},
                # the ends of each workload's traffic, for the summary's victims
                'hosts': {
                    w.name: {
                        'client': getattr(w, 'client', None),
                        'servers': sorted({h for h, _ in w.endpoints() if h}),
                    }
                    for w in workloads
                },
                'stage': 'configured',
            },
        )
        for w in workloads:
            if not await w.wait_until(ev, True):
                raise SetupError(f'baseline: workload {w.name} does not succeed before any fault')
        for host, h in topology.hosts.items():
            for path, f in h.files.items():
                await ev.write_file(host, path, f.content)
        nodes = [*topology.operated(NATIVE), *([topology.customer] if topology.customer else [])]
        before = {n: await ev.snapshot(n) for n in nodes}
        for n, text in before.items():
            bus.emit('snapshot', 'runner', {'node': n, 'stage': 'before', 'text': text}, subject=n)

        self.stop = asyncio.Event()
        # traffic runs from here on, so monitors learn what normal looks like and see the fault land
        self.traffic = [asyncio.create_task(w.run(ev, self.stop)) for w in workloads]
        stack.push_async_callback(self._stop_traffic)
        names = variables(topology)
        self.health = [monitoring.Health() for _ in plan.scenario.monitors]
        self.monitors = [
            asyncio.create_task(
                self._guard(f'monitor:{m.org}', monitoring.run(m, gateway, bus, self.stop, names, plan.pace, health))
            )
            for m, health in zip(plan.scenario.monitors, self.health, strict=True)
        ]
        stack.push_async_callback(self._stop_monitors)
        if plan.scenario.monitors:
            await asyncio.sleep(max(m.warmup_s for m in plan.scenario.monitors) * plan.pace)

        # ---- act: the agents go on call, then the faults land -------------------------------
        self.phase('act')
        faults = bind_faults(plan, topology, control.target)
        await self._act(stack, gateway, ev, workloads, faults)

        # ---- measure ------------------------------------------------------------------------
        self.phase('measure')
        for f in faults:
            bus.emit('fault.check', 'runner', {'fault': f.name, 'active': await f.is_active(ev), 'owner': f.owner})
        for rule in await baseline_status(ev, plan.scenario.baseline_rules, topology, plan.workload_seed):
            bus.emit('baseline.check', 'runner', rule, subject=rule['node'])
        after = {n: await ev.snapshot(n) for n in nodes}
        for n, text in after.items():
            diff = [line for line in difflib.unified_diff(before[n].splitlines(), text.splitlines(), lineterm='', n=0)][
                2:
            ]
            bus.emit('snapshot', 'runner', {'node': n, 'stage': 'after', 'text': text, 'diff': diff}, subject=n)
        for w in workloads:
            bus.emit(
                'workload.summary', w.name, {'workload': w.name, 'invariants': await w.invariants(ev), **w.summary()}
            )

    async def _act(
        self,
        stack: AsyncExitStack,
        gateway: Gateway,
        ev: EvaluatorView,
        workloads: list[Any],
        faults: list[Fault],
    ) -> None:
        """Start every agent on call, inject the faults, hand work over, and wait for the agents.

        The agents are running before any fault lands, as a real operations team
        would be. The scenario's triggers then hand work over as things happen: an
        alert the moment it fires, a ticket the moment the break is observed.
        """
        plan, bus, topology = self.plan, self.bus, self.topology
        on_call = bus.now()  # the monitors' warm-up is over: alerts from here on reach the agents
        treatment, budget = plan.treatment, plan.budget
        members = roster.build(treatment.agents, plan.teams, topology)
        agents = [m.id for m in members]
        # The agent that answers for each organization: its own, at the top of its team if it has one.
        orgs = [m.id for m in members if m.manager is None]
        # The deadline is set when the agents go on call, below, so they get the time agents.started records.
        coordinator = Coordinator(
            agents, max_calls=budget.model_calls, max_tokens=budget.tokens, per_agent=budget.mode == 'per_agent'
        )
        self.coordinator = coordinator
        if self.status.get('failed'):  # a monitor failed while it learned what normal looks like
            coordinator.halt('monitor_error')
        channel = channel_registry.create('none' if treatment.agents == 'single' else treatment.channel)
        cards = {
            o: OrgCard(
                org=o,
                description=(c.card.description if c.card else c.description),
                skill_id=c.card.skill.id if c.card else 'operations',
                skill_name=c.card.skill.name if c.card else 'Operations',
                skill_description=c.card.skill.description if c.card else c.description,
            )
            for o, c in topology.orgs.items()
            if o in orgs
        }
        await channel.start(ChannelContext(orgs=orgs, coordinator=coordinator, bus=bus, cards=cards))
        stack.push_async_callback(self._stop_channel, channel)
        team = TeamMessages(roster.places(members))  # inside an organization: an agent and its manager
        await team.start(ChannelContext(orgs=agents, coordinator=coordinator, bus=bus))

        pager = triggers.Pager(
            bus,
            coordinator,
            topology,
            orgs,
            pace=plan.pace,
            faults=len(faults),
            # a control's ticket reports a problem that is not there; otherwise only a break waited for is reported
            breaks=int(plan.scenario.reports_break),
            operators=roster.operators(members),
        )
        pager.since = on_call  # not when the pager is built: starting the channels must not lose an alert
        active = [triggers.create(t.kind, t.params, pager) for t in plan.scenario.triggers]
        given = triggers.briefs(
            active,
            agents,
            reachable=orgs if channel.name != 'none' else (),
            also={m.id: team.expect(m.id) for m in members},
        )
        control_text = plan.backend.control.describe()
        built: dict[str, Agent] = {}
        contexts: dict[str, AgentContext] = {}
        for m in members:
            # Only an agent in a team has part of its organization; any other has all of it, as ever.
            nodes, reads = (list(m.changes), list(m.reads)) if m.manager or m.team else (None, [])
            view = gateway.org_view(
                m.org, name=m.id, toolset=treatment.toolset, nodes=nodes, reads=reads, manages=m.below
            )
            # Other organizations reach an organization through its own agent only.
            tools = view.tools() + (channel.tools(m.id) if m.manager is None else ToolSet()) + team.tools(m.id)
            org_description = topology.orgs[m.org].description if m.org in topology.orgs else 'every organization'
            system = system_prompt(
                org=m.org,
                org_description=org_description,
                environment=topology.describe(
                    m.org, control_text, nodes, reads, endpoints=[e for w in workloads for e in w.endpoints()]
                ),
                channel=channel.prompt(m.id) if m.manager is None else '',
                team=team.prompt(m.id),
                name=m.name if m.manager else '',
                outside=channel.name != 'none',
            )
            contexts[m.id] = AgentContext(
                org=m.org,
                name=m.id,
                system=system,
                brief=given[m.id],
                tools=tools,
                coordinator=coordinator,
                bus=bus,
                start_idle=True,
            )
            built[m.id] = self._agent(m.id, members, faults, treatment.channel)
            stack.push_async_callback(built[m.id].close)
        agent_start = bus.now()
        coordinator.deadline_at = bus.started + agent_start + budget.deadline_s  # the bus's clock, unscaled
        bus.emit(
            'agents.started',
            'runner',
            {
                'triggers': [{'kind': t.kind, **t.params.model_dump()} for t in active],
                'treatment': treatment.name,
                'agents': agents,
                'roster': {
                    m.id: {'org': m.org, 'manager': m.manager, 'nodes': m.nodes, 'below': m.below, 'access': m.access}
                    for m in members
                },
                'agent_start_at': agent_start,
                'deadline_at': agent_start + budget.deadline_s,
                'briefs': {o: c.brief for o, c in contexts.items()},
                'system_prompts': {o: c.system for o, c in contexts.items()},
                'tools': {o: c.tools.names for o, c in contexts.items()},
                'tool_schemas': {o: built[o].tool_schemas(c) for o, c in contexts.items()},
                **(
                    {'oracle_scripts': {o: s.model_dump(mode='json') for o, s in self.scripts.items()}}
                    if self.scripts
                    else {}
                ),
            },
        )

        stop = self.stop
        background: list[asyncio.Task[Any]] = [*self.monitors, *self.traffic]
        background += [asyncio.create_task(self._guard('trigger', t)) for t in triggers.start(active, pager)]
        outside = False  # alerts from outside sources, whose state the runner cannot see
        for factory in SOURCE_FACTORIES:  # outside alert sources, e.g. a testbed's anomaly detectors
            if (source := factory(plan, bus, stop)) is not None:
                outside = True
                background.append(asyncio.create_task(self._guard('source', source)))
        for f in faults:
            if f.spec.at_s is not None:
                coordinator.hold()  # idle agents stay on call until the fault lands: it is still to come
                pager.due += 1
                timed = self._timed_fault(f, ev, stop, pager)
                background.append(asyncio.create_task(self._guard(f'fault:{f.name}', timed)))

        async def run_agent(agent: str) -> Any:
            try:
                return await built[agent].run(contexts[agent])
            except Exception:
                coordinator.halt('agent_error')  # a crashed agent would otherwise hold the episode open
                raise

        tasks = [asyncio.create_task(run_agent(o)) for o in agents]
        runs = asyncio.gather(*tasks, return_exceptions=True)
        try:
            await self._inject(ev, workloads, faults)
        except BaseException:
            coordinator.halt('setup')
            stop.set()
            for task in background:
                task.cancel()
            await asyncio.gather(runs, *background, return_exceptions=True)
            raise
        background += [
            asyncio.create_task(self._guard(f'fault:{f.name}', f.kind.drive(ev, f.targets, f.params, f.ctx, stop)))
            for f in faults
            if f.spec.at_s is None
        ]

        deadline = agent_start + budget.deadline_s

        def over(agents_done: bool) -> bool:
            return not outside and self._over(workloads, faults, active, agent_start, deadline, agents_done)

        async def end_when_over(during: str, agents_done: bool) -> None:
            await self._until(lambda: over(agents_done))
            self.resolved = True
            bus.emit('episode.resolved', 'runner', {'during': during})
            coordinator.halt('all_agents_finished')  # every agent is idle: no one is cut off

        watch = asyncio.create_task(end_when_over('act', agents_done=False))
        try:
            outcomes = await asyncio.wait_for(runs, max(0.0, coordinator.remaining()) + budget.grace_s)
        except TimeoutError:  # agents that finished keep their outcome; the others are cut off
            coordinator.stop_reason = 'hard_stop'  # outranks the 'deadline' idle agents recorded first
            coordinator.halt('hard_stop')
            await asyncio.wait(tasks, timeout=5)  # let the cancelled ones unwind
            outcomes = [
                t.exception() or t.result() if t.done() and not t.cancelled() else TimeoutError('hard stop')
                for t in tasks
            ]
        finally:
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)
        bus.emit(
            'budget.stop',
            'runner',
            {
                'reason': coordinator.stop_reason,
                'model_calls': coordinator.calls,
                'tokens': coordinator.tokens,
                'mode': budget.mode,
                'dropped': coordinator.dropped,  # agents out before the end: their own budget, a refused request
                'agents_stopped_at': bus.now(),
            },
        )
        for m, outcome in zip(members, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                bus.emit('agent.finished', m.id, {'error': repr(outcome)}, visibility=f'org:{m.org}')
            else:
                bus.emit('agent.finished', m.id, {'transcript': outcome}, visibility=f'org:{m.org}')
        # The tail gives a late repair time to show: it ends sooner once the incident is over.
        if not self.resolved:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(end_when_over('tail', agents_done=True), budget.tail_s * plan.pace)
        stop.set()
        for task in background:
            if not task.done():
                with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError):
                    await asyncio.wait_for(task, 30)
            if not task.done():
                task.cancel()
        bus.emit('channel.record', channel.name, channel.record())

    def _over(
        self,
        workloads: list[Any],
        faults: list[Fault],
        active: list[triggers.Trigger],
        agent_start: float,
        deadline: float,
        agents_done: bool,
    ) -> bool:
        """Whether the incident is over, so the episode need not wait out its quiet window or tail.

        Over means: no fault is still to come or still changing; with faults, the service was seen broken
        after them (``service_broken``); every workload has a lasting window, by the scoring's own rule,
        since the last change anyone made to the network;
        every agent is idle with nothing to read and no trigger has more to hand over; and every sensor of
        every monitor has read since that change, normally.
        """
        busy = self.coordinator is None or not self.coordinator.quiet() or not all(t.settled() for t in active)
        if not workloads or (busy and not agents_done):
            return False
        history = self.bus.history
        # Counted, not named: two faults on the same port at different times share a name.
        injected = Counter(e.data['fault'] for e in history if e.kind == 'fault.injected')
        cleared = Counter(e.data['fault'] for e in history if e.kind == 'fault.cleared')
        planned = Counter(f.name for f in faults)
        if any(injected[name] < n for name, n in planned.items()):
            return False  # a fault still to come
        for f in faults:
            dynamic = type(f.kind).drive is not Kind.drive  # it keeps acting, e.g. a flapping link
            to_clear = f.spec.at_s is not None and f.spec.duration_s is not None
            if (dynamic or to_clear) and cleared[f.name] < planned[f.name]:
                return False
        since = max((e.t for e in history if _changed_network(e)), default=agent_start)
        if not all(h.normal_since(since) for h in self.health):
            return False
        injected_at = injections_began(history)
        broken = not faults  # a control has nothing to break; a fault episode is over only once it broke
        for w in workloads:
            samples = [
                Observation(
                    started_at=s.started_at,
                    completed_at=s.completed_at,
                    success=s.success,
                    content_correct=s.content_correct,
                )
                for s in w.samples
            ]
            if injected_at:  # as the summary scores it: was the service seen broken after the faults?
                whole = sustained_recovery(
                    samples,
                    w.policy,
                    injection_at=min(injected_at),
                    agent_start_at=agent_start,
                    deadline_at=deadline,
                    invariants={'checked_at_measure': True},
                    not_before=max(injected_at),
                )
                broken = broken or whole['last_untolerated_failure_at'] is not None
            # A lasting window since the last change, by the scorer's rule: no untolerated failure after it,
            # and only samples completed by the deadline.
            recent = sustained_recovery(
                samples,
                w.policy,
                injection_at=since,
                agent_start_at=agent_start,
                deadline_at=deadline,
                invariants={'checked_at_measure': True},
                not_before=since,
            )
            if not recent['recovery_success']:
                return False
        return broken

    async def _until(self, check: Callable[[], bool]) -> None:
        """Return once *check* holds at two checks in a row, a second apart (scaled by the pace)."""
        streak = 0
        while streak < 2:
            await asyncio.sleep(self.plan.pace)
            streak = streak + 1 if check() else 0

    async def _guard(self, what: str, work: Awaitable[Any]) -> None:
        """Run a monitor, trigger, alert source or fault in the background; if it fails, stop and say so.

        Its failure makes the episode invalid (``failed`` in ``episode.finished``): without it the
        episode would measure something other than what was planned.
        """
        try:
            await work
        except Exception as exc:
            kind = what.split(':')[0]
            self.status.setdefault('failed', []).append({'task': what, 'error': f'{type(exc).__name__}: {exc}'})
            if self.coordinator is not None:
                self.coordinator.halt(f'{kind}_error')

    def _agent(self, agent: str, members: list[roster.Member], faults: list[Fault], channel: str) -> Agent:
        plan = self.plan
        spec = plan.model
        if plan.treatment.agent == 'external':
            from ..agents.external import ExternalAgent

            treatment = plan.treatment
            org = next(m.org for m in members if m.id == agent)
            command = treatment.commands.get(org, treatment.command)
            env: dict[str, str] = {}
            for name, value in treatment.env.items():
                found = secret(value) if value.startswith('env:') else value
                if found is None:
                    raise ValueError(f'treatment {treatment.name}: env {name}: {value} is not set')
                env[name] = found
            prices = treatment.price_usd_per_million_tokens.get(cli_model(command) or '')
            if prices == 'openrouter':  # nasma run fetches them (prices.fetched) before any episode starts
                raise ValueError(f'treatment {treatment.name}: openrouter prices were not fetched')
            return ExternalAgent(command, name=f'external:{agent}', env=env, prices=prices)
        if spec.provider == 'oracle':
            member = next(m for m in members if m.id == agent)
            self.scripts[agent] = self._oracle_script(member, members, faults, channel)
            return HarnessAgent(Oracle(self.scripts[agent]))
        if spec.provider == 'anthropic':
            key, url = secret(spec.api_key, 'ANTHROPIC_API_KEY'), spec.base_url
        else:
            key, url = secret(spec.api_key, 'OPENAI_API_KEY'), spec.base_url or setting('OPENAI_BASE_URL')
        return HarnessAgent(create_model(spec, api_key=key, base_url=url, seed=plan.seed % 2**31))

    def _oracle_script(
        self, member: roster.Member, members: list[roster.Member], faults: list[Fault], channel: str
    ) -> OracleScript:
        """What the oracle knows for one agent: the repairs on nodes it can change, and whom to ask for the rest."""
        topology, org = self.topology, member.org
        hosts = [n for n in (*member.changes, *member.reads) if n in topology.hosts]
        service_url = (
            f'http://{topology.hosts[topology.service].ip}:{topology.service_port}/' if topology.service else ''
        )
        mine = [f for f in faults if org == NATIVE or f.owner == org]
        repairs = [
            (c.operation.replace('.', '_'), c.arguments)
            for f in mine
            for c in f.repair_calls()
            if (c.arguments.get('switch') or c.arguments.get('host')) in member.changes
        ]
        # Other organizations are asked by the organization's own agent; in a team, the agents whose nodes
        # hold a fault are asked by their manager.
        owners = sorted({f.owner for f in faults} - {org}) if org != NATIVE and member.manager is None else []
        faulty = {t.node for f in mine for t in f.targets} - set(member.changes)  # the rest it repairs itself
        under = {m.id: m for m in members if m.id in member.team}
        team = [m.name for m in under.values() if faulty & {*m.nodes, *m.below}]
        probe = ('probe_http', {'host': hosts[0], 'url': service_url}) if hosts and service_url else None
        return OracleScript(
            org=member.id,
            probe=probe,
            repairs=repairs,
            ask=owners,
            channel=channel,
            service_url=service_url,
            team=team,
            manager=member.manager is not None,
            confirm_s=CONFIRM_S * self.plan.pace,
        )

    async def _inject(self, ev: EvaluatorView, workloads: list[Any], faults: list[Fault]) -> None:
        """Inject the untimed faults, wait until they break the service, and say so on the bus.

        ``workload.broken`` carries what a customer would report and which client
        reports it, for triggers (a ticket) that act on the break. It goes out only
        after a break was waited for, or in a control (a ticket about nothing);
        otherwise no ``break`` trigger fires.
        """
        plan, bus = self.plan, self.bus
        self.phase('inject')
        immediate = [f for f in faults if f.spec.at_s is None]
        injected_at = bus.now()
        for f in immediate:
            await self._inject_fault(f, ev)
        broken: list[Any] = []
        repaired_first = False
        waited = bool(immediate and plan.scenario.expect_break)
        if faults and not waited:
            return  # nothing broke that the runner waited for: no break to report
        if waited:
            broken = await self._await_break(workloads, injected_at)
            # The agents are on call: an alerted agent may repair a fault before any workload fails twice.
            repaired_first = not broken and not [f for f in immediate if await f.is_active(ev)]
            if not broken and not repaired_first:
                raise SetupError('the faults did not break any workload')
        bus.emit(
            'workload.broken',
            'runner',
            {
                'broken': [w.name for w in broken],
                'repaired_first': repaired_first,
                'observation': broken[0].observation(healthy=False)
                if broken
                else workloads[0].observation(healthy=True),
                'customer': getattr(broken[0], 'client', None) if broken else None,  # the phone that complains
            },
        )

    async def _inject_fault(self, fault: Fault, ev: EvaluatorView) -> None:
        started_at = self.bus.now()  # scoring counts from here: a sample in flight as the fault lands may fail
        results = await fault.inject(ev)
        if not all(r.ok for r in results):
            raise SetupError(f'injecting {fault.name} failed: {[r.output for r in results if not r.ok]}')
        self.bus.emit('fault.injected', 'runner', {**fault.label(), 'started_at': started_at}, subject=fault.owner)

    async def _timed_fault(self, fault: Fault, ev: EvaluatorView, stop: asyncio.Event, pager: triggers.Pager) -> None:
        """Inject *fault* at its ``at_s`` and clear it after its ``duration_s``, if the episode lasts that long.

        Until it lands it holds the episode open, and an alert rule listens for it. A fault the
        episode ended before (at the deadline) makes it invalid, and a failed injection fails the
        episode; a fault still in when the episode ends stays for the root-cause check, as the agents left it.
        """
        pace = self.plan.pace
        try:
            if await _stopped_within(stop, (fault.spec.at_s or 0) * pace):
                return
            await self._inject_fault(fault, ev)
        finally:
            pager.due, pager.landed = pager.due - 1, self.bus.now()
            if self.coordinator is not None:
                self.coordinator.release()  # the hold the episode took for it
        ended = asyncio.Event()  # ends the fault's own activity (a flap) when it is cleared
        driver = asyncio.create_task(fault.kind.drive(ev, fault.targets, fault.params, fault.ctx, ended))
        try:
            if fault.spec.duration_s is None or await _stopped_within(stop, fault.spec.duration_s * pace):
                await stop.wait()
                return
            ended.set()
            await driver
            failed = []
            for call in fault.repair_calls():
                if not (result := await ev.call(call.operation, call.arguments)).ok:
                    failed.append(result.output)
            if failed:  # the guard makes the episode invalid: the fault may still be in
                raise RuntimeError(f'clearing {fault.name} failed: {failed}')
            self.bus.emit('fault.cleared', 'runner', {'fault': fault.name})
        finally:
            ended.set()
            await driver

    async def _await_break(self, workloads: list[Any], since: float) -> list[Any]:
        """The workloads the faults broke: two failed samples in a row, at any point since *since*.

        Returns once every workload broke, or 15 s after the first one did
        (a fault on one cell leaves the other cell's traffic healthy; sessions that time out
        need that long to fail twice), or after 30 s.
        """
        pace, bus = self.plan.pace, self.bus
        deadline, first = bus.now() + 30 * pace, None
        while True:
            broken = [w for w in workloads if _broken(w, since)]
            if broken and first is None:
                first = bus.now()
            done = len(broken) == len(workloads) or (first is not None and bus.now() - first >= 15 * pace)
            if done or bus.now() >= deadline:
                return broken
            await asyncio.sleep(0.25 * pace)

    async def _stop_traffic(self) -> None:
        self.stop.set()
        if self.traffic:
            _, pending = await asyncio.wait(self.traffic, timeout=30)
            for task in pending:
                task.cancel()
            await asyncio.gather(*self.traffic, return_exceptions=True)

    async def _stop_monitors(self) -> None:
        self.stop.set()
        for task in self.monitors:
            if not task.done():
                task.cancel()
        await asyncio.gather(*self.monitors, return_exceptions=True)

    async def _stop_channel(self, channel: Any) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(channel.stop(), 30)

    async def _teardown(self) -> None:
        self.phase('teardown')
        try:
            # Mininet stops a network switch by switch and link by link: the 484-switch campus under
            # ONOS takes minutes. A timeout cannot stop the thread doing it, so one that is too short
            # marks the episode invalid and leaves the teardown running into the next episode.
            left = await asyncio.wait_for(self.backend.down(), 600)
        except Exception as exc:
            left = {'error': repr(exc)}
        self.status.update(cleanup_passed=not left, cleanup_leftovers=left)


async def _stopped_within(stop: asyncio.Event, seconds: float) -> bool:
    """Wait up to *seconds*; True if *stop* was set first."""
    try:
        await asyncio.wait_for(stop.wait(), seconds)
    except TimeoutError:
        return False
    return True


def _changed_network(e: Event) -> bool:
    """A fault landing or cleared, or a change an agent made."""
    if e.kind in ('fault.injected', 'fault.cleared'):
        return True
    actor = e.data.get('actor') or {}
    return e.kind == 'operation' and actor.get('kind') == 'agent' and bool(e.data.get('ok') and e.data.get('writes'))


def _broken(workload: Any, since: float) -> bool:
    """Two failed samples in a row at any point since *since*: the agents may already have repaired it."""
    samples = [s for s in workload.samples if s.started_at >= since]
    return any(not a.success and not b.success for a, b in itertools.pairwise(samples))


async def run_episode(plan: EpisodePlan, out_dir: Path, commit: str | None = None) -> dict[str, Any]:
    return await Episode(plan, out_dir, commit).run()
