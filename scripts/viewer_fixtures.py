"""Record the episodes the viewer's tests parse, fresh from the simulator, so its event format cannot drift.

uv run python scripts/viewer_fixtures.py          # rerun the episodes and rewrite the fixtures
uv run python scripts/viewer_fixtures.py --check  # fail if the runner's events lost a field they hold

`viewer/src/data/fresh.test.ts` fails when `parse.ts` reads a field these events do not have, and
`--check` (run by tests/unit/test_viewer_fixtures.py) fails when a fresh run lacks a field or an event
kind the recorded ones have. A field renamed in the runner therefore fails one of the two: `--check`
until the fixtures are rewritten, then the viewer's test until `parse.ts` reads the new name. Adding
a field fails neither. Each episode runs on the simulator with the oracle in a few seconds.
"""

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from nasma.runner import experiment
from nasma.runner.config import load_experiment

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'viewer' / 'src' / 'data' / '__fixtures__' / 'fresh'
# (experiment, scenario, treatment): between them, every event kind parse.ts reads except
# `fault.cleared`, which only a timed fault writes. A ticket, A2A messages and a repair in one; a
# monitor's alerts, sensor metrics, a team and its messages in the other.
EPISODES = [
    ('oracle-sim', 'client-prefix-acl', 'a2a'),
    ('oracle-sim-teams', 'fabric-blackhole-alert', 'a2a-teams'),
]


def run(out: Path) -> dict[str, tuple[str, str]]:
    """Each episode's events.jsonl and summary.json, by its fixture name."""
    recorded = {}
    for name, scenario, treatment in EPISODES:
        exp, paths = load_experiment(ROOT / 'configs' / 'experiments' / f'{name}.yaml')
        exp = exp.model_copy(update={'output': str(out)})
        experiment.run(exp, paths, only_scenarios=[scenario], only_treatments=[treatment], report=lambda _: None)
        (episode,) = (out / name).glob(f'{scenario}--{treatment}--*')
        recorded[f'{scenario}-{treatment}'] = (
            (episode / 'events.jsonl').read_text(),
            (episode / 'summary.json').read_text(),
        )
    return recorded


def paths_of(value: Any, at: str = '') -> set[str]:
    """Every key path in a JSON value: `a.b` for objects, `a[]` for each element of a list."""
    if isinstance(value, dict):
        return {p for k, v in value.items() for p in {f'{at}.{k}', *paths_of(v, f'{at}.{k}')}}
    if isinstance(value, list):
        return {p for v in value for p in paths_of(v, f'{at}[]')}
    return set()


def shape(events: str, summary: str) -> set[str]:
    """What the viewer could read: each event kind with its key paths (`subject`, `data.fault`), and the summary's."""
    out = {'summary' + p for p in paths_of(json.loads(summary))}
    for line in events.splitlines():
        e = json.loads(line)
        out.add(e['type'])
        out |= {e['type'] + p for p in paths_of(e)}
    return out


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        fresh = run(Path(tmp))
    if '--check' not in sys.argv:
        FIXTURES.mkdir(parents=True, exist_ok=True)
        for name, (events, summary) in fresh.items():
            (FIXTURES / f'{name}.events.jsonl').write_text(events)
            (FIXTURES / f'{name}.summary.json').write_text(summary)
        return 0
    lost = []
    for name, (events, summary) in fresh.items():
        old_events, old_summary = ((FIXTURES / f'{name}.{x}').read_text() for x in ('events.jsonl', 'summary.json'))
        lost += [f'{name}: {p}' for p in sorted(shape(old_events, old_summary) - shape(events, summary))]
    if lost:
        print(
            'The runner no longer writes what the viewer fixtures hold:\n  '
            + '\n  '.join(lost)
            + '\nRun uv run python scripts/viewer_fixtures.py, then make viewer/src/data/fresh.test.ts pass.',
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
