"""What a run records about itself: the code's commit, the whole plan, every attempt, and what rescored it."""

import asyncio
import json
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from nasma.agents.harness import HarnessAgent
from nasma.agents.models import Model, ModelError, ToolCall, Turn, Usage
from nasma.runner import experiment
from nasma.runner.config import Paths, plan
from nasma.runner.episode import Episode
from nasma.telemetry.events import make
from nasma.telemetry.metrics import _spend, _validity

from ..conftest import CONFIGS, ROOT, needs_git
from .test_episodes import experiment_for


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def repository(path):
    path.mkdir(parents=True, exist_ok=True)
    git(path, 'init', '-q')
    (path / 'src').mkdir()
    (path / 'src' / 'code.py').write_text('x = 1\n')
    git(path, 'add', '.')
    git(path, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'first')
    return path


@needs_git
def test_the_commit_is_the_running_code_s_whatever_the_current_directory(tmp_path, monkeypatch):
    monkeypatch.delenv('NASMA_COMMIT', raising=False)
    monkeypatch.chdir(repository(tmp_path / 'other'))  # inside another repository
    assert experiment.commit().removesuffix('-dirty') == git(ROOT, 'rev-parse', '--short=12', 'HEAD')
    monkeypatch.setenv('NASMA_COMMIT', 'from-the-host')  # scripts/dev, for a worktree the container cannot read
    assert experiment.commit() == 'from-the-host'


def test_a_new_source_file_marks_the_commit_dirty_and_other_files_do_not(tmp_path, monkeypatch):
    monkeypatch.delenv('NASMA_COMMIT', raising=False)
    checkout = repository(tmp_path / 'checkout')
    monkeypatch.setattr(experiment, 'CHECKOUT', checkout)
    head = git(checkout, 'rev-parse', '--short=12', 'HEAD')
    (checkout / 'notes.txt').write_text('scratch')
    assert experiment.commit() == head
    (checkout / 'src' / 'scratch.py').write_text('y = 2\n')
    assert experiment.commit() == f'{head}-dirty'
    monkeypatch.setattr(experiment, 'CHECKOUT', checkout / 'src')  # a copy inside some repository: unknown
    assert experiment.commit() is None


def test_a_run_records_its_commit_whole_plan_and_inputs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('NASMA_COMMIT', 'abc123')
    exp = experiment_for(['false-alarm'], ['native', 'independent'])
    lines: list[str] = []
    native = experiment.run(exp, Paths(CONFIGS), only_treatments=['native'], worker='w1', report=lines.append)
    experiment.run(exp, Paths(CONFIGS), only_treatments=['independent'], report=lines.append)
    root = tmp_path / 'runs' / 'test'
    record = json.loads((root / 'experiment.json').read_text())
    assert sorted(record['planned']) == sorted(e.id for e in plan(exp, Paths(CONFIGS)))  # both filters' episodes
    assert [(i['treatments'], i['worker'], i['commit']) for i in record['invocations']] == [
        (['native'], 'w1', 'abc123'),
        (['independent'], None, 'abc123'),
    ]
    (summary,) = native
    assert (summary['commit'], summary['scored_by'], summary['attempt']) == ('abc123', 'abc123', 1)
    events = [json.loads(line) for line in (root / summary['id'] / 'events.jsonl').read_text().splitlines()]
    data = {e['type'].removeprefix('nasma.'): e['data'] for e in events}
    assert data['episode.started']['commit'] == 'abc123'
    schemas = data['agents.started']['tool_schemas']['native']
    assert schemas[0]['function']['name'] == 'finish' and all('parameters' in s['function'] for s in schemas)
    assert data['agents.started']['oracle_scripts']['native']['org'] == 'native'
    assert not any('warning' in line for line in lines)

    monkeypatch.setattr(experiment, 'commit', lambda: None)
    experiment.run(exp, Paths(CONFIGS), report=lines.append)
    assert any(line.startswith('warning: the code commit is unknown') for line in lines)


def test_the_agents_work_against_the_deadline_agents_started_records(tmp_path):
    (episode_plan,) = plan(experiment_for(['false-alarm'], ['native']), Paths(CONFIGS))
    episode = Episode(episode_plan, tmp_path)
    asyncio.run(episode.run())
    started = next(e for e in episode.bus.history if e.kind == 'agents.started')
    assert episode.coordinator is not None
    assert episode.coordinator.deadline_at - episode.bus.started == pytest.approx(started.data['deadline_at'])


class Outage(Model):
    name = 'outage'

    async def complete(self, messages, tools):
        raise ModelError('g: 503 service unavailable')


def test_an_invalid_episode_runs_again_keeps_each_attempt_and_stops_at_max_attempts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('NASMA_COMMIT', 'abc123')  # a copy that is not a git checkout has no commit of its own
    monkeypatch.setattr(Episode, '_agent', lambda self, *a: HarnessAgent(Outage()))
    exp = experiment_for(['client-prefix-acl'], ['native'], max_attempts=2)
    lines: list[str] = []
    for _ in range(3):
        experiment.run(exp, Paths(CONFIGS), report=lines.append)
    root = tmp_path / 'runs' / 'test'
    rows = [json.loads(line) for line in (root / 'results.jsonl').read_text().splitlines()]
    assert [(r['attempt'], r['validity']) for r in rows] == [(1, ['model_error']), (2, ['model_error'])]
    directory = root / rows[0]['id']
    assert (directory / 'events.attempt-1.jsonl').exists() and (directory / 'summary.attempt-1.json').exists()
    assert json.loads((directory / 'summary.json').read_text())['attempt'] == 2
    assert any('left invalid after 2 attempts, skipped (to retry: raise max_attempts' in line for line in lines)
    assert lines[-1].startswith('1 of 1 episodes left invalid after max_attempts (2); to retry them')

    # A rescore rewrites each attempt's own row; a third attempt killed before it was scored is left alone.
    first_row = rows[0]
    experiment.rescore(tmp_path / 'runs', report=lambda _: None)
    rows = [json.loads(line) for line in (root / 'results.jsonl').read_text().splitlines()]
    assert rows[0] == first_row and rows[1]['attempt'] == 2 and rows[1]['scored_by'] == 'abc123'
    assert experiment.next_attempt(directory) == 3
    assert (directory / 'summary.original.attempt-2.json').exists()  # the original goes with its attempt
    (directory / 'events.jsonl').write_text('{"type": "nasma.cut')  # killed mid-line, never scored
    experiment.rescore(tmp_path / 'runs', report=lambda _: None)
    assert not (directory / 'summary.json').exists() and experiment.failures(directory) == 2


def test_a_rescore_restores_the_row_of_an_attempt_whose_worker_died_before_writing_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Episode, '_agent', lambda self, *a: HarnessAgent(Outage()))
    exp = experiment_for(['client-prefix-acl'], ['native'], max_attempts=3)
    append = experiment.append
    monkeypatch.setattr(experiment, 'append', lambda path, line: None)  # attempt 1 is scored, then its worker dies
    experiment.run(exp, Paths(CONFIGS), report=lambda _: None)
    monkeypatch.setattr(experiment, 'append', append)
    experiment.run(exp, Paths(CONFIGS), report=lambda _: None)  # attempt 2, with its row
    root = tmp_path / 'runs' / 'test'
    (directory,) = [d for d in root.iterdir() if d.is_dir()]
    assert experiment.next_attempt(directory) == 3  # attempt 3 starts, and is killed before it is scored
    (directory / 'events.jsonl').write_text('{"type": "nasma.cut')

    replace = experiment.write_atomically
    writers: list[threading.Thread] = []

    def append_meanwhile(path, text):  # another experiment's worker finishes an episode during the rescore
        if path.name == 'results.jsonl':
            writers.append(threading.Thread(target=experiment.append, args=(path, json.dumps({'id': 'other'}))))
            writers[-1].start()
            writers[-1].join(0.3)
        replace(path, text)

    monkeypatch.setattr(experiment, 'write_atomically', append_meanwhile)
    experiment.rescore(tmp_path / 'runs', report=lambda _: None)
    for writer in writers:
        writer.join()
    rows = [json.loads(line) for line in (root / 'results.jsonl').read_text().splitlines()]
    assert [(r['id'] == directory.name, r.get('attempt')) for r in rows] == [(True, 1), (True, 2), (False, None)]
    assert rows[0] == json.loads((directory / 'summary.attempt-1.json').read_text())  # as it was scored
    assert rows[1] == json.loads((directory / 'summary.attempt-2.json').read_text())
    assert experiment.failures(directory) == 2 and not experiment.done(directory, 3)
    monkeypatch.setattr(experiment, 'write_atomically', replace)  # no other worker this time
    before = (root / 'results.jsonl').read_text()
    experiment.rescore(tmp_path / 'runs', report=lambda _: None)  # again: nothing is added twice
    assert (root / 'results.jsonl').read_text() == before


def test_workers_launched_together_spend_one_attempt_on_an_episode(tmp_path):
    directory = tmp_path / 'e'
    directory.mkdir()
    started = time.time() - 1  # this worker started, then another one attempted the episode
    (directory / 'summary.json').write_text(json.dumps({'completed': True, 'valid': False}))
    lines: list[str] = []
    assert experiment.attempt(None, directory, 'e', None, lines.append, max_attempts=3, after=started) is None
    assert lines == ['e: attempted by another worker during this run, skipped']


def test_a_run_says_when_the_folder_holds_episodes_outside_its_plan(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    experiment.run(experiment_for(['false-alarm'], ['native']), Paths(CONFIGS), report=lambda _: None)
    lines: list[str] = []
    changed = experiment_for(['false-alarm'], ['native'], budget={'deadline_s': 30, 'tail_s': 13})
    experiment.run(changed, Paths(CONFIGS), report=lines.append)
    assert any(line.startswith('note: 1 episodes in') and 'budget: {mode: shared}' in line for line in lines)


def test_rescoring_while_a_run_appends_loses_no_rows(tmp_path, monkeypatch):
    root = tmp_path / 'exp'
    root.mkdir()
    results = root / 'results.jsonl'
    results.write_text(json.dumps({'id': 'e0'}) + '\n')
    replace, writers = experiment.write_atomically, []

    def append_meanwhile(path, text):  # a run finishes an episode just as the rescore replaces the index
        writers.append(threading.Thread(target=experiment.append, args=(results, json.dumps({'id': 'e1'}))))
        writers[-1].start()
        writers[-1].join(0.3)  # without the lock it writes to the file about to be replaced
        replace(path, text)

    monkeypatch.setattr(experiment, 'write_atomically', append_meanwhile)
    experiment.rescore(tmp_path, report=lambda _: None)
    writers[0].join()
    assert [json.loads(line)['id'] for line in results.read_text().splitlines()] == ['e0', 'e1']


def test_rescore_leaves_an_episode_another_run_holds(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (summary,) = experiment.run(experiment_for(['false-alarm'], ['native']), Paths(CONFIGS), report=lambda _: None)
    directory = tmp_path / 'runs' / 'test' / summary['id']
    lines: list[str] = []
    with experiment.claim(directory):
        assert experiment.rescore(tmp_path / 'runs', report=lines.append) == 0
    assert lines == [f'{directory}: running in another worker, not rescored']
    assert not (directory / 'summary.original.json').exists()


def test_without_fcntl_nasma_says_where_it_runs_instead_of_a_traceback():
    hidden = "import sys; sys.modules['fcntl'] = None; from nasma.runner import cli"
    done = subprocess.run([sys.executable, '-c', hidden], capture_output=True, text=True)
    assert done.returncode == 1 and 'WSL2' in done.stderr and 'Traceback' not in done.stderr


def turn(agent, provider=None, tool_calls=(), **usage):
    data = {'usage': {'provider': provider, 'prompt_tokens': 1, **usage}, 'tool_calls': list(tool_calls)}
    return make('agent.turn', agent, data)


def test_the_summary_names_the_providers_and_how_each_agent_stopped():
    started = make('episode.started', 'runner', {'plan': {'budget': {'mode': 'per_agent'}}})
    finish, look = [{'name': 'finish'}], [{'name': 'look'}]
    events = [
        started,
        turn('access', 'ProviderA', look, cost_usd=0.01),
        turn('access', 'ProviderA', finish, cost_usd=0.01),
        turn('access', 'ProviderA', cost_usd=0.01),  # woken by a late update, answers in text: it had finished
        turn('hosting', 'ProviderB', look, cost_usd=0.02),
        turn('hosting', 'ProviderB', cost_usd=0.02),  # text only, without finish since it last used a tool
        turn('fabric', 'ProviderB', cost_usd=0.02),  # never used a tool
        make('budget.stop', 'runner', {'reason': 'deadline', 'dropped': {'core': 'call_budget_exhausted'}}),
    ]
    spend = _spend(events)
    assert spend['providers'] == {'ProviderA': 3, 'ProviderB': 3}
    assert (spend['budget_mode'], spend['dropped_agents']) == ('per_agent', {'core': 'call_budget_exhausted'})
    assert (spend['cost_usd'], spend['calls_cut_off']) == (0.09, 0)
    assert spend['stopped_without_finish'] == ['fabric', 'hosting']
    cut = make('agent.turn', 'access', {'call': 3, 'stop_reason': 'deadline'})  # billed maybe, no usage
    assert (_spend([*events, cut])['cost_usd'], _spend([*events, cut])['calls_cut_off']) == (None, 1)
    assert _spend([turn('access', cost_usd=None)])['cost_usd'] is None  # a call with no cost: unknown
    unmetered = make('agent.turn', 'access', {'external': True, 'stopped': True})  # its CLI reported no usage
    assert _spend([*events, unmetered])['cost_usd'] is None
    nothing = _spend([])
    assert nothing['cost_usd'] == 0.0 and isinstance(nothing['cost_usd'], float)
    assert (nothing['budget_mode'], nothing['providers']) == ('shared', {})


def test_a_provider_that_never_answers_makes_the_episode_invalid():
    status = {'completed': True, 'cleanup_passed': True}
    assert _validity(status, {'model_calls': 0, 'calls_cut_off': 1}) == ['no_model_response']
    assert _validity(status, {'model_calls': 2, 'calls_cut_off': 1}) == []


class Looping(Model):
    """Asks for a tool on every turn, so only the budget or the deadline stops it."""

    name = 'looping'

    async def complete(self, messages, tools):
        call = ToolCall(id=f'c{len(messages)}', name='noop')
        return Turn(message={'role': 'assistant', 'content': ''}, tool_calls=[call], usage=Usage(prompt_tokens=1))


@pytest.mark.parametrize('treatment', ['native', 'independent', 'a2a'])
def test_an_agent_that_spends_its_own_budget_stops_the_episode_for_the_budget(treatment, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Episode, '_agent', lambda self, *a: HarnessAgent(Looping()))
    exp = experiment_for(['client-prefix-acl'], [treatment], budget={'model_calls': 3, 'deadline_s': 30, 'tail_s': 1})
    (summary,) = experiment.run(exp, Paths(CONFIGS), report=lambda _: None)
    assert summary['stop_reason'] == 'call_budget_exhausted', summary['dropped_agents']
    assert summary['budget_mode'] == 'per_agent' and set(summary['dropped_agents'].values()) == {
        'call_budget_exhausted'
    }


def test_the_episode_does_not_end_early_when_the_faults_never_broke_the_service(tmp_path):
    from nasma.agents.coordinator import Coordinator
    from nasma.environment.faults import Kind
    from nasma.telemetry.scoring import RecoveryPolicy

    (episode_plan,) = plan(experiment_for(['false-alarm'], ['native']), Paths(CONFIGS))
    episode = Episode(episode_plan, tmp_path)
    episode.coordinator = Coordinator(['native'], max_calls=1)
    episode.coordinator.idle['native'] = True
    episode.bus.emit('fault.injected', 'runner', {'fault': 'f'})
    fault = SimpleNamespace(name='f', kind=type('Static', (), {'drive': Kind.drive})(), spec=SimpleNamespace(at_s=None))
    policy = RecoveryPolicy(
        window_seconds=10, max_latency_seconds=3, min_success_fraction=1, max_probe_gap_seconds=5, min_samples=4
    )

    def over(healthy):
        samples = [SimpleNamespace(started_at=t, completed_at=t + 0.1, success=healthy(t), content_correct=True)
                   for t in range(1, 40)]  # fmt: skip
        workload = SimpleNamespace(samples=samples, policy=policy)
        return episode._over([workload], [fault], [], agent_start=0.0, deadline=100.0, agents_done=True)

    assert not over(lambda t: True)  # healthy throughout: the faults never bit, so nothing is over yet
    assert over(lambda t: t > 5)  # broken, then a lasting window
    assert not over(lambda t: t > 5 and t < 35)  # broken again at the end: a relapse
    episode.bus.close()
