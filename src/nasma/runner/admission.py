"""Admit scenarios on fresh environments, with no model.

For every scenario and repeat, on a fresh environment, with the repeat's own seeds:

1. the workload succeeds before any fault, with the scenario's baseline rules in place;
2. the faults break it, and every root-cause check fires;
3. when the scenario wakes its agents on alerts, an alert pages an agent through the
   scenario's own triggers once the faults land (with no fault, once the warm-up is
   over: an alert before the agents go on call reaches no one);
4. the owners' scripted repairs, applied one fault at a time *through the owning
   organization's own view* (its scope, with the typed toolset), keep it broken
   until the last one, then restore it (this verifies masking), and leave the
   baseline rules in place;
5. the root causes clear and the workload's invariants hold;
6. with no fault, service is preserved and nothing drifts;
7. teardown leaves nothing behind.

Customer traffic runs throughout, one sampler per workload as in an episode, so
monitors learn it and detectors that watch traffic can fire; the checks read its
samples. A scenario is admitted when every check passes on every repeat. Repairs
are proved with the typed toolset only: a treatment with ``toolset: shell`` may
have no command for a repair that admission made, and the report says so. Alerts
from an integration's outside sources are not started here, so a page they would
send is reported as not verified rather than failed.
"""

import asyncio
import re
import time
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from ..agents.coordinator import Coordinator
from ..environment import backends
from ..environment import workloads as workload_registry
from ..environment.access import Gateway
from ..environment.faults import apply_baseline, baseline_kept, variables
from ..environment.topology import NATIVE
from ..telemetry import EventBus
from ..telemetry.sinks import JsonlSink
from . import monitoring, roster, triggers
from .config import EpisodePlan, Experiment, Paths, Scenario, plan
from .episode import bind_faults, unmet

PAGE_WAIT_S = 60  # how long an alert gets to page someone, after any delay the trigger adds; at pace 1
# How long a partial repair gets to show three failed samples in a row. It returns as soon as they are
# in, so only a repair that did restore service waits it out.
STILL_BROKEN_WAIT_S = 45


def wakes_on_alerts(scenario: Scenario) -> bool:
    """A trigger hands work over on an alert, so the agents hear of the problem only if one fires."""
    return any(t.kind == 'alert' or (t.kind == 'rule' and t.params.get('on') == 'alert') for t in scenario.triggers)


def _page_wait(scenario: Scenario, pace: float) -> float:
    delays = [float((t.params.get('when') or {}).get('delay_s') or 0) for t in scenario.triggers]
    return (PAGE_WAIT_S + max(delays, default=0)) * pace


class Traffic:
    """One sampler per workload, running from the baseline to the end; the checks read its samples."""

    def __init__(self, ev: Any, workloads: list[Any], bus: EventBus):
        self.workloads, self.bus = workloads, bus
        self.stop = asyncio.Event()
        self.tasks = [asyncio.create_task(w.run(ev, self.stop)) for w in workloads]

    async def close(self) -> None:
        self.stop.set()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    def _since(self, w: Any, since: float) -> list[bool]:
        return [s.success for s in w.samples if s.started_at >= since]

    async def _until(self, done: Any, timeout: float) -> bool:
        """Wait for samples until *done()* says True or False, or *timeout* passes (False)."""
        queue = self.bus.queue(lambda e: e.kind == 'workload.sample')
        loop = asyncio.get_running_loop()
        until = loop.time() + timeout
        try:
            while (verdict := done()) is None:
                if failed := [t for t in self.tasks if t.done() and t.exception()]:
                    raise RuntimeError(f'a workload stopped: {failed[0].exception()}')
                left = until - loop.time()
                if left <= 0:
                    return False
                try:
                    await asyncio.wait_for(queue.get(), min(left, 1.0))
                except TimeoutError:
                    pass
            return verdict
        finally:
            self.bus.unsubscribe(queue)

    async def streak(self, want: bool, *, since: float, consecutive: int, timeout: float, every: bool) -> bool:
        """Every workload (or, *every* False, any of them) has *consecutive* samples in a row of outcome *want*."""

        def reached(w: Any) -> bool:
            outcomes = self._since(w, since)
            return len(outcomes) >= consecutive and all(o == want for o in outcomes[-consecutive:])

        def done() -> bool | None:
            hits = [reached(w) for w in self.workloads]
            return True if (all(hits) if every else any(hits)) else None

        return await self._until(done, timeout)

    async def steady(self, *, since: float, samples: int, timeout: float) -> bool:
        """The first *samples* samples of every workload since *since* all succeed."""

        def done() -> bool | None:
            outcomes = [self._since(w, since)[:samples] for w in self.workloads]
            if not all(all(o) for o in outcomes):
                return False
            return True if all(len(o) == samples for o in outcomes) else None

        return await self._until(done, timeout)


async def _paged(bus: EventBus, since: float, timeout: float) -> bool:
    """An alert raised at or after *since* has paged an agent through the triggers, or does within *timeout*."""

    def by_alert(e: Any) -> bool:
        alerts = {a.id for a in bus.of('alert')}
        return e.kind == 'trigger' and e.t >= since and e.data.get('cause') in alerts

    if any(by_alert(e) for e in bus.of('trigger')):
        return True
    queue = bus.queue(by_alert)
    try:
        return await asyncio.wait_for(queue.get(), timeout) is not None
    except TimeoutError:
        return False
    finally:
        bus.unsubscribe(queue)


async def _start_triggers(plan: EpisodePlan, bus: EventBus, stack: AsyncExitStack, faults: int) -> None:
    """The scenario's triggers, as in an episode, paging a coordinator whose agents never take the work."""
    members = roster.build(plan.treatment.agents, plan.teams, plan.topology)
    coordinator = Coordinator([m.id for m in members], max_calls=0, deadline_at=time.monotonic() + 1e9)
    orgs = [m.id for m in members if m.manager is None]
    pager = triggers.Pager(
        bus, coordinator, plan.topology, orgs, pace=plan.pace, faults=faults, operators=roster.operators(members)
    )
    tasks = triggers.start([triggers.create(t.kind, t.params, pager) for t in plan.scenario.triggers], pager)

    async def stop() -> None:
        coordinator.halt('admission_over')
        await asyncio.gather(*tasks, return_exceptions=True)

    stack.push_async_callback(stop)


async def admit_once(plan: EpisodePlan, log: Path | None = None) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    topology = plan.topology
    backend = backends.create(
        plan.backend.kind, control=plan.backend.control, seed=plan.workload_seed, **plan.backend.options
    )
    backend.pace = plan.pace
    missing = unmet(plan, backend)
    if missing:
        return {'skipped': '; '.join(f'{k}: {v}' for k, v in missing.items())}
    left = await backend.leftovers()
    if left:
        return {'error': f'leftovers from an earlier run: {left}'}
    bus = EventBus(f'admit-{plan.id}')
    if log:
        bus.add_sink(JsonlSink(log))
    stop = asyncio.Event()
    watched = wakes_on_alerts(plan.scenario)
    outside = sorted(plan.integrations)  # integrations may send alerts from outside sources admission does not run
    pace = plan.pace
    try:
        async with AsyncExitStack() as stack:

            async def down() -> None:
                checks['leftovers'] = await backend.down()

            stack.push_async_callback(down)  # before up(), so a half-built network is still removed
            await backend.up(topology, plan.backend.control)
            gateway = Gateway(backend, topology, bus)
            ev = gateway.evaluator()
            await apply_baseline(ev, plan.scenario.baseline_rules, topology, plan.workload_seed)
            workloads = [
                workload_registry.create(
                    s,
                    topology,
                    **{'tag': f'admit{plan.repeat}', 'seed': plan.workload_seed, **s.params},
                    pace=pace,
                )
                for s in plan.scenario.workloads
            ]
            for w in workloads:
                await w.setup(ev)
            traffic = Traffic(ev, workloads, bus)
            stack.push_async_callback(traffic.close)
            checks['baseline'] = await traffic.streak(True, since=0, consecutive=3, timeout=40 * pace, every=True)
            nodes = [*topology.operated(NATIVE), *([topology.customer] if topology.customer else [])]
            before = {n: await ev.snapshot(n) for n in nodes}
            faults = bind_faults(plan, topology, plan.backend.control.target)
            if watched:  # as in an episode: monitors learn normal, then the agents go on call
                names = variables(topology)
                tasks = [
                    asyncio.create_task(monitoring.run(m, gateway, bus, stop, names, pace))
                    for m in plan.scenario.monitors
                ]

                async def stop_monitors() -> None:
                    stop.set()
                    await asyncio.gather(*tasks, return_exceptions=True)

                stack.push_async_callback(stop_monitors)
                await asyncio.sleep(max((m.warmup_s for m in plan.scenario.monitors), default=0) * pace)
                await _start_triggers(plan, bus, stack, len(faults))
            on_call = bus.now()  # an alert before this reaches no one

            async def check_paged(since: float) -> None:
                if not plan.scenario.monitors and outside:
                    checks['alert_paging'] = f'external paging not verified ({", ".join(outside)})'
                elif await _paged(bus, since, _page_wait(plan.scenario, pace)):
                    checks['alert_paged'] = True
                elif outside:
                    checks['alert_paging'] = f'external paging not verified ({", ".join(outside)})'
                else:
                    checks['alert_paged'] = False

            if faults:
                injected_at = bus.now()
                for f in faults:
                    results = await f.inject(ev)
                    checks.setdefault('injected', True)
                    checks['injected'] = checks['injected'] and all(r.ok for r in results)
                if plan.scenario.expect_break:
                    checks['broken'] = await traffic.streak(  # any: a fault on one cell leaves the other healthy
                        False, since=injected_at, consecutive=2, timeout=30 * pace, every=False
                    )
                checks['root_causes_fire'] = all([await f.is_active(ev) for f in faults if f.kind.repairable])
                if watched and any(f.kind.repairable for f in faults):
                    await check_paged(injected_at)
                repairable = [i for i, f in enumerate(faults) if f.kind.repairable]
                for i in repairable:
                    f = faults[i]
                    owner = gateway.org_view(f.owner)
                    results = [await owner.call(c.operation, c.arguments) for c in f.repair_calls()]
                    checks[f'repair_{i}_with_owner_tools'] = all(r.ok for r in results)
                    repaired_at = bus.now()
                    if i == repairable[-1]:
                        checks[f'after_repair_{i}_restored'] = await traffic.streak(
                            True, since=repaired_at, consecutive=3, timeout=60 * pace, every=True
                        )
                    else:  # a failing sample can take its requests' timeouts (6 s for an order), so 3 take ~25 s
                        checks[f'after_repair_{i}_still_broken'] = await traffic.streak(
                            False, since=repaired_at, consecutive=3, timeout=STILL_BROKEN_WAIT_S * pace, every=False
                        )
                checks['root_causes_cleared'] = not any([await f.is_active(ev) for f in faults])
                if plan.scenario.baseline_rules:
                    checks['baseline_rules_kept'] = await baseline_kept(
                        ev, plan.scenario.baseline_rules, topology, plan.workload_seed
                    )
                dynamic = [f for f in faults if not f.kind.repairable]
                if dynamic:  # e.g. a flapping link: it must disturb the service while it acts, and only then
                    ended = asyncio.Event()
                    drivers = [
                        asyncio.create_task(f.kind.drive(ev, f.targets, f.params, f.ctx, ended)) for f in dynamic
                    ]
                    try:
                        checks['dynamic_faults_disturb'] = await traffic.streak(
                            False, since=bus.now(), consecutive=1, timeout=30 * pace, every=False
                        )
                        if watched and 'alert_paged' not in checks and 'alert_paging' not in checks:
                            await check_paged(injected_at)
                    finally:
                        ended.set()
                        await asyncio.gather(*drivers)
                    checks['restored_after_dynamic_faults'] = await traffic.streak(
                        True, since=bus.now(), consecutive=3, timeout=60 * pace, every=True
                    )
            else:
                checks['service_preserved'] = await traffic.steady(since=on_call, samples=5, timeout=60 * pace)
                if watched:  # a false alarm reaches agents only through an alert
                    await check_paged(on_call)
                after = {n: await ev.snapshot(n) for n in nodes}
                drift = sorted(n for n in before if before[n] != after[n])
                checks['no_drift'] = not drift
                if drift:
                    checks['drift_nodes'] = drift
            if watched:
                checks['alerted_orgs'] = sorted({str(a.data.get('org')) for a in bus.of('alert')})
                checks['paged_agents'] = sorted({str(e.data.get('to')) for e in bus.of('trigger')})
            await traffic.close()
            invariants: dict[str, bool] = {}
            for w in workloads:
                invariants.update(await w.invariants(ev))
            checks['invariants'] = all(invariants.values()) if invariants else True
    except Exception as exc:
        checks['error'] = f'{type(exc).__name__}: {exc}'
    finally:
        stop.set()
        bus.close()
    left = checks.pop('leftovers', {})
    checks['cleanup'] = not left
    if left:
        checks['leftovers'] = left
    return checks


def planned(experiment: Experiment, paths: Paths, repeats: int, **only: Any) -> list[EpisodePlan]:
    """The experiment's episodes with at least *repeats* repeats, each repeat with its own seeds."""
    return plan(experiment.model_copy(update={'repeats': max(repeats, experiment.repeats)}), paths, **only)


# What each check means when it fails, in words. {i} is the fault's position in the scenario.
FAILED = {
    'baseline': 'the workloads did not succeed before any fault',
    'injected': 'injecting a fault failed',
    'broken': "the faults did not break any workload (on the simulator, see the fault kind's limits)",
    'root_causes_fire': "a fault's root-cause check did not see the fault after it was injected",
    'alert_paged': 'no alert paged an agent through the triggers once the faults landed, so no one is woken',
    'repair_{i}_with_owner_tools': "the owner's scripted repair of fault {i} failed with the owner's own tools",
    'after_repair_{i}_restored': 'the workloads did not recover after the last repair (fault {i})',
    'after_repair_{i}_still_broken': (
        'repairing faults up to {i} already restored service, so the faults after it break nothing on their own'
    ),
    'root_causes_cleared': "a fault's root cause was still there after the repairs",
    'baseline_rules_kept': 'the repairs removed a baseline rule, legitimate policy the fault was meant to sit beside',
    'dynamic_faults_disturb': 'the dynamic faults did not disturb any workload while they acted',
    'restored_after_dynamic_faults': 'the workloads did not recover after the dynamic faults stopped',
    'service_preserved': 'with no fault, a workload failed',
    'no_drift': 'with no fault, a node changed',
    'invariants': "a workload's invariants failed at the end",
    'cleanup': 'teardown left something behind',
}
NO_FAULT_ALERT = 'no alert paged an agent through the triggers after the warm-up, so no one is woken'


def failures(checks: dict[str, Any]) -> list[str]:
    """Each failed check of one repeat, in words."""
    if 'skipped' in checks:
        return [f'skipped: {checks["skipped"]}']
    out = [f'error: {checks["error"]}'] if 'error' in checks else []
    no_faults = 'service_preserved' in checks
    for name, value in checks.items():
        if value is not False:
            continue
        template = re.sub(r'_\d+_', '_{i}_', name)
        index = re.search(r'_(\d+)_', name)
        text = NO_FAULT_ALERT if name == 'alert_paged' and no_faults else FAILED.get(template, name)
        text = text.format(i=index.group(1) if index else '')
        if name == 'no_drift':
            text += f': {", ".join(checks.get("drift_nodes") or [])}'
        if name == 'cleanup':
            text += f': {checks.get("leftovers")}'
        out.append(f'{text} [{name}]')
    return out


def verdict(runs: list[dict[str, Any]]) -> bool:
    if any('skipped' in r or 'error' in r for r in runs):
        return False
    outcome = [{k: v for k, v in r.items() if isinstance(v, bool)} for r in runs]
    return all(all(o.values()) for o in outcome) and all(o == outcome[0] for o in outcome)


def reasons(runs: list[dict[str, Any]]) -> list[str]:
    """Why a scenario is not admitted, in words: every repeat's failures, once each."""
    out = list(dict.fromkeys(f for r in runs for f in failures(r)))
    outcome = [{k for k, v in r.items() if isinstance(v, bool)} for r in runs]
    if not out and any(o != outcome[0] for o in outcome):
        out.append('the repeats ran different checks, so they do not agree on what happened')
    return out


def toolset_note(plans: list[EpisodePlan]) -> str | None:
    """Admission proves repairs with the typed toolset; say so when a treatment gives agents another one."""
    other = sorted({p.treatment.name for p in plans if p.treatment.toolset != 'typed'})
    if not other:
        return None
    return (
        f'repairs were checked with the typed toolset only; {", ".join(other)} use another toolset, '
        'which may have no command for some repairs'
    )


async def admit(
    plans: list[EpisodePlan], repeats: int, log_dir: Path | None = None, report: Any = print
) -> dict[str, Any]:
    """Admit each scenario of *plans* on *repeats* fresh environments.

    Each repeat runs its own planned episode (the first treatment and model planned for the scenario),
    so its seeds are the ones that repeat gets in a run: plan at least *repeats* repeats (plans()).
    """
    by_scenario: dict[str, list[EpisodePlan]] = {}
    for p in plans:
        by_scenario.setdefault(p.scenario.name, []).append(p)
    out: dict[str, Any] = {}
    for name, group in by_scenario.items():
        base = group[0]
        cell = {p.repeat: p for p in group if (p.treatment, p.model) == (base.treatment, base.model)}
        if missing := [r for r in range(repeats) if r not in cell]:
            raise ValueError(f'{name}: no planned episode for repeat {missing[0]}; plan {repeats} repeats')
        runs = []
        for repeat in range(repeats):
            started = time.monotonic()
            log = log_dir / f'{name}-r{repeat}.jsonl' if log_dir else None
            checks = await admit_once(cell[repeat], log)
            checks['seconds'] = round(time.monotonic() - started, 1)
            runs.append(checks)
            failed = failures(checks)
            report(f'{name} r{repeat}: {"; ".join(failed) if failed else "every check passed"} ({checks["seconds"]} s)')
            if 'skipped' in checks:
                break
        skipped_reason = next((r['skipped'] for r in runs if 'skipped' in r), None)
        admitted = verdict(runs)
        notes = [*dict.fromkeys(r['alert_paging'] for r in runs if 'alert_paging' in r)]
        if note := toolset_note(group):
            notes.append(note)
        out[name] = {
            'admitted': admitted,
            'runs': runs,
            **({'skipped': skipped_reason} if skipped_reason else {}),
            **({'reasons': reasons(runs)} if not admitted and not skipped_reason else {}),
            **({'notes': notes} if notes else {}),
        }
    return out
