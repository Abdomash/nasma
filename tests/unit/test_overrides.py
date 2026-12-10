"""Experiment-level workloads, monitors and triggers, and the paired workload seed."""

import pytest

from nasma.runner.config import Experiment, Paths, plan

from ..conftest import CONFIGS
from .test_episodes import experiment_for


def test_experiments_replace_workloads_and_triggers_and_add_monitors():
    exp = experiment_for(
        ['fabric-blackhole-alert'],
        workloads=[{'kind': 'flows', 'name': 'udp'}],
        monitors=[{'org': 'access', 'sensors': [{'kind': 'port_counters'}]}],
        triggers=[{'kind': 'ticket', 'to': 'access'}],
    )
    (e,) = plan(exp, Paths(CONFIGS))
    assert [w.name for w in e.scenario.workloads] == ['udp']
    own = Paths(CONFIGS).scenario('fabric-blackhole-alert').monitors
    assert e.scenario.monitors[: len(own)] == own  # the scenario's own monitors stay, the experiment's follow
    assert [(m.org, [s.kind for s in m.sensors]) for m in e.scenario.monitors[len(own) :]] == [
        ('access', ['port_counters'])
    ]
    assert [(t.kind, t.params) for t in e.scenario.triggers] == [('ticket', {'to': 'access'})]


def test_an_alert_override_sends_no_ticket():
    (e,) = plan(experiment_for(['client-prefix-acl'], triggers=[{'kind': 'alert', 'quiet_s': 45}]), Paths(CONFIGS))
    assert [(t.kind, t.params) for t in e.scenario.triggers] == [('alert', {'quiet_s': 45})]


def test_workload_seeds_pair_treatments_but_not_repeats():
    exp = experiment_for(['client-prefix-acl'], ['native', 'a2a'], repeats=2)
    seeds = {(e.treatment.name, e.repeat): e.workload_seed for e in plan(exp, Paths(CONFIGS))}
    assert seeds[('native', 0)] == seeds[('a2a', 0)] != seeds[('native', 1)] == seeds[('a2a', 1)]


def test_overrides_are_part_of_the_episode_id():
    base = {'name': 't', 'topology': 'mobile', 'scenarios': ['mobile-transport-blackhole'], 'treatments': ['native']}
    base['backend'] = {'kind': 'mininet', 'control': {'kind': 'onos'}}
    plain = plan(Experiment.model_validate(base), Paths(CONFIGS))[0]
    alert = plan(Experiment.model_validate({**base, 'triggers': [{'kind': 'alert'}]}), Paths(CONFIGS))[0]
    assert plain.id != alert.id


@pytest.mark.parametrize(
    ('override', 'typo'),
    [
        ({'workloads': [{'kind': 'k6', 'vuz': 3}]}, 'vuz'),
        ({'monitors': [{'org': 'access', 'sensors': [{'kind': 'probe', 'url': 'http://x/', 'evry_s': 1}]}]}, 'evry_s'),
        ({'backend': {'kind': 'sim', 'options': {'time_scael': 0}}}, 'time_scael'),
    ],
)
def test_a_misspelled_parameter_fails_the_plan(override, typo):
    with pytest.raises(ValueError, match=typo):
        plan(experiment_for(['client-prefix-acl'], **override), Paths(CONFIGS))


def test_prices_are_not_part_of_the_episode_id():
    """They change only what a call costs, so adding them to a finished experiment reruns nothing."""
    model = {'name': 'c', 'provider': 'anthropic', 'model': 'claude-haiku-5-5'}
    priced = {**model, 'price_usd_per_million_tokens': {'input': 1, 'output': 5}}
    (plain,) = plan(experiment_for(['client-prefix-acl'], models=[model]), Paths(CONFIGS))
    (with_prices,) = plan(experiment_for(['client-prefix-acl'], models=[priced]), Paths(CONFIGS))
    assert plain.id == with_prices.id and with_prices.model.price_usd_per_million_tokens is not None
