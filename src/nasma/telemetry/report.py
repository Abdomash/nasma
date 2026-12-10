"""Tables over episode summaries: recovery and cost by experiment, scenario, treatment and model.

The table counts what a results section quotes and nothing more. Intervals, paired
comparisons and machine-readable output are in ``scripts/analyze.py``.
"""

import functools
import json
import math
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from statistics import median
from typing import Any

GROUP_KEYS = (
    'experiment',
    'scenario',
    'treatment',
    'model',
    'repeat',
    'topology',
    'backend',
    'control',
    'budget_mode',
    'worker',
    'commit',
    'stop_reason',
)
DEFAULT_BY = ('experiment', 'scenario', 'treatment', 'model')
NOT_BY_DEADLINE = '>deadline'  # a Kaplan-Meier median the curve never reaches: half did not recover in time
UNKNOWN = '?'  # a count over summaries from before its field: rescore them to fill it in
TOLERANCE = 1e-9


def load(directory: Path) -> list[dict[str, Any]]:
    """Every episode summary under *directory*, once per experiment and episode id.

    Copies of one experiment's episode (an archived run beside the live one) count once:
    the copy whose path sorts last.
    """
    return list(_load(directory).values())


def load_planned(directory: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The summaries under *directory*, split into those in their experiment's plan and the others.

    An experiment's plan is the ``planned`` list in the ``experiment.json`` nearest above its
    episode folder. An episode with no such list (a run from before it was recorded) counts as
    planned. Episodes outside the plan are typically left from an older version of the config.
    """
    plans = functools.cache(_plan)  # read each experiment.json once per call
    inside, outside = [], []
    for path, s in _load(directory).items():
        record = next(filter(None, map(plans, Path(path).parents)), None)  # the nearest experiment.json above
        name, planned = record or (None, None)
        stale = planned is not None and name == s.get('experiment') and s.get('id') not in planned
        (outside if stale else inside).append(s)
    return inside, outside


def _plan(folder: Path) -> tuple[str | None, frozenset[str] | None] | None:
    """The experiment name and planned episode ids an ``experiment.json`` in *folder* records, if there is one."""
    path = folder / 'experiment.json'
    if not path.is_file():
        return None
    record = json.loads(path.read_text())
    planned = record.get('planned')
    return (record.get('experiment') or {}).get('name'), frozenset(planned) if planned is not None else None


def _load(directory: Path) -> dict[str, dict[str, Any]]:
    """Summaries by the path of the copy kept."""
    out: dict[Any, tuple[str, dict[str, Any]]] = {}
    for path in sorted(directory.rglob('summary.json')):
        summary = json.loads(path.read_text())
        key = (summary.get('experiment'), summary.get('id')) if summary.get('id') else str(path.parent)
        out[key] = (str(path), summary)
    return dict(out.values())


def stale_note(summaries: list[dict[str, Any]]) -> str | None:
    """A line asking for a rescore when summaries come from before today's scoring rules."""
    stale = sum(1 for s in summaries if 'no_fault_control' not in s or 'prevented' not in s)
    if not stale:
        return None
    what = 'controls, relapses, side effects, prevented episodes'
    return f'{stale} summaries predate the current scoring ({what}): rescore them with nasma report --rescore'


def check_keys(by: tuple[str, ...]) -> None:
    unknown = [k for k in by if k not in GROUP_KEYS]
    if unknown:
        raise ValueError(f'unknown grouping key {", ".join(unknown)}; valid keys: {", ".join(GROUP_KEYS)}')


def is_control(s: dict[str, Any]) -> bool:
    """A no-fault control: scored on whether the agents left the network alone, not on recovery."""
    return bool(s['no_fault_control']) if 'no_fault_control' in s else s.get('faults') == []


def known_count(items: list[dict[str, Any]], field: str, test: Callable[[Any], bool] = bool) -> int | None:
    """How many of *items* pass *test* on *field*; None when one lacks it (a summary from before the field)."""
    if any(field not in s for s in items):
        return None
    return sum(1 for s in items if test(s[field]))


# Where summaries from before the episode-level times kept them: per workload, the slowest one counting.
_PER_WORKLOAD = {
    'time_from_fault_to_verified': 'injection_to_recovery_seconds',
    'time_to_verified': 'agent_start_to_recovery_seconds',
}


def verified_time(s: dict[str, Any], field: str = 'time_from_fault_to_verified') -> float | None:
    """A recovered episode's time to verified recovery on *field*'s clock, as the viewer reads it."""
    if not s.get('recovered'):
        return None
    t = (s.get('timing') or {}).get(field)
    if t is not None:
        return t
    legacy = [r.get(_PER_WORKLOAD[field]) for r in (s.get('recovery') or {}).values()]
    legacy = [x for x in legacy if isinstance(x, int | float)]
    return max(legacy) if legacy else None


def km_inputs(scored: list[dict[str, Any]]) -> tuple[list[float], list[float]] | None:
    """Recovery times from the first fault, and where each unrecovered episode is censored (its deadline).

    None when an episode's time is unknown (a summary from before ``time_from_fault_to_deadline``):
    leaving it out would bias the median, so the median is unknown until a rescore.
    """
    times = [verified_time(s) for s in scored if s.get('recovered')]
    censored = [(s.get('timing') or {}).get('time_from_fault_to_deadline') for s in scored if not s.get('recovered')]
    if None in times or None in censored:
        return None
    return [t for t in times if t is not None], [c for c in censored if c is not None]


def km_median(times: list[float], censored: list[float]) -> float | None:
    """The Kaplan-Meier median time to recovery, by the midpoint rule.

    The smallest time where the share not yet recovered, S(t), falls below one half. Where S
    sits at exactly one half from a recovery until the next, the midpoint of the two; with no
    next recovery (the rest censored), and when S never falls below one half, None. At a tie,
    recoveries come before censorings, and times within a tolerance are one time.
    """
    points = sorted([(t, False) for t in times] + [(c, True) for c in censored])
    steps: list[tuple[float, float]] = []  # (time of a recovery, S just after it)
    at_risk, survival, i = len(points), 1.0, 0
    while i < len(points):
        t, j = points[i][0], i
        while j < len(points) and math.isclose(points[j][0], t, rel_tol=TOLERANCE, abs_tol=TOLERANCE):
            j += 1
        recoveries = sum(1 for _, censor in points[i:j] if not censor)
        if recoveries:
            survival *= 1 - recoveries / at_risk
            steps.append((t, survival))
        at_risk, i = at_risk - (j - i), j
    for k, (t, survival) in enumerate(steps):
        if survival < 0.5 - TOLERANCE:
            return t
        if survival <= 0.5 + TOLERANCE:  # exactly one half until the next recovery
            return (t + steps[k + 1][0]) / 2 if k + 1 < len(steps) else None
    return None


def table(summaries: list[dict[str, Any]], by: tuple[str, ...] = DEFAULT_BY) -> list[dict]:
    check_keys(by)
    groups: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for s in summaries:
        groups[tuple(s.get(k) for k in by)].append(s)
    rows = []
    for key, items in sorted(groups.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
        valid = [s for s in items if s.get('valid')]
        faulted = [s for s in valid if not is_control(s)]
        # prevented: the agents cleared the faults before any customer saw a failure, so nothing to recover from
        scored = [s for s in faulted if not s.get('prevented')]  # had a failure to recover from
        controls = [s for s in valid if is_control(s)]
        recovered = [s for s in scored if s.get('recovered')]
        passed = known_count(controls, 'control_passed')
        costs = [s['cost_usd'] for s in valid if s.get('cost_usd') is not None]
        providers = {p for s in valid for p in s.get('providers') or {}}
        stops = [s.get('stop_reason') for s in valid]
        rows.append(
            {
                **dict(zip(by, key, strict=True)),
                'episodes': len(items),
                'valid': len(valid),
                'recovered': len(recovered),
                'recovery_rate': round(len(recovered) / len(scored), 3) if scored else None,
                'prevented': _or_unknown(known_count(faulted, 'prevented')),
                'relapsed': _or_unknown(known_count(scored, 'relapsed')),
                'not_paged': _or_unknown(known_count(valid, 'paged', lambda paged: paged is False)),
                # the time to compare treatments by: Kaplan-Meier, unrecovered episodes censored at their deadline
                'median_ttr_s': _km(scored),
                # medians over recovered episodes only: read them next to recovery_rate
                'median_verified_from_fault_s': _median(recovered, 'time_from_fault_to_verified'),
                'median_verified_from_agent_start_s': _median(recovered, 'time_to_verified'),
                'controls_passed': f'{_or_unknown(passed)}/{len(controls)}' if controls else None,
                'wrote_outside_faults': _or_unknown(known_count(valid, 'nodes_written_outside_faults')),
                'call_budget_stops': stops.count('call_budget_exhausted'),
                'token_budget_stops': stops.count('token_budget_exhausted'),
                'providers': len(providers) if providers else None,
                'cost_usd': round(sum(costs), 4) if costs and len(costs) == len(valid) else None,  # never a partial sum
            }
        )
    return rows


def _or_unknown(n: int | None) -> int | str:
    return UNKNOWN if n is None else n


def _median(summaries: list[dict[str, Any]], field: str) -> float | None:
    times = [t for s in summaries if (t := verified_time(s, field)) is not None]
    return round(median(times), 1) if times else None


def _km(scored: list[dict[str, Any]]) -> float | str | None:
    if not scored:
        return None
    inputs = km_inputs(scored)
    if inputs is None:
        return UNKNOWN
    times, censored = inputs
    m = km_median(times, censored)
    return NOT_BY_DEADLINE if m is None else round(m, 1)


def render(rows: list[dict[str, Any]]) -> str:
    """A text table; a column empty in every row (no controls, no provider recorded) is left out."""
    if not rows:
        return 'no episodes'
    columns = [c for c in rows[0] if any(r[c] is not None for r in rows)]
    widths = {c: max(len(c), *(len(str(r[c])) for r in rows)) for c in columns}
    lines = ['  '.join(c.ljust(widths[c]) for c in columns), '  '.join('-' * widths[c] for c in columns)]
    lines += ['  '.join(str(r[c]).ljust(widths[c]) for c in columns) for r in rows]
    return '\n'.join(lines)
