"""The mobile experiments: tickets vs monitoring, with the same users in both."""

import asyncio
import json

import pytest

from nasma.agents.models import ModelSpec
from nasma.environment.backends.base import Control
from nasma.environment.workloads import WorkloadSpec
from nasma.runner import admission
from nasma.runner.config import BackendSpec, Paths, load_experiment, plan

from ..conftest import CONFIGS, shipped_experiments


# ---- the configs ----------------------------------------------------------------------------------
def test_the_configs_override_workloads_monitors_and_triggers():
    ticket, paths = load_experiment(CONFIGS / 'experiments' / 'mobile-tickets.yaml')
    monitor, _ = load_experiment(CONFIGS / 'experiments' / 'mobile-monitoring.yaml')
    a, b = plan(ticket, paths), plan(monitor, paths)
    assert len(a) == 5 * 2 * 3 and len(b) == 5 * 3 * 3
    for e in a + b:
        assert [w.name for w in e.scenario.workloads] == ['social-a', 'social-b', 'live-b', 'shop-a']
        orgs = [m.org for m in e.scenario.monitors]
        # mobile-noc's five (core twice: its social app and its order service), after the false
        # alarm's own latency monitor (which alerts on a healthy network)
        assert orgs == (['ran'] if e.scenario.name == 'mobile-false-alarm' else []) + [
            'ran',
            'transport',
            'core',
            'core',
            'edge',
        ]
    assert all([t.kind for t in e.scenario.triggers] == ['ticket'] and e.scenario.triggers[0].params['to'] for e in a)
    assert all([(t.kind, t.params) for t in e.scenario.triggers] == [('alert', {'quiet_s': 45})] for e in b)


def profiles_in_use() -> list[tuple[str, str]]:
    """(monitoring profile, topology) for every shipped experiment that names a profile."""
    pairs = set()
    for path in shipped_experiments():
        exp, _ = load_experiment(path)
        if isinstance(exp.monitors, str) and not exp.topology.endswith('.local'):
            pairs.add((exp.monitors, exp.topology))
    return sorted(pairs)


def scenario_monitors() -> list[tuple[str, str]]:
    """(scenario, topology) for every scenario with monitors of its own, on each topology it is written for."""
    paths = Paths(CONFIGS)
    cases = []
    for name in paths.scenario_names():
        scenario = paths.scenario(name)
        if scenario.monitors:
            written_for = [scenario.topology] if isinstance(scenario.topology, str) else scenario.topology or []
            cases += [(name, t) for t in written_for]
    return cases


PROFILES = profiles_in_use()


def check_monitors(monitors: list, network, label: str) -> None:
    """Each monitor alerts only its own organization and reads only what that organization operates."""
    for m in monitors:
        assert m.notify is None, (label, m.org)
        own = set(network.operated(m.org))
        for s in m.sensors:
            host = (s.model_extra or {}).get('host')
            assert host is None or host in own, (label, m.org, s.kind, host)
            if s.kind == 'app_metrics' and str((s.model_extra or {}).get('url', '')).endswith('/stats'):
                # the order service's totals count orders only: requests_ps there reads 0 for ever
                rules = m.detector.get('rules') or []
                assert all(r.get('metric') != 'requests_ps' for r in rules), (label, m.org)
        # carriers in the middle see only their own ports
        if m.org in ('transport', 'exchange', 'transit_a', 'transit_b'):
            assert {s.kind for s in m.sensors} == {'port_counters'}, (label, m.org)


def test_every_monitoring_profile_is_checked():
    """A profile no experiment uses has no topology to check it against."""
    assert {p.stem for p in (CONFIGS / 'monitoring').glob('*.yaml')} <= {profile for profile, _ in PROFILES}


@pytest.mark.parametrize(('profile', 'topology'), PROFILES)
def test_monitors_read_only_what_their_organization_operates(profile, topology):
    paths = Paths(CONFIGS)
    network = paths.topology(topology)
    monitors = paths.monitors(profile)
    assert set(network.operating_orgs()) <= {m.org for m in monitors}  # every organization watches its own
    check_monitors(monitors, network, profile)


@pytest.mark.parametrize(('scenario', 'topology'), scenario_monitors())
def test_a_scenario_s_own_monitors_read_only_what_their_organization_operates(scenario, topology):
    paths = Paths(CONFIGS)
    check_monitors(paths.scenario(scenario).monitors, paths.topology(topology), scenario)


def test_every_treatment_and_model_sees_the_same_users():
    exp, paths = load_experiment(CONFIGS / 'experiments' / 'mobile-monitoring.yaml')
    seeds: dict[tuple[str, int], set[int]] = {}
    for e in plan(exp, paths):
        seeds.setdefault((e.scenario.name, e.repeat), set()).add(e.workload_seed)
    assert all(len(s) == 1 for s in seeds.values())
    assert len({next(iter(s)) for s in seeds.values()}) == len(seeds)


def test_raising_repeats_keeps_episode_ids():
    exp, paths = load_experiment(CONFIGS / 'experiments' / 'mobile-tickets.yaml')
    one = {e.id for e in plan(exp, paths)}
    three = {e.id for e in plan(exp.model_copy(update={'repeats': 3}), paths)}
    assert one < three and len(three) == 3 * len(one)


def test_the_false_alarm_pages_the_ran_team_under_monitoring(tmp_path):
    """Its own latency monitor runs next to mobile-noc's, so under alerts it wakes the RAN team, as the ticket does."""
    exp, paths = load_experiment(CONFIGS / 'experiments' / 'mobile-monitoring.yaml')
    control = Control(kind='onos', address='127.0.0.1')
    sim = exp.model_copy(
        update={
            'backend': BackendSpec(kind='sim', control=control, options={'time_scale': 0}),
            'models': [ModelSpec(name='oracle', provider='oracle')],
            'treatments': ['native'],
            'workloads': [WorkloadSpec(kind='orders', client='client', service='web')],  # the simulator runs no social
            'pace': 0.05,
        }
    )
    (episode,) = plan(sim, paths, only_scenarios=['mobile-false-alarm'])
    (result,) = asyncio.run(admission.admit([episode], 1, log_dir=tmp_path, report=lambda _: None)).values()
    assert result['admitted'], result.get('reasons')
    # on the simulator mobile-noc's probes of the social app fail and page too, so name the latency alert
    events = [json.loads(line) for f in tmp_path.glob('*.jsonl') for line in f.read_text().splitlines()]
    pages = [e['data'] for e in events if e['type'] == 'nasma.trigger' and e['data'].get('kind') == 'alert']
    assert any(p['org'] == 'ran' and 'probe_latency_s' in p['text'] for p in pages), pages
