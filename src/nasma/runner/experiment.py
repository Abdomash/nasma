"""Running an experiment: every planned episode, one at a time, resumably.

Each episode writes ``<output>/<experiment>/<episode id>/events.jsonl`` and its
``summary.json``; the experiment directory also gets the fully resolved
``experiment.json`` and one ``results.jsonl`` line per finished episode. An
episode whose summary says it completed is skipped on the next run, so a run
that dies part-way resumes where it stopped. To run an episode again, delete its
directory (or write the run elsewhere with another output).

Several runs can share one experiment directory (parallel workers, each in its
own container): a run locks an episode's directory while it runs it, and skips
episodes another run holds. The lock is the kernel's (``flock``), released when
the process ends however it ends, so there is nothing to time out or clean up.
A run that has gone through every episode then waits for each one held
elsewhere, and runs it if it is still not done: so it finishes the episodes of a
worker that died, and a study finishes as long as one worker is left.

An invalid episode runs again, up to the experiment's ``max_attempts``; each
attempt before the last keeps its events and summary as ``events.attempt-<n>.jsonl``
and ``summary.attempt-<n>.json``.
"""

import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..environment import backends
from ..telemetry.metrics import summarize
from ..telemetry.sinks import read_events
from . import prices
from .config import EpisodePlan, Experiment, Paths, plan, skipped
from .episode import run_episode, unmet

try:
    import fcntl
except ImportError:  # Windows: the locks that let runs share a directory are POSIX ones
    sys.exit('nasma runs on Linux or macOS. On Windows, run it inside WSL2 (see docs/guides/local-setup.md).')

CHECKOUT = Path(__file__).resolve().parents[3]  # the checkout this code runs from, when it runs from one
CODE = ('src', 'pyproject.toml', 'uv.lock')  # what an uncommitted change to marks the commit -dirty


def commit() -> str | None:
    """The commit of the NASMA code that is running, ``-dirty`` if its code differs from it; None if unknown.

    Git runs in this code's own checkout, whatever the current directory. ``NASMA_COMMIT`` wins: in the
    dev container a worktree's git directory is not mounted, so ``scripts/dev`` resolves it on the host.
    """
    if os.environ.get('NASMA_COMMIT'):
        return os.environ['NASMA_COMMIT']
    # The dev container runs as root on a checkout another user owns, which git refuses without this.
    git = ['git', '-C', str(CHECKOUT), '-c', f'safe.directory={CHECKOUT}']
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}  # a hook's GIT_DIR would win

    def out(*args: str) -> str | None:
        try:
            result = subprocess.run([*git, *args], capture_output=True, text=True, timeout=5, env=env)
        except (OSError, subprocess.SubprocessError):  # no git, or it timed out
            return None
        return result.stdout.strip() if result.returncode == 0 else None

    if out('rev-parse', '--show-toplevel') != str(CHECKOUT) or not (head := out('rev-parse', '--short=12', 'HEAD')):
        return None  # an installed copy, a directory inside some other repository, or git failed
    dirty = out('--no-optional-locks', 'status', '--porcelain', '--', *CODE)  # new files count
    return head + ('-dirty' if dirty or dirty is None else '')  # a status that failed may hide changes


def _valid(summary: dict[str, Any]) -> bool:
    return bool(summary.get('completed')) and summary.get('valid', True) is not False


def failures(directory: Path) -> int:
    """Attempts at the episode that ended invalid (one interrupted before it was scored does not count)."""
    paths = [directory / 'summary.json', *directory.glob('summary.attempt-*.json')]
    return sum(1 for p in paths if p.exists() and not _valid(_read_json(p)))


def done(directory: Path, max_attempts: int | None = None) -> bool:
    """Done once it completed validly, or once it failed *max_attempts* times; other invalid ones run again."""
    if _valid(_read_json(directory / 'summary.json')):
        return True
    return max_attempts is not None and failures(directory) >= max_attempts


def next_attempt(directory: Path) -> int:
    """Set the last attempt's files aside, and return the number of the attempt to come."""
    earlier = len(list(directory.glob('events.attempt-*.jsonl')))
    if (directory / 'events.jsonl').exists():
        earlier += 1
        for name, aside in (
            ('events.jsonl', f'events.attempt-{earlier}.jsonl'),
            ('summary.json', f'summary.attempt-{earlier}.json'),
            ('summary.original.json', f'summary.original.attempt-{earlier}.json'),  # as a rescore kept it
        ):
            if (directory / name).exists():
                (directory / name).replace(directory / aside)
    return earlier + 1


@contextmanager
def claim(directory: Path, wait: bool = False) -> Iterator[bool]:
    """Lock the episode (its directory) while the block runs; without *wait*, False if another run holds it."""
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(fd)  # releases the lock


def append(path: Path, line: str) -> None:
    """Append one line whole: a long line can take several writes, which other runs could split.

    The lock is on the directory, not the file, because a rescore replaces the file.
    """
    with claim(path.parent, wait=True), path.open('a') as f:
        f.write(line + '\n')


def write_atomically(path: Path, text: str) -> None:
    """Replace *path* at once, so a reader (or a killed writer) never leaves half a file."""
    with tempfile.NamedTemporaryFile('w', dir=path.parent, prefix=f'.{path.name}.', delete=False) as f:
        f.write(text)
    Path(f.name).replace(path)


RUNNER_FIELDS = ('commit', 'worker', 'load_start', 'load_end', 'attempt')  # set by run_one, not in the events


def rescore(directory: Path, report: Callable[[str], None] = print) -> int:
    """Recompute every summary under *directory* from its events, and the results.jsonl beside them.

    What the runner added (the commit, the worker, the load, the attempt) is kept from the old summary,
    and ``scored_by`` says which code scored it now. The first rescore keeps the files as they were
    scored when the episodes ran, as ``summary.original.json`` and ``results.original.jsonl``. Earlier
    attempts keep the summaries they were scored with, and a row one of them lacks (its worker died
    before writing it) is restored from it. An episode another run holds is still running, and is left
    to it; an attempt the runner was killed in before scoring it is left out.
    """
    scored_by = commit()
    fresh: dict[Path, dict[str, Any]] = {}
    earlier: dict[Path, list[dict[str, Any]]] = {}  # each episode's attempts set aside, as they were scored
    episodes = {p.parent for p in directory.rglob('events.jsonl')} | {
        p.parent for p in directory.rglob('summary.attempt-*.json')
    }
    for d in sorted(episodes):
        path = d / 'summary.json'
        with claim(d) as mine:
            if not mine:
                report(f'{d}: running in another worker, not rescored')
                continue
            earlier[d] = [
                {'attempt': int(p.name.split('-')[1].split('.')[0]), **kept}
                for p in d.glob('summary.attempt-*.json')
                if (kept := _read_json(p)).get('id')  # one cut short by a killed run has nothing to index
            ]
            if not (d / 'events.jsonl').exists() or (not path.exists() and (d / 'plan.json').exists()):
                continue  # the runner's attempt, killed before it was scored: rescoring it would count a failure
            old = _read_json(path)
            summary = summarize(read_events(d / 'events.jsonl'))
            summary.update({k: old[k] for k in RUNNER_FIELDS if k in old}, scored_by=scored_by)
            if not old:  # cut short by a killed run: which attempt it is, from the attempts set aside
                summary['attempt'] = len(list(d.glob('events.attempt-*.jsonl'))) + 1
            _keep_original(path, d / 'summary.original.json')
            write_atomically(path, json.dumps(summary, indent=2, default=str) + '\n')
            fresh[d] = summary
    # The runner wrote plan.json for each episode it ran: each scored attempt belongs in its experiment's
    # index, even one whose row a killed worker never finished writing.
    ran = [d for d in sorted(earlier) if (d / 'plan.json').exists()]
    for results in sorted({d.parent / 'results.jsonl' for d in ran} | set(directory.rglob('results.jsonl'))):
        with claim(results.parent, wait=True):  # a run appending a row waits for this, and writes it after
            rows = _rows(results)
            for d in ran:
                if d.parent != results.parent:
                    continue
                for summary in sorted(earlier[d], key=lambda s: s['attempt']):
                    if _row_of(rows, d.name, summary['attempt']) is None:
                        _insert(rows, summary)  # the rest keep the row they were scored with
                if d in fresh:
                    attempt = fresh[d].get('attempt')
                    # in logs from before attempts, the id's last row
                    i = _row_of(rows, d.name, attempt)
                    i = i if i is not None else _row_of(rows, d.name, None)
                    if i is None:
                        _insert(rows, fresh[d])
                    else:
                        rows[i] = fresh[d]
            _keep_original(results, results.parent / 'results.original.jsonl')
            write_atomically(results, ''.join(json.dumps(row, default=str) + '\n' for row in rows))
    return len(fresh)


def _row_of(rows: list[dict[str, Any]], episode_id: str, attempt: Any) -> int | None:
    """The index of the last row of *episode_id*'s *attempt*, or None."""
    return next(
        (i for i in reversed(range(len(rows))) if (rows[i].get('id'), rows[i].get('attempt')) == (episode_id, attempt)),
        None,
    )


def _insert(rows: list[dict[str, Any]], summary: dict[str, Any]) -> None:
    """Add *summary*'s row before the first row of a later attempt at the same episode, else at the end."""
    attempt = summary.get('attempt') or 0
    later = (i for i, r in enumerate(rows) if r.get('id') == summary.get('id') and (r.get('attempt') or 0) > attempt)
    rows.insert(next(later, len(rows)), summary)


def _keep_original(path: Path, original: Path) -> None:
    if path.exists() and not original.exists():
        shutil.copy2(path, original)


def _rows(results: Path) -> list[dict[str, Any]]:
    """An index's rows, one per attempt, as the viewer reads them.

    A line cut short by a killed run is dropped; the rescore rewrites it.
    """
    rows = []
    for line in results.read_text().splitlines() if results.exists() else []:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def _read_json(path: Path) -> dict[str, Any]:
    """A summary.json, or nothing when it is missing or was cut short by a killed run."""
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


async def run_one(
    episode: EpisodePlan, directory: Path, worker: str | None = None, code: str | None = None
) -> dict[str, Any]:
    """Run one attempt at the episode; *code* is the commit the whole run records (see ``commit``)."""
    number = next_attempt(directory)
    (directory / 'plan.json').write_text(episode.model_dump_json(indent=2))
    load_start = os.getloadavg()[0]
    await run_episode(episode, directory, commit=code)
    summary = summarize(read_events(directory / 'events.jsonl'))
    summary.update(commit=code, scored_by=code, attempt=number)
    # Who ran it, and how busy the machine was (one-minute load average): do workers compete?
    summary.update(worker=worker, load_start=round(load_start, 2), load_end=round(os.getloadavg()[0], 2))
    write_atomically(directory / 'summary.json', json.dumps(summary, indent=2, default=str) + '\n')
    return summary


# Validity reasons that say more about this machine or the provider than about the episode: a worker
# that keeps hitting them stops (max_consecutive_invalid) instead of spending every episode's attempts.
BROKEN_HERE = frozenset({'setup', 'runner_error', 'model_error', 'no_model_response'})


def attempt(
    episode: EpisodePlan,
    directory: Path,
    tag: str,
    worker: str | None,
    report: Callable[[str], None],
    code: str | None = None,
    max_attempts: int | None = None,
    after: float | None = None,
) -> dict[str, Any] | None:
    """With the episode locked: run it unless it is done, and return its summary.

    With *after* (when this run started), skip an episode another worker attempted since: workers that
    waited on one episode would otherwise each spend an attempt on it in one launch.
    """
    if done(directory):
        report(f'{tag}: done, skipped')
        return None
    if done(directory, max_attempts):
        report(
            f'{tag}: left invalid after {failures(directory)} attempts, skipped '
            f'(to retry: raise max_attempts, or delete {directory})'
        )
        return None
    if (
        after is not None
        and (directory / 'summary.json').exists()
        and (directory / 'summary.json').stat().st_mtime >= after
    ):
        report(f'{tag}: attempted by another worker during this run, skipped')
        return None
    report(f'{tag}: running')
    summary = asyncio.run(run_one(episode, directory, worker, code))
    append(directory.parent / 'results.jsonl', json.dumps(summary, default=str))
    if summary.get('no_fault_control'):
        verdict = 'control passed' if summary.get('control_passed') else 'control failed'
    else:
        verdict = 'recovered' if summary.get('recovered') else 'not recovered'
    note = '' if summary.get('valid') else f' INVALID {summary.get("validity")} {summary.get("error") or ""}'
    report(
        f'{tag}: {verdict}, stop={summary.get("stop_reason")}, '
        f'calls={summary.get("model_calls")}, cost={summary.get("cost_usd")}{note}'
    )
    return summary


def record(
    root: Path, experiment: Experiment, planned: list[str], fields: dict[str, Any], invocation: dict[str, Any]
) -> None:
    """Write experiment.json: the experiment as now configured, its whole plan, and every ``nasma run`` of it."""
    with claim(root, wait=True):  # other workers write it too
        earlier = _read_json(root / 'experiment.json').get('invocations') or []
        data = {
            'experiment': experiment.model_dump(mode='json'),
            **fields,
            'planned': planned,
            'invocations': [*earlier, invocation],
        }
        write_atomically(root / 'experiment.json', json.dumps(data, indent=2) + '\n')


def run(
    experiment: Experiment,
    paths: Paths,
    *,
    only_scenarios: list[str] | None = None,
    only_treatments: list[str] | None = None,
    worker: str | None = None,
    report: Callable[[str], None] = print,
) -> list[dict[str, Any]]:
    episodes = plan(experiment, paths, only_scenarios=only_scenarios, only_treatments=only_treatments)
    try:
        episodes = prices.fetched(episodes)  # once, for the whole run
    except ValueError as exc:
        raise SystemExit(f'not starting: {exc}') from None
    root = Path(experiment.output) / experiment.name
    root.mkdir(parents=True, exist_ok=True)
    started = time.time()
    code = commit()  # once, for the whole run: a checkout changed while it runs does not relabel episodes
    if code is None:
        report(
            'warning: the code commit is unknown (not a git checkout, or git cannot read it), '
            'so the results will not record it; set NASMA_COMMIT to record one'
        )
    for name, why in skipped(experiment, paths).items():
        report(f'skip {name}: {why}')
    backend = backends.create(experiment.backend.kind, control=experiment.backend.control, **experiment.backend.options)
    unsupported = {e.id: missing for e in episodes if (missing := unmet(e, backend))}
    for episode_id, missing in unsupported.items():
        report(f'skip {episode_id}: cannot run here ({"; ".join(f"{k}: {v}" for k, v in missing.items())})')
    episodes = [e for e in episodes if e.id not in unsupported]
    try:
        planned = [e.id for e in plan(experiment, paths)]
    except ValueError as exc:  # a scenario this run did not select is broken: it still runs what it selected
        report(f"warning: the whole plan does not resolve ({exc}); experiment.json lists only this run's episodes")
        planned = [e.id for e in episodes]
    record(
        root,
        experiment,
        planned=planned,
        fields={
            'commit': code,
            'skipped_scenarios': skipped(experiment, paths),
            'unsupported_here': unsupported,
            'episodes': [e.id for e in episodes],
        },
        invocation={
            'at': datetime.now(UTC).isoformat(timespec='seconds'),
            'scenarios': only_scenarios,
            'treatments': only_treatments,
            'worker': worker,
            'commit': code,
        },
    )
    if outside := [d for d in root.iterdir() if (d / 'plan.json').exists() and d.name not in planned]:
        report(
            f'note: {len(outside)} episodes in {root} are not in the current plan, so this run does not resume '
            'them: the config changed, or it predates per-agent budgets; budget: {mode: shared} keeps the old ids'
        )
    previous = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt('SIGTERM')))
    results = []
    numbered = [(f'[{i}/{len(episodes)}] {e.id}', e) for i, e in enumerate(episodes, start=1)]
    failing: list[str] = []  # the episodes that just ended invalid in a row, by what this machine or provider did

    def go(tag: str, episode: EpisodePlan) -> None:
        directory = root / episode.id
        summary = attempt(episode, directory, tag, worker, report, code, experiment.max_attempts, started)
        if not summary:
            return
        results.append(summary)
        failing[:] = [*failing, episode.id] if set(summary.get('validity') or []) & BROKEN_HERE else []
        if (limit := experiment.max_consecutive_invalid) is not None and len(failing) >= limit:
            raise SystemExit(
                f'stopping: {len(failing)} episodes in a row ended invalid '
                f'({", ".join(summary.get("validity") or [])}, last: {summary.get("error") or "no error text"}). '
                'A dead controller, an empty key or a provider outage fails every episode alike: fix it, then run '
                "again, and the episodes resume. Other workers take this one's episodes meanwhile "
                '(max_consecutive_invalid sets the limit).'
            )

    try:
        # Skip episodes other workers hold, then wait for each of them: one a dead worker left is
        # still not done when it comes free, and runs here.
        held = []
        for tag, episode in numbered:
            with claim(root / episode.id) as mine:
                if mine:
                    go(tag, episode)
                else:
                    report(f'{tag}: running in another worker')
                    held.append((tag, episode))
        if held:
            report(f'waiting for other workers: {len(held)} held')
        for tag, episode in held:
            with claim(root / episode.id, wait=True):
                go(tag, episode)
    finally:
        signal.signal(signal.SIGTERM, previous)
    invalid = [e for e in episodes if not done(root / e.id)]
    if left := sum(done(root / e.id, experiment.max_attempts) for e in invalid):
        report(
            f'{left} of {len(episodes)} episodes left invalid after max_attempts ({experiment.max_attempts}); '
            'to retry them, raise max_attempts or delete their folders'
        )
    if retry := len(invalid) - left:
        report(f'{retry} of {len(episodes)} episodes invalid; run again to retry them')
    return results
