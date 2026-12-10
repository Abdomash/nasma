"""Reading a run directory and the report's table: what it counts, how, and the analysis script."""

import importlib.util
import itertools
import json

import pytest
from typer.testing import CliRunner

from nasma.runner import experiment
from nasma.runner.cli import app
from nasma.telemetry import report as reporting
from nasma.telemetry.events import make
from nasma.telemetry.sinks import JsonlSink, read_events

from ..conftest import ROOT

spec = importlib.util.spec_from_file_location('analyze', ROOT / 'scripts' / 'analyze.py')
assert spec and spec.loader
analyze = importlib.util.module_from_spec(spec)
spec.loader.exec_module(analyze)


ids = itertools.count()


NEW_FIELDS = (
    'no_fault_control',
    'relapsed',
    'paged',
    'nodes_written_outside_faults',
    'control_passed',
    'attempt',
    'prevented',
)


def summary(experiment='x', treatment='t', recovered=True, ttr=10.0, legacy=False, **extra):
    """A fault episode's summary, as the scorer writes it now; *legacy*: from before the new fields."""
    timing = {'time_from_fault_to_deadline': 60.0}
    if recovered:
        timing |= {'time_from_fault_to_verified': ttr, 'time_to_verified': ttr}
    s = {
        'id': f'e{next(ids)}',
        'experiment': experiment,
        'scenario': 's',
        'treatment': treatment,
        'model': 'm',
        'valid': True,
        'faults': [{'fault': 'f'}],
        'recovered': recovered,
        'timing': timing,
        'no_fault_control': False,
        'relapsed': False,
        'paged': True,
        'nodes_written_outside_faults': [],
        'attempt': 1,
        'prevented': False,
        **extra,
    }
    if legacy:
        del s['timing']['time_from_fault_to_deadline']
        for field in NEW_FIELDS:
            s.pop(field, None)
    return s


def write(root, *summaries):
    for i, s in enumerate(summaries):
        folder = root / str(s['experiment']) / f'{s["id"]}-{i}'
        folder.mkdir(parents=True)
        (folder / 'summary.json').write_text(json.dumps(s))


def test_a_bad_event_before_the_last_line_is_an_error(tmp_path):
    path = tmp_path / 'events.jsonl'
    path.write_text('{"cut\n{"also cut')
    with pytest.raises(ValueError, match=r'events\.jsonl:1'):
        read_events(path)


def test_report_counts_sibling_experiments_that_share_an_episode_id(tmp_path):
    for experiment_name in ('study-a', 'study-b', 'study-b'):
        directory = tmp_path / experiment_name / str(len(list(tmp_path.rglob('summary.json')))) / 'e1'
        directory.mkdir(parents=True)
        (directory / 'summary.json').write_text(json.dumps({'id': 'e1', 'experiment': experiment_name}))
    assert sorted(s['experiment'] for s in reporting.load(tmp_path)) == ['study-a', 'study-b']


def test_two_experiments_get_their_own_rows_by_default():
    rows = reporting.table([summary('study-a'), summary('study-b'), summary('study-b')])
    assert [(r['experiment'], r['episodes']) for r in rows] == [('study-a', 1), ('study-b', 2)]


def test_episodes_outside_the_current_plan_are_left_out(tmp_path):
    current, old, other = summary(), summary(), summary('other')
    write(tmp_path, current, old, other)
    record = {'experiment': {'name': 'x'}, 'planned': [current['id']]}
    (tmp_path / 'x' / 'experiment.json').write_text(json.dumps(record))
    inside, outside = reporting.load_planned(tmp_path)
    assert sorted(s['id'] for s in inside) == sorted([current['id'], other['id']])
    assert [s['id'] for s in outside] == [old['id']]
    result = CliRunner().invoke(app, ['report', str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "left out 1 episode not in their experiment's current plan" in result.output


def test_rows_can_be_grouped_by_how_episodes_stopped():
    rows = reporting.table(
        [summary(stop_reason='deadline'), summary(stop_reason='call_budget_exhausted')], ('stop_reason',)
    )
    assert [r['stop_reason'] for r in rows] == ['call_budget_exhausted', 'deadline']


def test_an_unknown_grouping_key_is_an_error_that_lists_the_keys(tmp_path):
    with pytest.raises(ValueError, match='unknown grouping key modle; valid keys: experiment, scenario'):
        reporting.table([summary()], ('modle',))
    result = CliRunner(env={'NO_COLOR': '1'}).invoke(app, ['report', str(tmp_path), '--by', 'modle'])
    assert result.exit_code == 2 and 'valid keys' in result.output


def test_the_time_to_compare_by_counts_unrecovered_episodes_as_not_recovered_by_the_deadline():
    fast_few = [summary(treatment='fast-few', ttr=t) for t in (20.0, 25.0)]
    fast_few += [summary(treatment='fast-few', recovered=False, ttr=i) for i in range(4)]  # fewer than half recovered
    steady = [summary(treatment='steady', ttr=40.0, n=i) for i in range(6)]
    rows = {r['treatment']: r for r in reporting.table(fast_few + steady)}
    assert (rows['fast-few']['median_ttr_s'], rows['steady']['median_ttr_s']) == (reporting.NOT_BY_DEADLINE, 40.0)
    assert rows['fast-few']['median_verified_from_fault_s'] == 22.5  # the recovered-only median, kept beside it
    # Kaplan-Meier with the midpoint rule: half recovered is undefined, never ahead of all recovered
    half = [summary(ttr=10.0), summary(recovered=False)]
    assert reporting.table(half)[0]['median_ttr_s'] == reporting.NOT_BY_DEADLINE
    assert reporting.table([summary(ttr=30.0), summary(ttr=40.0)])[0]['median_ttr_s'] == 35.0


def test_the_kaplan_meier_median_censors_at_each_deadline_and_compares_with_a_tolerance():
    assert reporting.km_median([50.0], [5.0, 10.0]) == 50.0  # censored early: still at risk until then
    assert reporting.km_median([20.0, 25.0], [60.0] * 4) is None  # 4 of 6 never recovered
    # 12 recoveries and 12 censored later: S is one half (not 0.5000000001) after 12, with no next recovery
    assert reporting.km_median([float(t) for t in range(1, 13)], [60.0] * 12) is None
    assert reporting.km_median([float(t) for t in range(1, 13)], [60.0] * 11) == 12.0
    assert reporting.km_median([10.0, 20.0, 30.0], [60.0]) == 25.0  # one half from 20 to 30: the midpoint
    assert reporting.km_median([30.0, 40.0], []) == 35.0
    assert reporting.km_median([10.0], [60.0]) is None
    assert reporting.km_median([], [60.0]) is None


def test_legacy_summaries_show_unknown_counts_and_keep_their_per_workload_times():
    legacy = summary(legacy=True, recovered=False)
    old_time = {'web': {'injection_to_recovery_seconds': 12.0, 'agent_start_to_recovery_seconds': 11.0}}
    recovered = {**summary(legacy=True), 'timing': {}, 'recovery': old_time}
    (row,) = reporting.table([legacy, recovered])
    assert (row['relapsed'], row['not_paged'], row['wrote_outside_faults'], row['prevented']) == ('?',) * 4
    assert (row['median_verified_from_fault_s'], row['median_verified_from_agent_start_s']) == (12.0, 11.0)
    assert row['median_ttr_s'] == '?'  # the unrecovered one has no deadline: unknown until a rescore
    control = {**summary(legacy=True, recovered=None), 'faults': []}
    assert reporting.table([control])[0]['controls_passed'] == '?/1'
    groups = analyze.groups([legacy, recovered])
    assert (groups[0]['relapsed'], groups[0]['not_paged'], groups[0]['retried']) == (None, None, None)
    assert groups[0]['ttr_median_s'] is None
    assert reporting.stale_note([legacy, summary()]).startswith('1 summaries predate the current scoring')
    assert reporting.stale_note([{**summary(), 'no_fault_control': False}]) is None
    assert reporting.stale_note([{k: v for k, v in summary().items() if k != 'prevented'}])  # scored before it


def test_controls_relapses_paging_budget_stops_providers_and_side_effects_have_columns():
    control = {**summary(recovered=None), 'faults': [], 'no_fault_control': True, 'control_passed': True}
    control['timing'] = {}
    rows = reporting.table(
        [
            summary(recovered=False, relapsed=True, stop_reason='call_budget_exhausted', providers={'A': 3}),
            summary(recovered=False, paged=False, stop_reason='token_budget_exhausted', providers={'B': 1}),
            summary(nodes_written_outside_faults=['s9'], providers={'A': 2}),
            control,
            {**control, 'id': 'c2', 'control_passed': False, 'nodes_written_outside_faults': ['s1'], 'paged': False},
        ]
    )
    (row,) = rows
    assert (row['recovered'], row['recovery_rate'], row['median_verified_from_fault_s']) == (1, 0.333, 10.0)
    assert (row['relapsed'], row['not_paged'], row['controls_passed']) == (1, 2, '1/2')  # a control woke no one
    assert (row['call_budget_stops'], row['token_budget_stops'], row['providers']) == (1, 1, 2)
    assert row['wrote_outside_faults'] == 2


def test_a_folder_that_mixes_a_control_with_a_fault_episode_rescored(tmp_path):
    def episode(name, faults, healthy):
        plan = {
            'experiment': 'x',
            'scenario': {'name': name, 'faults': [{}] * len(faults)},
            'treatment': {'name': 'native'},
        }
        events = [
            make('episode.started', 'runner', {'plan': plan}, t=0.0),
            make('agents.started', 'runner', {'agent_start_at': 0.0, 'deadline_at': 60.0}, t=0.0),
            *(make('fault.injected', 'runner', f, t=1.0) for f in faults),
            *(
                make(
                    'workload.sample',
                    'w',
                    {'workload': 'web', 'started_at': t - 0.1, 'completed_at': t, 'success': healthy(t)},
                    t=t,
                )
                for t in range(2, 59, 2)
            ),
            make('episode.finished', 'runner', {'completed': True, 'cleanup_passed': True}, t=60.0),
        ]
        sink = JsonlSink(tmp_path / 'x' / name / 'events.jsonl')
        for e in events:
            sink.write(e.model_copy(update={'episode': name}))
        sink.close()

    episode('false-alarm', [], lambda t: True)
    episode('relapse', [{'fault': 'f', 'class': 'link', 'owner': 'a', 'targets': ['s1']}], lambda t: t <= 20)
    assert experiment.rescore(tmp_path) == 2
    (row,) = reporting.table(reporting.load(tmp_path), ('treatment',))
    assert (row['valid'], row['recovered'], row['recovery_rate'], row['relapsed']) == (2, 0, 0.0, 1)
    assert (row['controls_passed'], row['median_verified_from_agent_start_s']) == ('1/1', None)


def test_the_analysis_gives_known_intervals_censored_times_and_a_paired_test(tmp_path, capsys):
    a = [summary(treatment='a', ttr=t, repeat=i) for i, t in enumerate((10.0, 20.0, 30.0))]
    a += [summary(treatment='a', recovered=False, repeat=3)]
    b = [summary(treatment='b', recovered=i == 0, ttr=5.0, repeat=i) for i in range(4)]
    invalid = {**summary(treatment='b', repeat=9), 'valid': False, 'validity': ['model_error']}
    invalid['stop_reason'] = 'model_error'
    rows = {r['treatment']: r for r in analyze.groups([*a, *b, invalid])}
    assert (rows['a']['recovery_rate_low'], rows['a']['recovery_rate_high']) == (0.301, 0.954)  # Wilson, 3 of 4
    assert rows['a']['ttr_median_s'] == 25.0  # Kaplan-Meier: one half from 20 to 30, the midpoint
    assert rows['b']['ttr_median_s'] is None  # 1 of 4 recovered: not by the deadline
    assert (rows['b']['invalid'], rows['b']['invalid_reasons']) == (1, {'model_error': 1})
    assert rows['b']['stop_reasons'] == {'None': 4, 'model_error': 1}  # invalid episodes' stops count too
    pair = analyze.paired([*a, *b], 'a', 'b')
    assert (pair['pairs'], pair['only_a_recovered'], pair['only_b_recovered'], pair['mcnemar_p']) == (4, 2, 0, 0.5)
    write(tmp_path, *a, *b)
    outputs = {}
    for fmt in ('csv', 'json'):
        assert analyze.main([str(tmp_path), '--format', fmt, '--compare', 'a', 'b']) == 0
        outputs[fmt] = capsys.readouterr().out
    assert outputs['csv'].splitlines()[0].startswith('experiment,scenario,treatment,model,episodes')
    assert len(outputs['csv'].splitlines()) == 3  # a header and a row per treatment
    assert json.loads(outputs['json'])['paired'][0]['pairs'] == 4


def test_the_analysis_matches_the_report_and_leaves_undefined_bounds_empty():
    cases = [
        [summary(ttr=10.0), summary(recovered=False)],
        [summary(recovered=False, timing={'time_from_fault_to_deadline': c}) for c in (5.0, 10.0)]
        + [summary(ttr=50.0)],
        [summary(ttr=float(t)) for t in range(1, 13)] + [summary(recovered=False) for _ in range(12)],
    ]
    for case in cases:
        (row,) = reporting.table(case)
        (group,) = analyze.groups(case)
        undefined = row['median_ttr_s'] == reporting.NOT_BY_DEADLINE
        assert group['ttr_median_s'] == (None if undefined else row['median_ttr_s']), case
    assert [analyze.groups(c)[0]['ttr_median_s'] for c in cases] == [None, 50.0, None]
    control = {**summary(recovered=None), 'faults': [], 'no_fault_control': True, 'control_passed': True}
    mixed = [{**control, 'cost_usd': 1.0}, {**control, 'id': 'c2', 'paged': False, 'cost_usd': None}]
    ((row,), (group,)) = reporting.table(mixed), analyze.groups(mixed)
    assert (row['not_paged'], row['cost_usd']) == (group['not_paged'], group['cost_usd']) == (1, None)
    single = analyze.groups([summary(ttr=10.0)])[0]
    assert (single['ttr_median_s'], single['ttr_low_s'], single['ttr_high_s']) == (10.0, None, None)


def test_the_time_interval_is_from_order_statistics_and_empty_below_six_episodes():
    three = analyze.groups([summary(ttr=t) for t in (10.0, 20.0, 30.0)])[0]
    assert (three['ttr_median_s'], three['ttr_low_s'], three['ttr_high_s']) == (20.0, None, None)
    six = analyze.groups([summary(ttr=10.0 * t) for t in range(1, 7)])[0]  # P(Bin(6, 1/2) = 0) = 1/64 <= 2.5%
    assert (six['ttr_median_s'], six['ttr_low_s'], six['ttr_high_s']) == (35.0, 10.0, 60.0)
    late = {'time_from_fault_to_deadline': 100.0}
    nine = analyze.groups([summary(ttr=10.0 * t) for t in range(1, 8)] + [summary(recovered=False, timing=late)] * 2)[0]
    assert (nine['ttr_low_s'], nine['ttr_high_s']) == (20.0, None)  # x(2), and x(8) is past the deadline
    early = [summary(ttr=10.0 * t) for t in range(1, 7)] + [
        summary(recovered=False, timing={'time_from_fault_to_deadline': 5.0})
    ]
    assert analyze.groups(early)[0]['ttr_low_s'] is None  # censored before a recovery: no order-statistic interval


def test_pairs_with_one_match_key_twice_are_an_error_and_no_pairs_have_no_p_value(capsys, tmp_path):
    a = [summary(treatment='a', repeat=0), summary(treatment='a', repeat=0, recovered=False)]  # two config versions
    b = [summary(treatment='b', repeat=0)]
    with pytest.raises(ValueError, match=r'a: several episodes for one match .*x/s/m/0: e\d+, e\d+'):
        analyze.paired([*a, *b], 'a', 'b')
    none = analyze.paired([summary(treatment='a', repeat=0), summary(treatment='b', repeat=1)], 'a', 'b')
    assert (none['pairs'], none['mcnemar_p']) == (0, None)
    ties = analyze.paired([summary(treatment='a', repeat=0), summary(treatment='b', repeat=0)], 'a', 'b')
    assert (ties['pairs'], ties['mcnemar_p']) == (1, 1.0)
    some = [summary(treatment='a', repeat=r) for r in (0, 1, 2)] + [summary(treatment='b', repeat=0)]
    assert (lambda p: (p['unmatched_a'], p['unmatched_b']))(analyze.paired(some, 'a', 'b')) == (2, 0)
    with pytest.raises(ValueError, match='no episodes of treatment natve; treatments: a, b'):
        analyze.paired(some, 'a', 'natve')
    write(tmp_path, *a, *b)
    with pytest.raises(SystemExit) as stop:
        analyze.main([str(tmp_path)])
    assert stop.value.code == 1 and 'several episodes for one match' in capsys.readouterr().err


def test_the_cost_column_is_unknown_rather_than_a_partial_sum():
    (row,) = reporting.table([summary(cost_usd=1.0), {**summary(cost_usd=0.5), 'id': 'e2'}])
    assert row['cost_usd'] == 1.5
    (row,) = reporting.table([summary(cost_usd=1.0), {**summary(cost_usd=None), 'id': 'e2'}])
    assert row['cost_usd'] is None  # an episode run before its entry had prices


def test_prevented_episodes_are_left_out_of_the_recovery_rate_and_the_median_and_counted():
    prevented = summary(recovered=False, prevented=True)
    (row,) = reporting.table([summary(ttr=20.0), summary(recovered=False), prevented])
    assert (row['recovery_rate'], row['prevented'], row['median_ttr_s']) == (0.5, 1, reporting.NOT_BY_DEADLINE)
    assert reporting.table([summary(ttr=20.0), prevented])[0]['median_ttr_s'] == 20.0
    (group,) = analyze.groups([summary(ttr=20.0), summary(recovered=False), prevented])
    assert (group['scored'], group['recovery_rate'], group['prevented']) == (2, 0.5, 1)  # as nasma report
