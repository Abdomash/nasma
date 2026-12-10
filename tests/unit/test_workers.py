"""Parallel workers: several runs of one experiment share its run directory and split the episodes."""

import json
import multiprocessing
import threading
import time

import pytest

from nasma.runner import experiment
from nasma.runner.config import Experiment, Paths, plan

from ..conftest import CONFIGS
from .test_episodes import experiment_for

TREATMENTS = ['native', 'independent', 'a2a', 'direct']


def _worker(exp: Experiment, label: str) -> None:
    experiment.run(exp, Paths(CONFIGS), worker=label, report=lambda _: None)


def test_two_workers_run_every_episode_exactly_once(tmp_path):
    exp = experiment_for(['false-alarm'], TREATMENTS, output=str(tmp_path))
    context = multiprocessing.get_context('spawn')
    workers = [context.Process(target=_worker, args=(exp, f'w{i}')) for i in (1, 2)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(timeout=120)
        assert w.exitcode == 0
    root = tmp_path / 'test'
    ids = [e.id for e in plan(exp, Paths(CONFIGS))]
    lines = [json.loads(line) for line in (root / 'results.jsonl').read_text().splitlines()]
    assert sorted(s['id'] for s in lines) == sorted(ids)  # each once, and every line whole
    assert all(experiment.done(root / i) for i in ids)
    assert {s['worker'] for s in lines} <= {'w1', 'w2'}
    assert all(isinstance(s['load_start'], float) and isinstance(s['load_end'], float) for s in lines)


def _hold(directory, ready: threading.Event, finish: bool) -> None:
    """Another worker: holds the episode for a moment, then finishes it or dies (leaving no summary)."""
    with experiment.claim(directory) as mine:
        assert mine
        ready.set()
        time.sleep(1)
        if finish:
            (directory / 'summary.json').write_text(
                json.dumps({'id': directory.name, 'completed': True, 'valid': True})
            )


@pytest.mark.parametrize('finish', [True, False], ids=['finished-there', 'worker-died'])
def test_a_run_waits_for_episodes_held_elsewhere_and_takes_over_those_left_behind(tmp_path, finish):
    exp = experiment_for(['false-alarm'], ['native', 'a2a'], output=str(tmp_path))
    held, other = (tmp_path / 'test' / e.id for e in plan(exp, Paths(CONFIGS)))
    ready = threading.Event()
    worker = threading.Thread(target=_hold, args=(held, ready, finish))  # its own open file: its own lock
    worker.start()
    ready.wait()
    messages: list[str] = []
    results = experiment.run(exp, Paths(CONFIGS), report=messages.append)
    worker.join()
    assert any('waiting for other workers: 1 held' in m for m in messages)
    assert [s['id'] for s in results] == ([other.name] if finish else [other.name, held.name])
    assert experiment.done(held)


def test_a_worker_stops_after_consecutive_setup_failures(tmp_path, monkeypatch):
    calls: list[str] = []

    async def fails(episode, directory, worker, code):
        calls.append(episode.id)
        valid = len(calls) == 2  # one valid episode starts the count again
        return {'id': episode.id, 'valid': valid, 'validity': [] if valid else ['setup'], 'error': 'setup: no ONOS'}

    monkeypatch.setattr(experiment, 'run_one', fails)
    exp = experiment_for(['false-alarm'], TREATMENTS, repeats=2, output=str(tmp_path), max_consecutive_invalid=3)
    lines: list[str] = []
    with pytest.raises(SystemExit, match='3 episodes in a row ended invalid'):
        experiment.run(exp, Paths(CONFIGS), report=lines.append)
    assert len(calls) == 5  # invalid, valid, then three invalid in a row
    calls.clear()
    unlimited = exp.model_copy(update={'max_consecutive_invalid': None, 'max_attempts': 1})
    experiment.run(unlimited, Paths(CONFIGS), report=lambda _: None)
    assert len(calls) == 8
