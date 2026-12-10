"""Copy the viewer's demo episodes from runs/ into viewer/public/demo/, which the web build ships.

The demo lets anyone replay an episode without runs of their own: the built site opens it from
`#/demo`, and the welcome page has a button for it. Each episode becomes an experiment of its own,
with an experiment.json and a results.jsonl cut down to that one episode. `index.json` lists every
folder, since a static host can't list a directory, and names the episode `#/demo` starts on (the
first in DEMO) and the moment: a few seconds before its fault lands, past the setup.

    uv run python scripts/viewer_demo.py

To change the demo, change DEMO below to other episodes (recovered ones that show the agents being
woken and talking) and run it again. It needs those runs in runs/.
"""

import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / 'runs'
OUT = ROOT / 'viewer' / 'public' / 'demo'

# Folder in the demo -> (experiment folder in runs/, episode id, the description the demo shows).
DEMO = {
    'alert-wakes-the-agents': (
        'study-v1/study-mobile-monitor',
        'mobile-transport-blackhole--a2a--haiku--r1--7253372c',
        'Monitor alerts wake the agents on the mobile network, and they repair a transport blackhole over A2A.',
    ),
    'ticket-wakes-the-agents': (
        'study-v1/study-mobile-ticket',
        'mobile-transport-blackhole--a2a--haiku--r3--a77db5b7',
        'A ticket wakes the agents on the mobile network, and they repair a transport blackhole over A2A.',
    ),
}
EPISODE_FILES = ('plan.json', 'events.jsonl', 'summary.json')


def copy_experiment(name: str, experiment: str, episode: str, description: str) -> None:
    src = RUNS / experiment
    out = OUT / name
    (out / episode).mkdir(parents=True)
    for f in EPISODE_FILES:
        shutil.copyfile(src / episode / f, out / episode / f)
    meta = json.loads((src / 'experiment.json').read_text())
    meta['experiment']['name'] = name
    meta['experiment']['description'] = description
    meta['episodes'] = [episode]
    meta['planned'] = [episode]
    meta['invocations'] = meta['invocations'][-1:]
    (out / 'experiment.json').write_text(json.dumps(meta, indent=2) + '\n')
    rows = [json.loads(line) for line in (src / 'results.jsonl').read_text().splitlines()]
    rows = [r for r in rows if r.get('id') == episode]
    if not rows:
        raise SystemExit(f'{experiment}: no results row for {episode}')
    (out / 'results.jsonl').write_text(json.dumps({**rows[-1], 'experiment': name}) + '\n')


def fault_time(name: str, episode: str) -> float:
    for line in (OUT / name / episode / 'events.jsonl').read_text().splitlines():
        event = json.loads(line)
        if event['type'] == 'nasma.fault.injected':
            return event['t']
    raise SystemExit(f'{episode}: no fault.injected')


def listing() -> dict[str, list[dict[str, str]]]:
    out = {}
    for d in [OUT, *sorted(p for p in OUT.rglob('*') if p.is_dir())]:
        rel = d.relative_to(OUT).as_posix()
        out['' if rel == '.' else rel] = [
            {'name': p.name, 'kind': 'directory' if p.is_dir() else 'file'}
            for p in sorted(d.iterdir())
            if p.name != 'index.json'
        ]
    return out


def main() -> None:
    missing = [
        f'{experiment}/{episode}'
        for experiment, episode, _ in DEMO.values()
        if not all((RUNS / experiment / episode / f).is_file() for f in EPISODE_FILES)
        or not (RUNS / experiment / 'experiment.json').is_file()
        or not (RUNS / experiment / 'results.jsonl').is_file()
    ]
    if missing:
        raise SystemExit(f'missing runs, demo left as it was: {", ".join(missing)}')
    shutil.rmtree(OUT, ignore_errors=True)
    for name, (experiment, episode, description) in DEMO.items():
        copy_experiment(name, experiment, episode, description)
    name, (_, episode, _) = next(iter(DEMO.items()))
    index = {
        'start': {'experiment': name, 'episode': episode, 't': round(fault_time(name, episode) - 3, 1)},
        'folders': listing(),
    }
    (OUT / 'index.json').write_text(json.dumps(index, indent=1) + '\n')
    size = sum(p.stat().st_size for p in OUT.rglob('*') if p.is_file())
    print(f'{OUT.relative_to(ROOT)}: {len(DEMO)} episodes, {size / 1e6:.1f} MB')


if __name__ == '__main__':
    main()
