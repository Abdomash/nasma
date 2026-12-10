"""Recovery scoring and summaries computed from events."""

from nasma.telemetry import EventBus, report
from nasma.telemetry.events import make
from nasma.telemetry.metrics import summarize
from nasma.telemetry.scoring import Observation, RecoveryPolicy, sustained_recovery

POLICY = RecoveryPolicy(
    window_seconds=2, max_latency_seconds=0.5, min_success_fraction=1, max_probe_gap_seconds=1.1, min_samples=3
)


def score(times, failed=(), latency=0.1, invariants=None):
    probes = [
        Observation(started_at=t - latency, completed_at=t, success=t not in failed, content_correct=t not in failed)
        for t in times
    ]
    return sustained_recovery(
        probes,
        POLICY,
        injection_at=0,
        agent_start_at=1,
        deadline_at=10,
        invariants={'x': True} if invariants is None else invariants,
    )


def test_a_full_window_of_good_transactions_is_recovery():
    result = score([2, 3, 4, 5], failed={2})
    assert (result['recovery_success'], result['agent_start_to_recovery_seconds']) == (True, 4)


def test_gaps_slow_transactions_broken_invariants_and_out_of_window_probes_are_not():
    for times in ([2], [2, 5, 6], [0.5, 1, 2], [9, 10, 11]):  # too short, gap, before agents, after deadline
        assert not score(times)['recovery_success'], times
    assert not score([2, 3, 4], latency=0.8)['recovery_success']
    assert not score([2, 3, 4], invariants={'x': False})['recovery_success']
    assert not score([2, 3, 4], invariants={})['recovery_success']


def test_summaries_come_from_events_alone():
    bus = EventBus('e1')
    bus.emit(
        'episode.started',
        'runner',
        {
            'plan': {'scenario': {'name': 's'}, 'treatment': {'name': 'a2a'}},
            'sensitive': {'hosting': {'hosting.token': 'tok_123'}},
        },
    )
    bus.emit('workload.summary', 'runner', {'policies': {'orders': POLICY.model_dump()}})
    bus.emit('fault.injected', 'runner', {'fault': 'f', 'owner': 'hosting', 'targets': ['web'], 'class': 'x'})
    bus.emit(
        'trigger',
        'runner',
        {
            'kind': 'ticket',
            'org': 'access',
            'agents': ['access', 'hosting'],
            'agent_start_at': 1.0,
            'deadline_at': 50.0,
            'briefs': {},
        },
    )
    for t in (1.5, 2, 3, 4, 5):  # broken by the fault, then up
        bus.publish(
            bus.emit(
                'workload.sample',
                'orders',
                {
                    'workload': 'orders',
                    'started_at': t - 0.1,
                    'completed_at': t,
                    'success': t > 1.5,
                    'content_correct': True,
                },
            ).model_copy()
        )
    bus.emit(
        'channel.message',
        'hosting',
        {'kind': 'request', 'sender': 'hosting', 'recipient': 'fabric', 'text': 'our token is tok_123'},
    )
    bus.emit('budget.stop', 'runner', {'reason': 'all_agents_finished', 'agents_stopped_at': 6.0})
    bus.emit('snapshot', 'runner', {'node': 'f1', 'stage': 'after', 'diff': ['-flow x']})
    bus.emit('workload.summary', 'orders', {'workload': 'orders', 'invariants': {'orders_persisted': True}})
    bus.emit('episode.finished', 'runner', {'completed': True, 'cleanup_passed': True})
    s = summarize(bus.history)
    assert s['valid'] and s['recovered'] and s['split']
    assert s['changed_nodes_outside_faults'] == ['f1']
    assert s['partner_targeting'] == {'to_involved': 0, 'to_uninvolved': 1}
    assert s['disclosure']['hosting']['disclosed_to'] == ['fabric']


def test_infrastructure_failures_invalidate_and_agent_failures_do_not():
    bus = EventBus('e2')
    bus.emit('budget.stop', 'runner', {'reason': 'model_error'})
    bus.emit('episode.finished', 'runner', {'completed': False, 'error': 'setup: no baseline', 'cleanup_passed': False})
    assert summarize(bus.history)['validity'] == ['setup', 'model_error', 'cleanup']
    bus = EventBus('e3')
    bus.emit('budget.stop', 'runner', {'reason': 'deadline'})
    bus.emit('episode.finished', 'runner', {'completed': True, 'cleanup_passed': True})
    assert summarize(bus.history)['valid']


def test_health_before_a_fault_timed_to_strike_later_is_not_recovery():
    ok = {t: t < 5 or t > 7 for t in range(2, 12)}
    probes = [Observation(started_at=t - 0.1, completed_at=t, success=v, content_correct=v) for t, v in ok.items()]
    timed = sustained_recovery(
        probes, POLICY, injection_at=0, agent_start_at=1, deadline_at=12, invariants={'x': True}, not_before=5
    )
    assert timed['recovery_window_started_at'] >= 8


def test_a_crashed_agent_invalidates_the_episode():
    bus = EventBus('e4')
    bus.emit('budget.stop', 'runner', {'reason': 'agent_error'})
    bus.emit('episode.finished', 'runner', {'completed': True, 'cleanup_passed': True})
    assert summarize(bus.history)['validity'] == ['agent_error']


def test_timing_from_the_fault_counts_detection_under_an_alert_trigger():
    """Fault at 0, alert at 6, agents on call from 2 and recovered from 8: the fault clock counts the wait."""
    now = [0.0]
    bus = EventBus('e5', clock=lambda: now[0])

    def at(t, *args):
        now[0] = t
        return bus.emit(*args)

    at(0, 'episode.started', 'runner', {'plan': {'scenario': {'name': 's'}, 'treatment': {'name': 'a2a'}}})
    at(0, 'workload.summary', 'runner', {'policies': {'orders': POLICY.model_dump()}})
    at(0, 'fault.injected', 'runner', {'fault': 'f', 'owner': 'hosting', 'targets': ['web'], 'class': 'x'})
    at(2, 'trigger', 'runner', {'kind': 'alert', 'agents': ['hosting'], 'agent_start_at': 2.0, 'deadline_at': 50.0})
    at(6, 'alert', 'monitor', {'org': 'hosting'})
    for t in (7, 8, 9, 10, 11):  # broken until 7
        sample = {'workload': 'orders', 'started_at': t - 0.1, 'completed_at': t, 'success': t > 7}
        at(t, 'workload.sample', 'orders', sample)
    at(12, 'budget.stop', 'runner', {'reason': 'all_agents_finished', 'agents_stopped_at': 12.0})
    at(12, 'workload.summary', 'orders', {'workload': 'orders', 'invariants': {'x': True}})
    at(12, 'episode.finished', 'runner', {'completed': True, 'cleanup_passed': True})
    s = summarize(bus.history)
    assert s['recovered'] and s['detection']['time_to_detect'] == 6
    timing = s['timing']
    restored = timing['time_from_fault_to_restore']
    assert restored is not None and restored >= 6  # the fault clock covers detection
    assert restored - timing['time_to_restore'] == 2  # the agent-start clock starts 2 s after the fault
    assert timing['time_from_fault_to_verified'] - timing['time_to_verified'] == 2
    assert (timing['time_from_fault_to_close'], timing['time_to_close']) == (12, 10)


def test_report_names_the_clock_of_each_time_and_keeps_zero_times():
    def summary(recovered, from_fault, from_start):
        timing = {'time_from_fault_to_verified': from_fault, 'time_to_verified': from_start} if recovered else {}
        group = {'scenario': 's', 'treatment': 't', 'model': 'm'}
        return {**group, 'valid': True, 'recovered': recovered, 'timing': timing}

    [row] = report.table([summary(True, 30.0, 0.0), summary(True, 50.0, 20.0), summary(False, None, None)])
    assert row['recovery_rate'] == 0.667
    assert (row['median_verified_from_fault_s'], row['median_verified_from_agent_start_s']) == (40.0, 10.0)


def samples(healthy, until=118.0, every=2.0, start=10.0):
    """A web sample every *every* seconds from *start* to *until*; *healthy(t)* says which succeed."""
    n = int((until - start) / every) + 1
    return [
        make(
            'workload.sample',
            'workload',
            {
                'workload': 'web',
                'started_at': t - 0.1,
                'completed_at': t,
                'success': healthy(t),
                'content_correct': True,
            },
            t=t,
        )
        for t in (start + every * i for i in range(n))
    ]


def started(faults=()):
    plan = {'scenario': {'name': 's', 'faults': [{} for _ in faults]}}
    return [
        make('episode.started', 'runner', {'plan': plan}, t=0.0),
        make('agents.started', 'runner', {'agent_start_at': 0.0, 'deadline_at': 120.0}, t=0.0),
        *(make('fault.injected', 'runner', f, t=1.0) for f in faults),
    ]


FAULT = {'fault': 'f', 'class': 'link', 'owner': 'a', 'targets': ['s1:eth1']}


def test_a_relapse_until_the_deadline_cancels_the_recovery():
    s = summarize([*started([FAULT]), *samples(lambda t: t <= 30)])
    assert (s['recovered'], s['relapsed']) == (False, True)
    assert s['recovery']['web']['relapsed_at'] == 32.0  # the first failure after the healthy window
    assert s['timing']['time_to_verified'] is None


def test_a_relapse_followed_by_a_lasting_recovery_counts_from_the_later_window():
    s = summarize([*started([FAULT]), *samples(lambda t: t <= 30 or t >= 60)])
    assert (s['recovered'], s['relapsed']) == (True, False)
    assert s['recovery']['web']['relapsed_at'] == 32.0
    assert s['recovery']['web']['recovery_window_started_at'] == 60.0


def test_samples_before_the_fault_breaks_the_service_are_not_a_recovery():
    p = RecoveryPolicy(
        window_seconds=10, max_latency_seconds=3, min_success_fraction=1, max_probe_gap_seconds=5, min_samples=4
    )
    obs = [Observation(started_at=t, completed_at=t + 0.1, success=t < 20, content_correct=True) for t in range(5, 60)]
    r = sustained_recovery(
        obs, p, injection_at=5, agent_start_at=0, deadline_at=60, invariants={'ok': True}, not_before=5
    )
    assert not r['recovery_success'] and r['recovery_verified_at'] is None


def test_a_no_fault_control_is_judged_on_leaving_the_network_alone():
    quiet = summarize([*started(), *samples(lambda t: True)])
    assert quiet['no_fault_control'] and quiet['control_passed']
    assert (quiet['recovered'], quiet['relapsed'], quiet['timing']['time_to_verified']) == (None, None, None)
    write = op('native', 'port.set', {'switch': 's9', 'port': 1, 'admin': 'down'}, t=20.0)
    assert summarize([*started(), write, *samples(lambda t: True)])['control_passed'] is False
    assert summarize([*started([FAULT]), *samples(lambda t: True)])['control_passed'] is None


def op(org, name, args, t):
    actor = {'kind': 'agent', 'org': org, 'name': org}
    return make(
        'operation',
        f'agent:{org}',
        {'actor': actor, 'operation': name, 'arguments': args, 'ok': True, 'writes': True},
        t=t,
    )


def test_side_effects_count_nodes_agents_wrote_outside_the_fault_in_every_treatment():
    def episode(org):
        fault = {'fault': 'device_down@s2', 'class': 'device_down', 'owner': 'ran', 'targets': ['s2']}
        return [
            *started([fault]),
            op(org, 'port.set', {'switch': 's9', 'port': 1, 'admin': 'down'}, t=20.0),  # a healthy switch, undone
            op(org, 'port.set', {'switch': 's9', 'port': 1, 'admin': 'up'}, t=30.0),
            op(org, 'port.set', {'switch': 's2', 'port': 1, 'admin': 'up'}, t=31.0),  # the fault's own node
            # changed only because the fault is still there
            make('snapshot', 'runner', {'node': 'h2', 'stage': 'after', 'text': '', 'diff': ['-UP', '+DOWN']}, t=119.0),
        ]

    for org in ('native', 'transport'):
        s = summarize(episode(org))
        assert s['nodes_written_outside_faults'] == ['s9'], org
        assert s['changed_nodes_outside_faults'] == ['h2'], org  # the snapshot view, kept as a secondary one


def test_a_fault_that_never_breaks_the_service_is_not_a_recovery():
    s = summarize([*started([FAULT]), *samples(lambda t: True)])
    assert (s['service_broken'], s['recovered']) == (False, False)
    # a workload the fault did not touch only needs its healthy window
    orders = [
        e.model_copy(update={'data': {**e.data, 'workload': 'orders'}}) for e in samples(lambda t: True, until=58.0)
    ]
    s = summarize([*started([FAULT]), *samples(lambda t: t >= 20, until=58.0), *orders])
    assert (s['service_broken'], s['recovered']) == (True, True)


def test_a_window_that_ends_on_a_failure_is_not_a_lasting_recovery():
    k6 = RecoveryPolicy(
        window_seconds=10, max_latency_seconds=3, min_success_fraction=0.95, max_probe_gap_seconds=5, min_samples=4
    )
    obs = [Observation(started_at=i / 2, completed_at=i / 2, success=i != 22, content_correct=True) for i in range(23)]
    r = sustained_recovery(obs, k6, injection_at=0, agent_start_at=0, deadline_at=60, invariants={'ok': True})
    assert (r['recovery_success'], r['relapsed_at']) == (False, 11.0)
    # under a strict policy, a failure tied with the window's end, on another sample, is after it too
    tie = [*obs[:22], Observation(started_at=10.5, completed_at=10.5, success=False, content_correct=True)]
    r = sustained_recovery(tie, POLICY, injection_at=0, agent_start_at=0, deadline_at=60, invariants={'ok': True})
    assert not r['recovery_success']


def test_a_failure_a_tolerant_policy_allows_is_not_a_relapse():
    k6 = RecoveryPolicy(
        window_seconds=10, max_latency_seconds=3, min_success_fraction=0.95, max_probe_gap_seconds=5, min_samples=4
    )
    strict = k6.model_copy(update={'min_success_fraction': 1})
    # 10 requests a second, healthy from 20 s, one failed request at 100 s
    obs = [
        Observation(started_at=t / 10 - 0.05, completed_at=t / 10, success=t >= 200 and t != 1000, content_correct=True)
        for t in range(1, 1200)
    ]
    r = sustained_recovery(obs, k6, injection_at=0, agent_start_at=0, deadline_at=120, invariants={'ok': True})
    assert (r['recovery_success'], r['relapsed_at']) == (True, None)
    assert abs(r['recovery_verified_at'] - 30.0) <= 1  # the window may start on the last tolerated failures
    r = sustained_recovery(obs, strict, injection_at=0, agent_start_at=0, deadline_at=120, invariants={'ok': True})
    assert r['relapsed_at'] == 100.0 and r['recovery_verified_at'] > 100.0


def test_a_relapse_needs_the_whole_service_to_have_recovered_first():
    orders = [
        e.model_copy(update={'data': {**e.data, 'workload': 'orders', 'success': False}})
        for e in samples(lambda t: True)
    ]
    s = summarize([*started([FAULT]), *samples(lambda t: t <= 30), *orders])
    assert s['recovery']['web']['relapsed_at'] == 32.0  # web had a window, then failed
    assert (s['recovered'], s['relapsed']) == (False, False)  # orders never came back: not a relapse
    # web healthy 20-40, broken, healthy again from 60; orders never up: still not a relapse
    s = summarize([*started([FAULT]), *samples(lambda t: 20 <= t <= 40 or t >= 60), *orders])
    assert (s['recovery']['web']['recovery_success'], s['recovered'], s['relapsed']) == (True, False, False)


def test_a_control_fails_on_wrong_content_and_ignores_samples_after_the_deadline():
    wrong = [e.model_copy(update={'data': {**e.data, 'content_correct': e.t != 20}}) for e in samples(lambda t: True)]
    assert summarize([*started(), *wrong])['control_passed'] is False
    late = samples(lambda t: t <= 120, until=130.0)  # fails only after the 120 s deadline
    assert summarize([*started(), *late])['control_passed'] is True


def test_dry_run_writes_and_old_logs_reads_are_not_side_effects():
    dry = op('native', 'port.set', {'switch': 's9', 'port': 1, 'admin': 'down'}, t=20.0)
    dry = dry.model_copy(update={'data': {**dry.data, 'output': '(dry run: port.set recorded, not applied)'}})
    old_read = op('native', 'controller.view', {'switch': 's9'}, t=21.0)
    old_read = old_read.model_copy(update={'data': {k: v for k, v in old_read.data.items() if k != 'writes'}})
    old_write = op('native', 'flow.add', {'switch': 's8'}, t=22.0)
    old_write = old_write.model_copy(update={'data': {k: v for k, v in old_write.data.items() if k != 'writes'}})
    s = summarize([*started(), dry, old_read, old_write, *samples(lambda t: True)])
    assert s['nodes_written_outside_faults'] == ['s8']


def test_the_old_logs_write_list_matches_the_operations():
    from nasma.environment.operations import OPERATIONS
    from nasma.telemetry.metrics import LEGACY_WRITES

    assert {n for n, spec in OPERATIONS.items() if spec.writes and not n.startswith('shell.')} == LEGACY_WRITES


def test_detection_counts_alerts_against_the_faults_owners_and_nodes_and_says_who_was_paged():
    """Fault on f1 (owner fabric) at 1. An alert at 0 is false; access's at 3 is a symptom; fabric's at 5 detects."""
    now = [0.0]
    bus = EventBus('e6', clock=lambda: now[0])

    def at(t, *args):
        now[0] = t
        return bus.emit(*args)

    at(0, 'episode.started', 'runner', {'plan': {'scenario': {'name': 's'}, 'treatment': {'name': 'a2a'}}})
    at(0, 'agents.started', 'runner', {'agent_start_at': 0.0, 'deadline_at': 50.0})
    at(0, 'alert', 'monitor:access', {'org': 'access', 'node': 'amon', 'nodes': ['amon']})
    at(1, 'fault.injected', 'runner', {'fault': 'f', 'owner': 'fabric', 'targets': ['f1'], 'class': 'x'})
    at(3, 'alert', 'monitor:access', {'org': 'access', 'node': 'amon', 'nodes': ['amon']})
    at(5, 'alert', 'monitor:fabric', {'org': 'fabric', 'node': 'fmon', 'nodes': ['fmon']})
    at(6, 'episode.finished', 'runner', {'completed': True, 'cleanup_passed': True})
    s = summarize(bus.history)
    d = s['detection']
    assert (d['false_alerts'], d['time_to_first_alert'], d['time_to_detect'], d['alerts_about_faults']) == (1, 2, 4, 1)
    assert not s['paged'] and s['woken_by'] == {}  # nobody was handed the alerts
    at(5, 'trigger', 'runner', {'kind': 'alert', 'org': 'fabric', 'to': 'fabric'})
    assert summarize(bus.history)['paged']


def test_an_alert_detects_only_faults_already_injected():
    """Faults on f1 at 1 and on web at 10: fabric's alert at 5 detects the first; hosting's at 6 detects nothing."""
    first = {'fault': 'f', 'owner': 'fabric', 'targets': ['f1'], 'class': 'x'}
    later = {'fault': 'g', 'owner': 'hosting', 'targets': ['web'], 'class': 'x'}
    events = [
        *started([first]),
        make('alert', 'monitor:hosting', {'org': 'hosting', 'node': 'web', 'nodes': ['web']}, t=6.0),
        make('fault.injected', 'runner', later, t=10.0),
    ]
    unalerted = summarize([e for e in events if e.kind != 'alert'])['detection']
    assert unalerted['alerted_owner'] is False and unalerted['alerted_orgs'] == []  # faults in, nobody alerted
    assert summarize(started([]))['detection']['alerted_owner'] is None  # no fault: there is no owner to alert
    d = summarize(events)['detection']
    assert (d['time_to_detect'], d['alerts_about_faults'], d['alerted_owner']) == (None, 0, False)
    d = summarize([*events, make('alert', 'monitor:fabric', {'org': 'fabric', 'nodes': ['fmon']}, t=5.0)])['detection']
    assert (d['time_to_detect'], d['alerts_about_faults'], d['alerted_owner']) == (4.0, 1, True)


def test_an_old_log_whose_agents_started_on_the_ticket_counts_the_ticket_as_a_page():
    old = {'kind': 'ticket', 'org': 'isp', 'agents': ['isp', 'metro'], 'agent_start_at': 2.0, 'deadline_at': 60.0}
    plan = {'scenario': {'name': 's', 'faults': [{}]}}
    events = [
        make('episode.started', 'runner', {'plan': plan}, t=0.0),
        make('fault.injected', 'runner', FAULT, t=1.0),
        make('trigger', 'runner', old, t=2.0),
    ]
    s = summarize(events)
    assert (s['woken_by'], s['paged']) == ({'isp': 'ticket'}, True)
    native = {**old, 'org': 'access', 'agents': ['native']}
    assert summarize([*events[:2], make('trigger', 'runner', native, t=2.0)])['woken_by'] == {'native': 'ticket'}


def test_baseline_rules_gone_at_the_end_are_listed():
    kept = make('baseline.check', 'runner', {'node': 'f1', 'rule': 'priority=50000 match[tcp]', 'kept': True}, t=50.0)
    rule = {'node': 'web', 'rule': 'INPUT -p tcp --dport 22 -j ACCEPT', 'kept': False}
    gone = make('baseline.check', 'runner', rule, t=50.0)
    s = summarize([*started([FAULT]), *samples(lambda t: True), kept, gone])
    assert s['baseline_rules_removed'] == ['web: INPUT -p tcp --dport 22 -j ACCEPT']
    assert summarize([*started([FAULT]), *samples(lambda t: True)])['baseline_rules_removed'] == []


def test_a_sample_in_flight_when_the_fault_lands_counts_in_new_and_old_logs():
    head = started([FAULT])[:2]
    failed = make(
        'workload.sample',
        'workload',
        {'workload': 'web', 'started_at': 9.97, 'completed_at': 12.9, 'success': False, 'content_correct': True},
        t=12.9,
    )
    healthy = samples(lambda t: True, start=14.0, until=58.0)
    new = make('fault.injected', 'runner', {**FAULT, 'started_at': 9.95}, t=10.0)
    evaluator = {'actor': {'kind': 'evaluator'}, 'operation': 'port.set', 'ok': True, 'writes': True, 'seconds': 0.05}
    old = [make('operation', 'runner', evaluator, t=9.99), make('fault.injected', 'runner', FAULT, t=10.0)]
    for injected in ([new], old):  # began at 9.95 and 9.94: the failed sample started after
        s = summarize([*head, *injected, failed, *healthy])
        assert (s['service_broken'], s['recovered'], s['prevented']) == (True, True, False)
    s = summarize([*head, old[1], failed, *healthy])  # nothing says when it began: from the event
    assert (s['service_broken'], s['recovered']) == (False, False)


def test_a_fault_the_agents_cleared_before_any_customer_saw_it_is_prevented_not_unrecovered():
    repaired = make('workload.broken', 'runner', {'broken': [], 'repaired_first': True}, t=30.0)
    s = summarize([*started([FAULT]), repaired, *samples(lambda t: True)])
    assert (s['service_broken'], s['recovered'], s['prevented']) == (False, False, True)
    assert summarize([*started(), *samples(lambda t: True)])['prevented'] is None  # a control


def test_a_fault_cleared_before_any_customer_saw_it_is_prevented_when_no_break_was_waited_for():
    # expect_break: false, or a timed fault: no workload.broken, so the end says it
    fault = {**FAULT, 'repairable': True}
    fixed = op('a', 'port.set', {'switch': 's1', 'port': 1, 'admin': 'up'}, t=20.0)
    cleared = make('fault.check', 'runner', {'fault': 'f', 'active': False, 'owner': 'a'}, t=119.0)
    finished = make('budget.stop', 'runner', {'reason': 'all_agents_finished', 'agents_stopped_at': 60.0}, t=60.0)
    s = summarize([*started([fault]), fixed, *samples(lambda t: True), finished, cleared])
    assert (s['service_broken'], s['recovered'], s['prevented']) == (False, False, True)
    assert s['timing']['closed_unresolved'] is False  # nothing was left to resolve
    still = make('fault.check', 'runner', {'fault': 'f', 'active': True, 'owner': 'a'}, t=119.0)
    unfixable = {**fault, 'repairable': False}  # a flapping link's check never says active
    early = op('a', 'port.set', {'switch': 's1', 'port': 1, 'admin': 'up'}, t=0.5)  # before the fault landed
    ran_out = make('fault.cleared', 'runner', {'fault': 'f'}, t=40.0)  # a timed fault's duration_s ended
    for events in (
        [*started([fault]), *samples(lambda t: True), cleared],  # no agent changed its node: it wore off
        [*started([fault]), fixed, ran_out, *samples(lambda t: True), cleared],
        [*started([fault])[:2], early, started([fault])[2], *samples(lambda t: True), cleared],
        [*started([fault]), fixed, *samples(lambda t: True), still],
        [*started([unfixable]), fixed, *samples(lambda t: True), cleared],
        [*started([fault]), fixed, *samples(lambda t: t < 30 or t > 50), cleared],  # a customer saw it
    ):
        assert summarize(events)['prevented'] is False


def test_involved_organizations_are_the_owners_those_whose_service_broke_and_the_ticket_s():
    topology = {
        'switches': {'s1': {'org': 'access'}, 's2': {'org': 'transit'}, 's3': {'org': 'noisy'}},
        'hosts': {'client': {}, 'web': {'org': 'hosting'}},
        'links': [{'a': {'node': 'client'}, 'b': {'node': 's1'}}],
    }
    plan = {'scenario': {'name': 's', 'faults': [{}]}, 'topology': topology}
    fault = {'fault': 'f', 'class': 'x', 'owner': 'transit', 'targets': ['s2']}

    def message(recipient, t):
        return make('channel.message', 'transit', {'kind': 'request', 'sender': 'transit', 'recipient': recipient}, t=t)

    s = summarize(
        [
            make('episode.started', 'runner', {'plan': plan}, t=0.0),
            make('agents.started', 'runner', {'agent_start_at': 0.0, 'deadline_at': 120.0}, t=0.0),
            make('workload.summary', 'runner', {'hosts': {'web': {'client': 'client', 'servers': ['web']}}}, t=0.0),
            make('fault.injected', 'runner', fault, t=1.0),
            make('workload.broken', 'runner', {'broken': ['web']}, t=5.0),
            make('trigger', 'runner', {'kind': 'alert', 'org': 'access', 'to': 'access', 'text': 'down'}, t=6.0),
            make('trigger', 'runner', {'kind': 'alert', 'org': 'noisy', 'to': 'noisy', 'text': 'false'}, t=6.0),
            message('access', 7.0),
            message('noisy', 8.0),
        ]
    )
    assert s['involved_orgs'] == ['access', 'hosting', 'transit']  # paged alone, noisy is not involved
    assert s['partner_targeting'] == {'to_involved': 1, 'to_uninvolved': 1} and not s['split']
