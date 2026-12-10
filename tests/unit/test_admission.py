"""Admission on the simulator: what it admits, what it rejects, and how repeats are judged."""

import asyncio

import pytest
import yaml

from nasma.runner import admission
from nasma.runner.config import Paths, plan

from ..conftest import CONFIGS
from .test_episodes import experiment_for


def admit(scenario: str, repeats: int = 2) -> dict:
    plans = plan(experiment_for([scenario], repeats=repeats), Paths(CONFIGS))
    (result,) = asyncio.run(admission.admit(plans, repeats, report=lambda _: None)).values()
    return result


@pytest.mark.parametrize(
    ('scenario', 'check'),
    [
        ('client-prefix-acl', 'after_repair_0_restored'),
        ('uplink-and-acl', 'after_repair_0_still_broken'),  # the uplink masks the firewall rule
        ('false-alarm', 'no_drift'),
        ('fabric-link-flap-alert', 'dynamic_faults_disturb'),
        ('fabric-blackhole-alert', 'alert_paged'),
        ('false-alarm-monitored', 'alert_paged'),  # the false alarm reaches agents after the warm-up
    ],
)
def test_scenarios_that_break_and_repair_as_designed_are_admitted(scenario, check):
    result = admit(scenario)
    assert result['admitted'], result['runs']
    assert len(result['runs']) == 2 and all(r[check] for r in result['runs'])


def test_a_fault_that_leaves_the_service_up_is_not_admitted(tmp_path):
    raw = yaml.safe_load((CONFIGS / 'scenarios' / 'client-prefix-acl.yaml').read_text())
    raw['faults'][0]['params']['dport'] = 81  # the service listens on 80
    path = tmp_path / 'harmless.yaml'
    path.write_text(yaml.safe_dump(raw))
    result = admit(str(path), repeats=1)
    assert not result['admitted'] and result['runs'][0]['broken'] is False


def test_a_scenario_the_backend_cannot_run_is_skipped_after_one_try():
    result = admit('client-prefix-acl-k6')
    assert not result['admitted'] and 'k6' in result['skipped'] and len(result['runs']) == 1


@pytest.mark.parametrize(
    'runs',
    [
        [{'baseline': True}, {'error': 'RuntimeError: boom'}],
        [{'baseline': True}, {'baseline': False}],
        [{'baseline': True, 'broken': True}, {'baseline': True}],  # repeats disagree on what was checked
    ],
)
def test_a_failed_errored_or_inconsistent_repeat_is_not_admitted(runs):
    assert admission.verdict([{'baseline': True, 'seconds': 0.5, 'drift_nodes': []}])
    assert not admission.verdict(runs)


def test_an_alert_scenario_whose_monitors_cannot_see_the_fault_is_not_admitted(tmp_path):
    raw = yaml.safe_load((CONFIGS / 'scenarios' / 'fabric-blackhole-alert.yaml').read_text())
    raw['monitors'] = [  # the fabric watches only its ports, which the blackhole leaves up
        {
            'org': 'fabric',
            'warmup_s': 6,
            'sensors': [{'kind': 'port_counters', 'every_s': 2}],
            'detector': {'kind': 'threshold', 'rules': [{'metric': 'port_up', 'below': 1}]},
        }
    ]
    path = tmp_path / 'fabric-blackhole-ports.yaml'
    path.write_text(yaml.safe_dump(raw))
    result = admit(str(path), repeats=1)
    assert not result['admitted'] and result['runs'][0]['alert_paged'] is False
    assert result['reasons'] == [
        'no alert paged an agent through the triggers once the faults landed, so no one is woken [alert_paged]'
    ]


def test_failed_checks_are_named_in_words():
    runs = [{'baseline': True, 'broken': False, 'after_repair_1_still_broken': False, 'no_drift': False,
             'drift_nodes': ['f1'], 'cleanup': True}]  # fmt: skip
    assert admission.reasons(runs) == [
        "the faults did not break any workload (on the simulator, see the fault kind's limits) [broken]",
        'repairing faults up to 1 already restored service, so the faults after it break nothing on their own'
        ' [after_repair_1_still_broken]',
        'with no fault, a node changed: f1 [no_drift]',
    ]
    assert admission.failures({'error': 'RuntimeError: boom', 'cleanup': True}) == ['error: RuntimeError: boom']


def test_admission_says_it_proved_repairs_with_the_typed_toolset_only():
    shell = {'name': 'a2a-shell', 'agents': 'per_org', 'channel': 'a2a', 'toolset': 'shell'}
    plans = plan(experiment_for(['client-prefix-acl'], treatments=('native', shell)), Paths(CONFIGS))
    assert 'a2a-shell' in (admission.toolset_note(plans) or '')
    assert admission.toolset_note(plans[:1]) is None


def scenario_file(tmp_path, base: str, name: str | None = None, **changes) -> str:
    raw = {**yaml.safe_load((CONFIGS / 'scenarios' / f'{base}.yaml').read_text()), **changes}
    path = tmp_path / f'{name or base}.yaml'
    path.write_text(yaml.safe_dump(raw))
    return str(path)


def test_each_repeat_is_admitted_with_its_own_seeds(monkeypatch):
    seen = []

    async def record(plan, log=None):
        seen.append((plan.repeat, plan.workload_seed, plan.seed))
        return {'baseline': True}

    monkeypatch.setattr(admission, 'admit_once', record)
    plans = admission.planned(experiment_for(['fabric-drop-flow']), Paths(CONFIGS), 3)  # the experiment has 1
    asyncio.run(admission.admit(plans, 3, report=lambda _: None))
    assert [r for r, _, _ in seen] == [0, 1, 2]
    assert {(w, e) for _, w, e in seen} == {(p.workload_seed, p.seed) for p in plans}  # as a run would draw them
    with pytest.raises(ValueError, match='no planned episode for repeat 1'):
        asyncio.run(admission.admit(plans[:1], 2, report=lambda _: None))


@pytest.mark.parametrize(
    'legitimate',
    [
        {'match': {'protocol': 'tcp', 'tcp_dst': 80}, 'actions': ['normal']},  # all web traffic: the fault's too
        {'match': {'protocol': 'tcp', 'tcp_dst': 80}, 'actions': ['normal'], 'priority': 48000},
    ],
)
def test_a_baseline_flow_overlapping_the_fault_is_refused_when_planned(tmp_path, legitimate):
    """Both draw their priority from one range, so the draw would decide whether the fault breaks anything."""
    path = scenario_file(
        tmp_path, 'fabric-drop-flow', baseline_rules=[{'target': {'role': 'core'}, 'flow': legitimate}]
    )
    with pytest.raises(ValueError, match='overlaps the baseline flow'):
        plan(experiment_for([path]), Paths(CONFIGS))


def test_an_alert_the_trigger_does_not_pass_on_is_not_a_page(tmp_path):
    only_hosting = {'on': 'alert', 'to': '{org}', 'when': {'org': 'hosting'}}  # neither monitor alerts hosting
    path = scenario_file(tmp_path, 'fabric-blackhole-alert', triggers=[only_hosting])
    run = admit(path, repeats=1)['runs'][0]
    assert run['alert_paged'] is False and run['alerted_orgs'] == ['access', 'fabric'] and not run['paged_agents']


def test_monitors_that_learn_the_traffic_rate_see_the_fault(tmp_path):
    """A detector of falling traffic needs the customers' traffic while it learns and after the fault."""
    rate = {
        'org': 'fabric',
        'warmup_s': 40,  # a reading spans a few transactions: a rate, not one probe or none
        'sensors': [{'kind': 'port_counters', 'every_s': 4}],
        'detector': {'kind': 'zscore', 'metrics': ['tx_pps'], 'direction': 'drop', 'threshold': 3, 'for': 2},
    }
    path = scenario_file(tmp_path, 'fabric-blackhole-alert', monitors=[rate])
    run = admit(path, repeats=1)['runs'][0]
    assert run['alert_paged'] and run['paged_agents'] == ['native']  # the one agent of the native treatment


def test_paging_from_outside_sources_is_reported_as_not_verified(tmp_path):
    path = scenario_file(tmp_path, 'fabric-blackhole-alert', monitors=[])
    plans = plan(experiment_for([path], integrations={'agennet': {}}), Paths(CONFIGS))
    (result,) = asyncio.run(admission.admit(plans, 1, report=lambda _: None)).values()
    assert result['admitted'] and 'alert_paged' not in result['runs'][0]
    assert result['notes'] == ['external paging not verified (agennet)']


def test_a_fault_sharing_a_cookie_with_a_baseline_rule_is_refused_when_planned(tmp_path):
    telnet = {'target': {'node': 'f1'}, 'flow': {'match': {'protocol': 'tcp', 'tcp_dst': 23}, 'cookie': '0xabc'}}
    raw = yaml.safe_load((CONFIGS / 'scenarios' / 'fabric-blackhole-alert.yaml').read_text())
    raw['faults'][0]['params']['cookie'] = '0xABC'
    path = scenario_file(tmp_path, 'fabric-blackhole-alert', faults=raw['faults'], baseline_rules=[telnet])
    with pytest.raises(ValueError, match='share cookie 0xabc on f1'):
        plan(experiment_for([path]), Paths(CONFIGS))
