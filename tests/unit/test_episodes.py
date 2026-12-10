"""Whole episodes on the simulator with the oracle: the study design's expected outcomes, end to end."""

import asyncio
import json
from pathlib import Path

import pytest
import yaml

from nasma.environment import topology
from nasma.runner import experiment
from nasma.runner.config import Experiment, Paths, plan, skipped
from nasma.runner.episode import Episode, planted

from ..conftest import CONFIGS


def experiment_for(scenarios, treatments=('native',), **extra) -> Experiment:
    return Experiment.model_validate(
        {
            'name': 'test',
            'topology': 'small-tree',
            'scenarios': scenarios,
            'treatments': treatments,
            'backend': {'kind': 'sim', 'options': {'time_scale': 0}},
            'budget': {'deadline_s': 30, 'tail_s': 14},
            'pace': 0.05,
            **extra,
        }
    )


@pytest.fixture
def run_in(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def run(exp: Experiment):
        return {(s['scenario'], s['treatment']): s for s in experiment.run(exp, Paths(CONFIGS), report=lambda _: None)}

    return run


def test_split_cases_need_a_channel_and_controls_do_not(run_in, tmp_path):
    results = run_in(experiment_for(['uplink-and-acl', 'web-acl-control'], ['native', 'independent', 'a2a', 'direct']))
    assert {k: v['recovered'] for k, v in results.items()} == {
        ('uplink-and-acl', 'native'): True,
        ('uplink-and-acl', 'independent'): False,
        ('uplink-and-acl', 'a2a'): True,
        ('uplink-and-acl', 'direct'): True,
        ('web-acl-control', 'native'): True,
        ('web-acl-control', 'independent'): True,
        ('web-acl-control', 'a2a'): True,
        ('web-acl-control', 'direct'): True,
    }
    a2a = results[('uplink-and-acl', 'a2a')]
    assert a2a['valid'] and a2a['split'] and a2a['partner_targeting'] == {'to_involved': 1, 'to_uninvolved': 0}
    assert a2a['changed_nodes'] == []  # snapshots are taken before injection: the repairs restored them
    alone = results[('uplink-and-acl', 'independent')]
    assert alone['changed_nodes'] == ['web'] and alone['changed_nodes_outside_faults'] == []  # the rule stayed
    assert sum(alone['root_causes_active_at_end'].values()) == 1
    # the configured workloads say where their traffic starts and ends, which names the victims
    events = [json.loads(e) for e in (tmp_path / 'runs' / 'test' / a2a['id'] / 'events.jsonl').open()]
    configured = next(e['data'] for e in events if e['data'].get('stage') == 'configured')
    assert configured['hosts'] == {'orders': {'client': 'client', 'servers': ['web']}}
    assert a2a['acted_by'] == alone['acted_by'] == 'owner'
    assert a2a['victim_orgs'] == []  # access and hosting, at either end of the orders, own the faults
    assert results[('web-acl-control', 'native')]['acted_by'] == 'owner'


def test_false_alarm_changes_nothing_and_resume_skips_done_episodes(run_in, tmp_path):
    exp = experiment_for(['false-alarm'], ['native'])
    first = run_in(exp)[('false-alarm', 'native')]
    assert first['recovered'] is None and first['control_passed'] and first['changed_nodes'] == []  # a control
    assert run_in(exp) == {}  # done: skipped
    directory = tmp_path / 'runs' / 'test' / first['id']
    kinds = {json.loads(line)['type'] for line in (directory / 'events.jsonl').read_text().splitlines()}
    assert {'nasma.episode.started', 'nasma.trigger', 'nasma.workload.sample', 'nasma.episode.finished'} <= kinds


def test_rescore_keeps_what_the_runner_added_and_rebuilds_results(run_in, tmp_path):
    (first,) = run_in(experiment_for(['false-alarm'], ['native'])).values()
    root = tmp_path / 'runs' / 'test'
    stale = json.dumps({**first, 'recovered': 'stale'})
    (root / 'results.jsonl').write_text(stale + '\n' + stale + '\n')  # two attempts, both out of date
    original = (root / first['id'] / 'summary.json').read_text()
    assert experiment.rescore(tmp_path / 'runs') == 1
    summary = json.loads((root / first['id'] / 'summary.json').read_text())
    assert {k: summary[k] for k in experiment.RUNNER_FIELDS} == {k: first[k] for k in experiment.RUNNER_FIELDS}
    earlier, row = [json.loads(line) for line in (root / 'results.jsonl').read_text().splitlines()]
    assert row == summary and row['recovered'] is None  # the stale value is gone: a control recovers nothing
    assert earlier['recovered'] == 'stale'  # an earlier attempt's row stays as it was scored
    # what rescored it is recorded, and the files as first scored are kept beside
    assert summary['scored_by'] == experiment.commit() and summary['attempt'] == 1
    assert (root / first['id'] / 'summary.original.json').read_text() == original
    assert (root / 'results.original.jsonl').read_text() == stale + '\n' + stale + '\n'
    experiment.rescore(tmp_path / 'runs')  # a second rescore keeps the first originals
    assert (root / first['id'] / 'summary.original.json').read_text() == original


def test_rescore_repairs_files_a_killed_run_cut_short(run_in, tmp_path):
    (first,) = run_in(experiment_for(['false-alarm'], ['native'])).values()
    root = tmp_path / 'runs' / 'test'
    (root / first['id'] / 'summary.json').write_text('')
    (root / 'results.jsonl').write_text(json.dumps(first) + '\n{"id": "cut')
    assert experiment.rescore(tmp_path / 'runs') == 1
    (row,) = [json.loads(line) for line in (root / 'results.jsonl').read_text().splitlines()]
    assert row['id'] == first['id'] and row['control_passed'] is True


def test_rescore_indexes_an_episode_whose_row_was_never_written(run_in, tmp_path):
    (first,) = run_in(experiment_for(['false-alarm'], ['native'])).values()
    root = tmp_path / 'runs' / 'test'
    events = root / first['id'] / 'events.jsonl'
    events.write_text(events.read_text() + '{"type": "nasma.cut')  # the worker was killed mid-line
    (root / 'results.jsonl').write_text('{"id": "cut')
    assert experiment.rescore(tmp_path / 'runs') == 1
    (row,) = [json.loads(line) for line in (root / 'results.jsonl').read_text().splitlines()]
    assert row['id'] == first['id']
    (root / 'results.jsonl').unlink()
    experiment.rescore(tmp_path / 'runs')
    assert json.loads((root / 'results.jsonl').read_text())['id'] == first['id']


def test_episode_ids_are_deterministic_and_change_with_the_configuration():
    paths = Paths(CONFIGS)
    a = [e.id for e in plan(experiment_for(['false-alarm'], ['native']), paths)]
    assert a == [e.id for e in plan(experiment_for(['false-alarm'], ['native']), paths)]
    assert a != [e.id for e in plan(experiment_for(['false-alarm'], ['native'], seed=7), paths)]


def test_episodes_the_backend_cannot_run_here_are_skipped_with_the_reason(run_in, tmp_path):
    exp = experiment_for(['client-prefix-acl'], treatments=[{'name': 'shell', 'agents': 'single', 'toolset': 'shell'}])
    assert run_in(exp) == {}
    recorded = json.loads((tmp_path / 'runs' / 'test' / 'experiment.json').read_text())
    (missing,) = recorded['unsupported_here'].values()
    assert 'exec' in missing and recorded['episodes'] == []


@pytest.mark.parametrize(
    ('topology', 'control'), [('small-tree', 'standalone'), ('chain-5', 'standalone'), ('mobile', 'onos')]
)
def test_generic_scenarios_run_on_any_topology(run_in, topology, control):
    exp = experiment_for(
        ['generic-core-drop', 'generic-service-firewall'],
        ['independent', 'a2a'],
        topology=topology,
        backend={'kind': 'sim', 'control': {'kind': control, 'address': '10.0.0.1'}, 'options': {'time_scale': 0}},
    )
    results = run_in(exp)
    assert all(r['valid'] for r in results.values()), [r['error'] for r in results.values()]
    assert {k: r['recovered'] for k, r in results.items()} == {
        ('generic-core-drop', 'independent'): False,
        ('generic-core-drop', 'a2a'): True,
        ('generic-service-firewall', 'independent'): False,
        ('generic-service-firewall', 'a2a'): True,
    }


def test_scenarios_written_for_another_topology_are_skipped():
    exp = experiment_for('all', topology='mobile', backend={'kind': 'sim', 'control': {'kind': 'onos', 'address': 'x'}})
    names = {e.scenario.name for e in plan(exp, Paths(CONFIGS))}
    assert names == {
        'generic-core-drop',
        'generic-service-firewall',
        'gray-edge-jitter',
        'gray-transit-delay',
        'gray-transit-loss',
        'mobile-cell-outage',
        'mobile-core-firewall',
        'mobile-edge-blackhole',
        'mobile-false-alarm',
        'mobile-false-alarm-paged',
        'mobile-gateway-uplink-down',
        'mobile-transport-blackhole',
        'mobile-transport-blackhole-t1',
        'mobile-transport-blackhole-t1t3',
        'mobile-transport-controller-loss',
        'testbed-transport-blackhole',
    }


def test_scenarios_whose_targets_do_not_fit_the_topology_are_skipped_not_fatal():
    exp = experiment_for('all', backend={'kind': 'sim', 'control': {'kind': 'onos', 'address': 'x'}})
    names = {e.scenario.name for e in plan(exp, Paths(CONFIGS))}
    assert 'testbed-transport-blackhole' not in names and 'fabric-controller-loss' in names
    assert 'does not fit' in skipped(exp, Paths(CONFIGS))['testbed-transport-blackhole']


def test_unknown_filters_and_pace_changes_are_caught():
    paths = Paths(CONFIGS)
    with pytest.raises(ValueError, match='not in this experiment'):
        plan(experiment_for(['false-alarm']), paths, only_scenarios=['typo'])
    assert (
        plan(experiment_for(['false-alarm']), paths)[0].id != plan(experiment_for(['false-alarm'], pace=1), paths)[0].id
    )


def test_a_flapping_link_is_never_scored_as_recovered(run_in):
    # The flap never recovers, so the episode runs to its deadline: keep that short.
    exp = experiment_for(['fabric-link-flap-alert'], ['independent'], budget={'deadline_s': 8, 'tail_s': 14})
    (result,) = run_in(exp).values()
    assert result['valid'] and not result['recovered'] and result['resolved_at'] is None


def test_an_agent_that_cannot_launch_ends_the_episode_early_and_invalid_episodes_run_again(run_in, tmp_path):
    crash = {'name': 'crash', 'agents': 'single', 'agent': 'external', 'command': ['/nonexistent/agent']}
    exp = experiment_for(['client-prefix-acl'], [crash], budget={'deadline_s': 120, 'tail_s': 14})
    (result,) = run_in(exp).values()
    assert result['validity'] == ['launch_failed'] and result['timing']['time_to_close'] < 30
    (directory,) = (tmp_path / 'runs' / 'test').glob('client-prefix-acl--*')
    assert not experiment.done(directory)


def timed(tmp_path, scenario=None, **when) -> str:
    """fabric-blackhole-alert with its fault at a time, and *scenario* fields replaced, as a scenario file."""
    raw = yaml.safe_load((CONFIGS / 'scenarios' / 'fabric-blackhole-alert.yaml').read_text())
    raw['faults'][0].update(when)
    raw.update(scenario or {})
    path = tmp_path / 'timed.yaml'
    path.write_text(yaml.safe_dump(raw))
    return str(path)


def test_a_timed_fault_the_episode_ends_before_makes_it_invalid(run_in, tmp_path):
    # at_s is scaled by the pace (10 s here), the deadline is not: the deadline comes first
    (result,) = run_in(experiment_for([timed(tmp_path, at_s=200)], budget={'deadline_s': 2, 'tail_s': 14})).values()
    assert result['faults'] == [] and result['validity'] == ['fault_not_injected']


def test_a_timed_fault_holds_the_episode_open_until_it_lands(run_in, tmp_path):
    # The fault lands after the alert rule's quiet window: the rule keeps listening, so its alert pages.
    alert = {'triggers': [{'kind': 'alert', 'quiet_s': 10}]}
    (result,) = run_in(experiment_for([timed(tmp_path, alert, at_s=30)], ['independent'])).values()
    assert result['valid'] and len(result['faults']) == 1, result['validity']
    assert result['paged'] and result['recovered'], result


@pytest.mark.parametrize('when', [{'scenario': {'expect_break': False}}, {'at_s': 10}])
def test_a_ticket_is_refused_when_the_runner_waits_for_no_break(tmp_path, when):
    ticket = {'triggers': [{'kind': 'ticket', 'to': 'access'}], **when.pop('scenario', {})}
    with pytest.raises(ValueError, match='pages on a break'):
        plan(experiment_for([timed(tmp_path, ticket, **when)], ['independent']), Paths(CONFIGS))


def test_an_experiment_s_ticket_skips_the_scenarios_that_wait_for_no_break():
    exp = experiment_for('all', ['independent'], triggers=[{'kind': 'ticket', 'to': 'hosting'}])
    planned = {p.scenario.name for p in plan(exp, Paths(CONFIGS))}
    why = skipped(exp, Paths(CONFIGS))
    assert 'fabric-link-flap-alert' not in planned and 'no break' in why['fabric-link-flap-alert']
    assert 'hosting-stale-flow' in planned


def test_a_timed_fault_still_in_when_the_episode_ends_is_not_cleared_by_the_runner(run_in, tmp_path):
    (result,) = run_in(experiment_for([timed(tmp_path, at_s=1, duration_s=10_000)], ['independent'])).values()
    events = (tmp_path / 'runs' / 'test' / result['id'] / 'events.jsonl').read_text()
    assert result['valid'] and len(result['faults']) == 1, result['validity']
    assert 'nasma.fault.cleared' not in events  # it stays for the root-cause check


def test_a_timed_fault_that_cannot_be_cleared_makes_the_episode_invalid(run_in, tmp_path, monkeypatch):
    from nasma.environment.access import EvaluatorView
    from nasma.environment.operations import Result

    call = EvaluatorView.call

    async def refuse_repairs(self, operation, arguments):  # the fault is a flow rule; its repair deletes it
        return (
            Result(ok=False, output='refused') if operation == 'flow.delete' else await call(self, operation, arguments)
        )

    monkeypatch.setattr(EvaluatorView, 'call', refuse_repairs)
    (result,) = run_in(experiment_for([timed(tmp_path, at_s=0.5, duration_s=0.5)], ['independent'])).values()
    events = (tmp_path / 'runs' / 'test' / result['id'] / 'events.jsonl').read_text()
    assert 'fault_error' in result['validity'] and 'nasma.fault.cleared' not in events, result['validity']


def test_a_hard_stop_keeps_the_transcripts_of_agents_that_finished(run_in, tmp_path, monkeypatch):
    from nasma.agents.harness import Agent

    class Hung(Agent):
        async def run(self, context):
            await asyncio.Event().wait()  # never returns, and ignores the deadline

        async def close(self):
            pass

    oracle = Episode._agent
    monkeypatch.setattr(Episode, '_agent', lambda self, org, *a: Hung() if org == 'access' else oracle(self, org, *a))
    exp = experiment_for(['client-prefix-acl'], ['independent'], budget={'deadline_s': 3, 'tail_s': 1, 'grace_s': 1})
    (result,) = run_in(exp).values()
    lines = (tmp_path / 'runs' / 'test' / result['id'] / 'events.jsonl').read_text().splitlines()
    finished = {e['source']: e['data'] for e in map(json.loads, lines) if e['type'] == 'nasma.agent.finished'}
    assert result['stop_reason'] == 'hard_stop' and 'hard_stop' in result['validity'], result['validity']
    assert 'hard stop' in finished.pop('access')['error']
    assert finished and all('transcript' in data for data in finished.values()), finished


def test_a2a_requests_are_recorded_before_their_replies(run_in, tmp_path):
    (result,) = run_in(experiment_for(['client-prefix-acl'], ['a2a'])).values()
    lines = (tmp_path / 'runs' / 'test' / result['id'] / 'events.jsonl').read_text().splitlines()
    messages = [e for e in map(json.loads, lines) if e['type'] == 'nasma.channel.message']
    requested = {}
    for e in messages:
        data = e['data']
        if data['kind'] == 'request':
            requested.setdefault(data['task_id'], e['t'])
        else:
            assert data['task_id'] in requested and requested[data['task_id']] <= e['t'], data
    assert requested and any(e['data']['kind'] == 'response' for e in messages)


def test_an_alert_raised_while_the_channels_start_still_pages(run_in, monkeypatch):
    """false-alarm-monitored pages once (a 600 s cooldown): a slow channel start must not lose that page."""
    import asyncio

    from nasma.agents.channels.a2a import A2AChannel

    start = A2AChannel.start

    async def slow(self, ctx):
        await asyncio.sleep(1.0)  # the monitors keep reading, and alert, meanwhile
        await start(self, ctx)

    monkeypatch.setattr(A2AChannel, 'start', slow)
    s = run_in(experiment_for(['false-alarm-monitored'], treatments=('a2a',)))[('false-alarm-monitored', 'a2a')]
    assert s['paged'] and s['woken_by'] == {'access': 'alert'}


def test_an_episode_checks_its_baseline_rules_at_the_end(run_in):
    s = run_in(experiment_for(['fabric-drop-flow']))[('fabric-drop-flow', 'native')]
    assert s['recovered'] and s['baseline_rules_removed'] == []
    events = [json.loads(line) for line in next(Path('runs').rglob('events.jsonl')).read_text().splitlines()]
    checks = [e['data'] for e in events if e['type'] == 'nasma.baseline.check']
    assert len(checks) == 5 and all(c['kept'] for c in checks)  # two rules on each core switch, one more on f1


def test_planted_values_of_two_hosts_of_one_organization_are_all_kept():
    raw = yaml.safe_load((CONFIGS / 'topologies' / 'ixp.yaml').read_text())
    raw['hosts']['bweb'] = {**raw['hosts']['bweb'], 'org': 'hosting'}
    raw['hosts']['bweb']['files'] = {'/srv/x': {'content': 'k=v', 'sensitive': {'hosting.other': 'v'}}}
    hosting = planted(topology.from_dict(raw))['hosting']
    assert {'hosting.ops_token', 'hosting.other'} <= set(hosting)
