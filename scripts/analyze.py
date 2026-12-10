"""The numbers a results section needs, from the summary.json files under a run directory.

uv run python scripts/analyze.py runs/<experiment>                       # text tables
uv run python scripts/analyze.py runs/<experiment> --format json > a.json  # per group, and the paired tests
uv run python scripts/analyze.py runs/<experiment> --format csv > a.csv    # per group only
uv run python scripts/analyze.py runs/<experiment> --compare native a2a    # one pair of treatments

Per group (by default experiment, scenario, treatment and model, as `nasma report`):

- the recovery rate over valid episodes with a fault, prevented ones apart, with a 95% Wilson interval;
- the median time from the first fault to verified recovery, with a 95% interval, from a
  Kaplan-Meier estimate in which an unrecovered episode is censored at its deadline (it was
  not recovered by then). The median is the smallest time where fewer than half have not yet
  recovered (by the midpoint rule where the curve sits at exactly one half), the same as
  `nasma report`'s `median_ttr_s`, and null when it is undefined. The interval comes from order
  statistics and is null below 6 episodes (see `time_to_recovery`).
  With a summary from before `timing.time_from_fault_to_deadline` in the group, all are null;
- invalid episodes and why, how every episode stopped, retried episodes, model calls, tokens,
  and episodes whose cost is unknown.

A count over summaries from before its field (`relapsed`, `paged`, `attempt`, `control_passed`, `prevented`)
is null, not 0: rescore with `nasma report --rescore` to fill it in.

Paired: for two treatments, the valid fault episodes matched on experiment, scenario, model and
repeat (which share their workload seed), and an exact McNemar test on whether each recovered.
Two episodes with one match key (say, from two versions of a config) are an error that names
them, and so is a treatment no episode has. `unmatched_a` and `unmatched_b` count the episodes
left without a partner. With no matched pair, `mcnemar_p` is null.

No-fault controls are counted apart (`controls`, `controls_passed`). Episodes outside their
experiment's current plan are left out, as `nasma report` leaves them out.
"""

import argparse
import csv
import io
import itertools
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from scipy import stats

from nasma.telemetry import report

CONFIDENCE = 0.95


def groups(summaries: list[dict[str, Any]], by: tuple[str, ...] = report.DEFAULT_BY) -> list[dict[str, Any]]:
    report.check_keys(by)
    cells: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for s in summaries:
        cells[tuple(s.get(k) for k in by)].append(s)
    rows = []
    for key, items in sorted(cells.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
        valid = [s for s in items if s.get('valid')]
        faulted = [s for s in valid if not report.is_control(s)]
        scored = [s for s in faulted if not s.get('prevented')]  # as nasma report
        controls = [s for s in valid if report.is_control(s)]
        recovered = sum(1 for s in scored if s.get('recovered'))
        low, high = rate_interval(recovered, len(scored))
        ttr = time_to_recovery(scored)
        rows.append(
            {
                **dict(zip(by, key, strict=True)),
                'episodes': len(items),
                'valid': len(valid),
                'invalid': len(items) - len(valid),
                'invalid_reasons': dict(
                    Counter(r for s in items if not s.get('valid') for r in s.get('validity') or [])
                ),
                'stop_reasons': dict(Counter(str(s.get('stop_reason')) for s in items)),
                'retried': report.known_count(items, 'attempt', lambda attempt: attempt > 1),
                'scored': len(scored),
                'recovered': recovered,
                'prevented': report.known_count(faulted, 'prevented'),
                'recovery_rate': round(recovered / len(scored), 3) if scored else None,
                'recovery_rate_low': low,
                'recovery_rate_high': high,
                'relapsed': report.known_count(scored, 'relapsed'),
                'not_paged': report.known_count(valid, 'paged', lambda paged: paged is False),  # as nasma report
                **ttr,
                'controls': len(controls),
                'controls_passed': report.known_count(controls, 'control_passed'),
                'model_calls': sum(s.get('model_calls') or 0 for s in valid),
                'tokens': sum((s.get('prompt_tokens') or 0) + (s.get('completion_tokens') or 0) for s in valid),
                # as nasma report: never a partial sum (cost_unknown says how many are missing)
                'cost_usd': round(sum(s['cost_usd'] for s in valid), 6)
                if valid and all(s.get('cost_usd') is not None for s in valid)
                else None,
                'cost_unknown': sum(1 for s in valid if s.get('cost_usd') is None),
            }
        )
    return rows


def rate_interval(k: int, n: int) -> tuple[float | None, float | None]:
    """A Wilson score interval for k successes out of n."""
    if not n:
        return None, None
    ci = stats.binomtest(k, n).proportion_ci(CONFIDENCE, method='wilson')
    return round(float(ci.low), 3), round(float(ci.high), 3)


def time_to_recovery(scored: list[dict[str, Any]]) -> dict[str, float | None]:
    """The Kaplan-Meier median time from the first fault to verified recovery, and its 95% interval.

    The interval is distribution-free, from order statistics: [x(r), x(n-r+1)], with r the largest
    rank for which P(Binomial(n, 1/2) < r) is at most 2.5%. An unrecovered episode ranks after
    every recovery, which holds when each was censored after the group's last recovery (a shared
    deadline); when one was censored earlier, the interval is null. Below 6 episodes no interval
    reaches 95%, so it is null; a bound past every recovery (the deadline) is null too.
    """
    out: dict[str, float | None] = {'ttr_median_s': None, 'ttr_low_s': None, 'ttr_high_s': None}
    inputs = report.km_inputs(scored)
    if inputs is None:  # a summary from before time_from_fault_to_deadline: unknown until a rescore
        return out
    times, censored = inputs
    median = report.km_median(times, censored)
    out['ttr_median_s'] = None if median is None else round(median, 1)
    n = len(times) + len(censored)
    if not n or (times and censored and min(censored) < max(times) - report.TOLERANCE):
        return out
    alpha = (1 - CONFIDENCE) / 2
    if stats.binom.cdf(0, n, 0.5) > alpha:
        return out
    r = max(k for k in range(1, n + 1) if stats.binom.cdf(k - 1, n, 0.5) <= alpha)
    ordered = sorted(times) + [math.inf] * len(censored)
    low, high = ordered[r - 1], ordered[n - r]
    out['ttr_low_s'] = None if math.isinf(low) else round(low, 1)
    out['ttr_high_s'] = None if math.isinf(high) else round(high, 1)
    return out


def paired(summaries: list[dict[str, Any]], a: str, b: str) -> dict[str, Any]:
    """Treatments *a* and *b* on matched episodes: how often each recovered where the other did not."""

    def by_match(treatment: str) -> dict[tuple, dict[str, Any]]:
        out: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
        for s in summaries:
            if (
                s.get('treatment') == treatment
                and s.get('valid')
                and not report.is_control(s)
                and not s.get('prevented')
            ):
                out[(s.get('experiment'), s.get('scenario'), s.get('model'), s.get('repeat'))].append(s)
        duplicates = {k: sorted(str(s.get('id')) for s in v) for k, v in out.items() if len(v) > 1}
        if duplicates:
            listed = '; '.join(
                f'{"/".join(map(str, k))}: {", ".join(ids)}' for k, ids in sorted(duplicates.items(), key=str)
            )
            raise ValueError(
                f'{treatment}: several episodes for one match (experiment/scenario/model/repeat): {listed}'
            )
        return {k: v[0] for k, v in out.items()}

    present = sorted({str(s.get('treatment')) for s in summaries})
    unknown = [t for t in (a, b) if t not in present]
    if unknown:
        raise ValueError(f'no episodes of treatment {", ".join(unknown)}; treatments: {", ".join(present)}')
    left, right = by_match(a), by_match(b)
    matched = sorted(set(left) & set(right), key=str)
    outcomes = Counter((bool(left[k].get('recovered')), bool(right[k].get('recovered'))) for k in matched)
    only_a, only_b = outcomes[True, False], outcomes[False, True]
    return {
        'a': a,
        'b': b,
        'pairs': len(matched),
        'both_recovered': outcomes[True, True],
        'only_a_recovered': only_a,
        'only_b_recovered': only_b,
        'neither_recovered': outcomes[False, False],
        'unmatched_a': len(left) - len(matched),
        'unmatched_b': len(right) - len(matched),
        # exact McNemar: of the pairs that disagree, is either side more likely to be the one that recovered?
        # with no matched pair there is nothing to test: null
        'mcnemar_p': round(float(stats.binomtest(only_a, only_a + only_b).pvalue), 4)
        if only_a + only_b
        else (1.0 if matched else None),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('directory', type=Path)
    parser.add_argument('--by', default=','.join(report.DEFAULT_BY), help=f'from: {", ".join(report.GROUP_KEYS)}')
    parser.add_argument('--format', choices=('text', 'json', 'csv'), default='text')
    parser.add_argument('--compare', nargs=2, metavar=('A', 'B'), help='two treatments (default: every pair)')
    args = parser.parse_args(argv)
    by = tuple(args.by.split(','))
    try:
        report.check_keys(by)
    except ValueError as e:
        parser.error(str(e))
    summaries, outside = report.load_planned(args.directory)
    rows = groups(summaries, by)
    treatments = sorted({str(s.get('treatment')) for s in summaries})
    try:
        pairs = [
            paired(summaries, *pair)
            for pair in ([args.compare] if args.compare else itertools.combinations(treatments, 2))
        ]
    except ValueError as e:
        parser.exit(1, f'error: {e}\n')
    if args.format == 'json':
        print(json.dumps({'groups': rows, 'paired': pairs, 'outside_plan': len(outside)}, indent=2))
    elif args.format == 'csv':
        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=list(rows[0]) if rows else [])
        writer.writeheader()
        writer.writerows({k: json.dumps(v) if isinstance(v, dict) else v for k, v in r.items()} for r in rows)
        print(out.getvalue(), end='')
    else:
        print(report.render(rows))
        if pairs:
            print('\n' + report.render(pairs))
        if outside:
            print(f"\nleft out {len(outside)} episodes not in their experiment's current plan")
        if note := report.stale_note(summaries):
            print('\n' + note)
    return 0


if __name__ == '__main__':
    sys.exit(main())
