"""Detectors, sensors, and alert-triggered episodes on the simulator."""

import json

import pytest

from nasma.agents import monitors as detectors
from nasma.agents.monitors import create
from nasma.environment.sensors import create as sensor
from nasma.runner.config import Paths
from nasma.telemetry.series import Metric

from ..conftest import CONFIGS
from .test_episodes import experiment_for, run_in  # noqa: F401  (fixture)


def readings(name, values, **labels):
    return [[Metric(name=name, value=v, labels=labels, t=i)] for i, v in enumerate(values)]


def test_threshold_rules_need_consecutive_breaches():
    d = create({'kind': 'threshold', 'rules': [{'metric': 'probe_ok', 'below': 1, 'for': 2}]})
    alerts = [d.observe(r) for r in readings('probe_ok', [1, 0, 1, 0, 0])]
    assert [a is not None for a in alerts] == [False, False, False, False, True]
    assert 'probe_ok' in alerts[-1].text


def test_a_detector_is_quiet_only_when_nothing_is_on_its_way_to_an_alert():
    d = create({'kind': 'threshold', 'rules': [{'metric': 'probe_ok', 'below': 1, 'for': 2}]})
    quiet = []
    for r in readings('probe_ok', [1, 0, 0, 1]):
        d.observe(r)
        quiet.append(d.quiet())
    assert quiet == [True, False, False, True]  # one failed probe is not an alert yet, but not normal either


def test_a_monitor_reads_normal_only_when_every_sensor_is_current_and_normal():
    from nasma.runner.monitoring import Health

    h = Health(sensors=2)
    h.readings[0] = (5.0, True)
    assert not h.normal_since(0)  # one sensor has not read yet
    h.readings[1] = (6.0, False)  # its read failed, or its reading was not normal
    assert not h.normal_since(0)
    h.readings[1] = (7.0, True)
    assert h.normal_since(5.0) and not h.normal_since(6.0)  # sensor 0 has not read since the change at 6


def test_zscore_learns_normal_and_catches_a_drop_to_zero():
    d = create({'kind': 'zscore', 'warmup': 5, 'for': 2})
    alerts = [d.observe(r) for r in readings('tx_pps', [100, 104, 98, 101, 99, 102, 0, 0], switch='f1', port='3')]
    assert alerts[:7] == [None] * 7 and alerts[7] is not None and 'usually' in alerts[7].text


async def test_sensors_read_only_their_organization(sim):
    view = sim.org_view('access', kind='monitor')
    metrics = await sensor('port_counters', {}).read(view, 0)
    assert {m.labels['switch'] for m in metrics} == {'a1'}
    ok = await sensor('probe', {'url': 'http://172.16.250.20/'}).read(view, 0)
    assert ok[0].name == 'probe_ok' and ok[0].value == 1 and ok[0].labels['host'] == 'amon'


async def test_a_ping_probe_with_several_echoes_measures_loss(sim):
    view = sim.org_view('access', kind='monitor')
    metrics = await sensor('probe', {'destination': '172.16.250.20', 'count': 10}).read(view, 0)
    assert {m.name: m.value for m in metrics}['probe_loss_pct'] == 0.0
    http = await sensor('probe', {'url': 'http://172.16.250.20/'}).read(view, 0)
    assert 'probe_loss_pct' not in {m.name for m in http}


@pytest.mark.parametrize(
    ('params', 'error'),
    [
        ({'url': 'http://172.16.250.20/', 'count': 10}, 'count is for a ping'),
        ({'destination': '172.16.250.20', 'count': 11}, 'count'),
        ({'destination': '172.16.250.20', 'cuont': 3}, 'cuont\n  Extra inputs'),
    ],
)
def test_a_probe_with_a_wrong_parameter_is_refused(params, error):
    with pytest.raises(ValueError, match=error):
        sensor('probe', params)


class Broken(detectors.Detector):
    kind = 'broken'

    def observe(self, metrics):
        raise RuntimeError('detector bug')


def test_a_monitor_that_crashes_makes_the_episode_invalid(run_in, monkeypatch):  # noqa: F811
    monkeypatch.setitem(detectors.KINDS, 'broken', Broken)
    monitor = {'org': 'fabric', 'sensors': [{'kind': 'port_counters'}], 'detector': {'kind': 'broken'}}
    (r,) = run_in(experiment_for(['fabric-blackhole-alert'], monitors=[monitor])).values()
    assert not r['valid'] and r['validity'] == ['monitor_error'] and r['stop_reason'] == 'monitor_error'


@pytest.mark.parametrize('treatment', ['native', 'independent', 'a2a'])  # one episode each, run in parallel
def test_monitoring_catches_the_fault_and_wakes_the_right_agents(run_in, treatment):  # noqa: F811
    (r,) = run_in(experiment_for(['fabric-blackhole-alert'], [treatment])).values()
    assert r['valid'] and r['recovered'], r['error']
    d = r['detection']
    assert d['alerts'] >= 1 and d['false_alerts'] == 0 and d['time_to_detect'] < 10, d
    # Without a channel only the owner's own alert can lead to the repair. With one, another
    # organization's alert may get the fault repaired before the owner's monitor fires.
    assert d['alerted_owner'] or treatment != 'independent'


def test_alert_episodes_wait_for_an_alert():
    # Planned with an alert trigger and a monitor; nothing else (ids are deterministic too).
    from nasma.runner.config import plan

    (episode,) = plan(experiment_for(['false-alarm-monitored']), Paths(CONFIGS))
    assert [t.kind for t in episode.scenario.triggers] == ['alert'] and episode.scenario.monitors[0].org == 'access'


def _events(tmp_path, summary):
    path = tmp_path / 'runs' / 'test' / summary['id'] / 'events.jsonl'
    return [json.loads(line) for line in path.read_text().splitlines()]


def _first(events, event_kind, **match):
    return next(
        e for e in events if e['type'] == f'nasma.{event_kind}' and all(e['data'].get(k) == v for k, v in match.items())
    )


def test_agents_are_on_call_before_the_fault_and_wake_on_its_alert(run_in, tmp_path):  # noqa: F811
    r = run_in(experiment_for(['fabric-blackhole-alert'], ['a2a']))[('fabric-blackhole-alert', 'a2a')]
    assert r['valid'] and r['recovered'], r['error']
    events = _events(tmp_path, r)
    started, injected = _first(events, 'agents.started'), _first(events, 'fault.injected')
    raised, delivered = _first(events, 'alert'), _first(events, 'trigger', kind='alert')
    assert started['t'] < injected['t'] <= raised['t'] <= delivered['t']
    assert delivered['t'] - raised['t'] < 0.5  # handed over as it fires, not after the break check
    turn = next(e for e in events if e['type'] == 'nasma.agent.turn' and e['source'] == delivered['data']['to'])
    assert turn['t'] >= delivered['t']  # the alerted agent works only once its alert arrives
    timing = r['timing']
    assert 0 <= timing['time_from_fault_to_restore'] < timing['time_to_restore']


def test_a_ticket_reaches_agents_already_on_call_once_the_break_is_seen(run_in, tmp_path):  # noqa: F811
    r = run_in(experiment_for(['uplink-and-acl'], ['a2a']))[('uplink-and-acl', 'a2a')]
    assert r['valid'] and r['recovered'], r['error']
    events = _events(tmp_path, r)
    started, injected = _first(events, 'agents.started'), _first(events, 'fault.injected')
    broken, ticket = _first(events, 'workload.broken'), _first(events, 'trigger', kind='ticket')
    assert started['t'] < injected['t'] <= broken['t'] <= ticket['t']
    assert ticket['data']['to'] == r['ticket_org'] and ticket['data']['text'].startswith('Ticket')
    first_turn = min(e['t'] for e in events if e['type'] == 'nasma.agent.turn')
    assert first_turn >= ticket['t']  # nobody works before the ticket
    assert all(started['data']['briefs'][o] for o in started['data']['agents'])


def test_an_episode_ends_once_the_incident_is_over_not_after_the_quiet_window(run_in, tmp_path):  # noqa: F811
    r = run_in(experiment_for(['fabric-blackhole-alert'], ['a2a']))[('fabric-blackhole-alert', 'a2a')]
    assert r['valid'] and r['recovered'], r['error']
    events = _events(tmp_path, r)
    resolved, stop = _first(events, 'episode.resolved'), _first(events, 'budget.stop')
    last_alert = max(e['t'] for e in events if e['type'] == 'nasma.alert')
    assert resolved['data']['during'] == 'act' and r['resolved_at'] == resolved['t']
    assert stop['t'] < last_alert + 120 * 0.05  # the alert trigger's quiet window, at the tests' pace
    assert r['timing']['time_to_verified'] <= resolved['t'] - r['agent_start_at']  # recovery came first


def test_a_ticket_episode_skips_the_rest_of_its_tail_once_recovery_is_confirmed(run_in, tmp_path):  # noqa: F811
    r = run_in(experiment_for(['web-acl-control'], ['native']))[('web-acl-control', 'native')]
    assert r['valid'] and r['recovered'], r['error']
    events = _events(tmp_path, r)
    stop, measure = _first(events, 'budget.stop'), _first(events, 'episode.phase', phase='measure')
    assert r['resolved_at'] is not None and measure['t'] - stop['t'] < 14 * 0.05  # the tail, at the tests' pace


@pytest.mark.parametrize(
    ('spec', 'error'),
    [
        ({'kind': 'threshold', 'rules': [{'metirc': 'probe_ok', 'below': 1}]}, 'metirc: Extra inputs'),
        ({'kind': 'threshold', 'rules': [{'metric': 'probe_ok'}]}, 'give it a bound'),
        ({'kind': 'threshold', 'rules': [{'metric': 'probe_ok', 'below': 1, 'for': 0}]}, 'for'),
        ({'kind': 'zscore', 'treshold': 2}, 'treshold: Extra inputs'),
        ({'kind': 'zscore', 'direction': 'up'}, 'direction'),
    ],
)
def test_a_detector_with_a_wrong_parameter_fails_when_it_is_built(spec, error):
    with pytest.raises(ValueError, match=error):
        create(spec)


def test_a_misspelled_detector_parameter_fails_when_planning():
    from nasma.runner.config import plan

    monitor = {'org': 'access', 'sensors': [{'kind': 'probe', 'url': 'http://${service_ip}/'}]}
    exp = experiment_for(
        ['client-prefix-acl'], monitors=[{**monitor, 'detector': {'kind': 'threshold', 'rules': [{'metirc': 'x'}]}}]
    )
    with pytest.raises(ValueError, match='monitor access: threshold detector'):
        plan(exp, Paths(CONFIGS))


def test_a_rule_with_both_bounds_names_the_one_the_reading_broke():
    d = create({'kind': 'threshold', 'rules': [{'metric': 'probe_latency_s', 'below': 0, 'above': 1.5}]})
    assert (
        d.observe([Metric(name='probe_latency_s', value=3.2)]).text
        == 'probe_latency_s is 3.2, above 1.5 for 1 readings'
    )
    assert d.observe([Metric(name='probe_latency_s', value=-1)]).text == 'probe_latency_s is -1, below 0 for 1 readings'


def test_a_zscore_alert_names_each_series_once():
    d = create({'kind': 'zscore', 'warmup': 5, 'for': 2})
    alerts = [a for r in readings('tx_pps', [100, 104, 98, 101, 99, 102, 0, 0], switch='f1') if (a := d.observe(r))]
    assert [a.about for a in alerts] == [[alerts[0].evidence[0]['series']]]


def test_zscore_catches_a_rise_in_a_metric_far_below_one_once_its_floor_is_lowered():
    latency = [0.002] * 20 + [3.0] * 3
    default = create({'kind': 'zscore', 'metrics': ['probe_latency_s'], 'direction': 'rise'})
    assert not any(default.observe(r) for r in readings('probe_latency_s', latency))  # the floor of 1.0 hides it
    low = create({'kind': 'zscore', 'metrics': ['probe_latency_s'], 'direction': 'rise', 'floor': 0.001})
    alerts = [a for r in readings('probe_latency_s', latency) if (a := low.observe(r))]
    assert alerts and 'is 3.0, usually 0.002' in alerts[0].text


def test_a_shipped_threshold_rule_alerts_with_the_same_text_and_evidence_as_before():
    rule = {'metric': 'probe_ok', 'below': 1, 'for': 2}
    d = create({'kind': 'threshold', 'rules': [rule]})
    alert = next(a for r in readings('probe_ok', [0, 0]) if (a := d.observe(r)))
    assert alert.text == 'probe_ok is 0, below 1 for 2 readings' and alert.evidence[0]['rule'] == rule
    assert create({'kind': 'threshold', 'rules': None}).rules == [rule]  # null: the default rule
