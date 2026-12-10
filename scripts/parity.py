"""Whether two runs of the same experiments agree, episode by episode (say, 1 worker against 8).

uv run python scripts/parity.py runs/pilot/parity-w1 runs/pilot/parity-w8

Episodes pair by experiment and episode id, which do not depend on --output or the worker. Over the
pairs, it passes when:

- valid is the same in every pair, and, where both are valid, so are recovered, control_passed,
  detection.alerted_owner, detection.alerted_orgs and whether service was restored at all;
- the alert counts differ by at most 1;
- |delta timing.time_to_restore| has a median of at most 3 s and a maximum of at most 10 s, over
  the pairs where both restored.

It prints each check, the episodes that broke it, the episodes without a partner and the median
load_end on each side, and exits 1 when a check fails or nothing pairs.
"""

import argparse
import statistics
import sys
from pathlib import Path
from typing import Any

from nasma.telemetry import report

SAME = {
    'recovered': lambda s: s.get('recovered'),
    'control_passed': lambda s: s.get('control_passed'),
    'alerted_owner': lambda s: (s.get('detection') or {}).get('alerted_owner', False),
    'alerted_orgs': lambda s: (s.get('detection') or {}).get('alerted_orgs', []),
    'restored': lambda s: ttr(s) is not None,
}


def ttr(s: dict[str, Any]) -> float | None:
    return (s.get('timing') or {}).get('time_to_restore')


def alerts(s: dict[str, Any]) -> int:
    return (s.get('detection') or {}).get('alerts', 0)


def compare(
    a: list[dict[str, Any]],
    b: list[dict[str, Any]],
    alert_delta: int = 1,
    ttr_median: float = 3.0,
    ttr_max: float = 10.0,
) -> dict[str, Any]:
    """Each check's pass, the ids that broke it, and the deltas."""
    left = {(s.get('experiment'), s.get('id')): s for s in a}
    right = {(s.get('experiment'), s.get('id')): s for s in b}
    keys = sorted(set(left) & set(right), key=str)
    pairs = [(left[k], right[k]) for k in keys]
    both_valid = [(x, y) for x, y in pairs if x.get('valid') and y.get('valid')]
    checks: dict[str, list[str]] = {
        'valid': [str(x.get('id')) for x, y in pairs if bool(x.get('valid')) != bool(y.get('valid'))]
    }
    for name, get in SAME.items():
        checks[name] = [str(x.get('id')) for x, y in both_valid if get(x) != get(y)]
    checks['alerts'] = [str(x.get('id')) for x, y in both_valid if abs(alerts(x) - alerts(y)) > alert_delta]
    deltas = [abs(tx - ty) for x, y in both_valid if (tx := ttr(x)) is not None and (ty := ttr(y)) is not None]
    median = statistics.median(deltas) if deltas else None
    largest = max(deltas) if deltas else None
    ttr_ok = median is None or (median <= ttr_median and largest is not None and largest <= ttr_max)

    def load(side: list[dict[str, Any]]) -> float | None:
        loads = [s['load_end'] for s in side if isinstance(s.get('load_end'), int | float)]
        return statistics.median(loads) if loads else None

    return {
        'pairs': len(pairs),
        'both_valid': len(both_valid),
        'only_a': len(left) - len(keys),
        'only_b': len(right) - len(keys),
        'checks': checks,
        'ttr_pairs': len(deltas),
        'ttr_delta_median_s': median,
        'ttr_delta_max_s': largest,
        'ttr_ok': ttr_ok,
        'load_end_median': (load(a), load(b)),
        'passed': bool(pairs) and ttr_ok and not any(checks.values()),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('a', type=Path)
    parser.add_argument('b', type=Path)
    parser.add_argument('--alert-delta', type=int, default=1, help='largest alert count difference (default 1)')
    parser.add_argument('--ttr-median', type=float, default=3.0, help='seconds (default 3)')
    parser.add_argument('--ttr-max', type=float, default=10.0, help='seconds (default 10)')
    args = parser.parse_args(argv)
    a, _ = report.load_planned(args.a)
    b, _ = report.load_planned(args.b)
    r = compare(a, b, args.alert_delta, args.ttr_median, args.ttr_max)
    print(f'{r["pairs"]} pairs, {r["both_valid"]} valid on both sides')
    print(f'unpaired: {r["only_a"]} only in {args.a}, {r["only_b"]} only in {args.b}')
    for name, ids in r['checks'].items():
        listed = f': {", ".join(ids[:5])}{" ..." if len(ids) > 5 else ""}' if ids else ''
        print(f'{"ok  " if not ids else "FAIL"} {name}: {len(ids)} differ{listed}')

    def secs(x: float | None) -> str:
        return '-' if x is None else f'{x:.1f} s'

    print(
        f'{"ok  " if r["ttr_ok"] else "FAIL"} time_to_restore over {r["ttr_pairs"]} pairs: '
        f'median |delta| {secs(r["ttr_delta_median_s"])} (max {args.ttr_median:g} s), '
        f'max |delta| {secs(r["ttr_delta_max_s"])} (max {args.ttr_max:g} s)'
    )
    la, lb = r['load_end_median']
    print(f'median load_end: {la if la is not None else "-"} in a, {lb if lb is not None else "-"} in b')
    print('parity: pass' if r['passed'] else 'parity: FAIL')
    return 0 if r['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
