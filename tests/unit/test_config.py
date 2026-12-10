"""Reading .env files, and what planning refuses or folds into the episode id."""

import pytest
import yaml

from nasma.runner.config import Paths, Scenario, dotenv, plan

from ..conftest import CONFIGS
from .test_episodes import experiment_for


def test_dotenv_drops_inline_comments_and_export(tmp_path):
    (tmp_path / '.env').write_text(
        '# a comment\n'
        'OPENAI_BASE_URL=https://openrouter.ai/api/v1   # any OpenAI-compatible endpoint\n'
        'export ANTHROPIC_API_KEY=sk-1\n'
        'QUOTED="a # b"\n'
    )
    assert dotenv(tmp_path / 'sub') == {
        'OPENAI_BASE_URL': 'https://openrouter.ai/api/v1',
        'ANTHROPIC_API_KEY': 'sk-1',
        'QUOTED': 'a # b',
    }


def test_a_scenario_path_from_the_checkout_root_loads_from_any_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    scenario = Paths(CONFIGS).scenario('configs/scenarios/misleading/ixp-bgp-hijack.yaml')
    assert scenario.name == 'ixp-bgp-hijack'


def test_integrations_are_part_of_the_episode_id():
    paths = Paths(CONFIGS)
    (plain,) = plan(experiment_for(['access-uplink-down']), paths)
    (agennet,) = plan(experiment_for(['access-uplink-down'], integrations={'agennet': {'settings': {'x': 1}}}), paths)
    assert plain.id != agennet.id
    assert plain.id == plan(experiment_for(['access-uplink-down'], integrations={}), paths)[0].id


@pytest.mark.parametrize(
    ('monitor', 'problem'),
    [
        ({'org': 'access', 'sensors': [{'kind': 'probes'}]}, "unknown sensor 'probes'"),
        ({'org': 'access', 'detector': {'kind': 'thresh'}}, "unknown detector 'thresh'"),
        ({'org': 'nobody'}, "no organization 'nobody'"),
        ({'org': 'access', 'notify': 'fabric'}, 'notify: fabric is another organization'),
        ({'org': 'access', 'sensors': [{'kind': 'probe'}]}, 'needs url or destination'),
    ],
)
def test_monitor_mistakes_fail_when_planning(monitor, problem):
    with pytest.raises(ValueError, match=problem):
        plan(experiment_for(['fabric-blackhole-alert'], monitors=[monitor]), Paths(CONFIGS))


@pytest.mark.parametrize(
    ('workloads', 'problem'),
    [
        ([{'kind': 'ordrs'}], "unknown workload 'ordrs'"),
        ([{'kind': 'orders'}, {'kind': 'orders'}], 'two workloads are named orders'),
        ([{'kind': 'orders', 'client': 'clinet'}], "no host 'clinet'"),
        ([{'kind': 'orders', 'service': 'wbe'}], "no host 'wbe'"),
        ([{'kind': 'flows', 'server': 'wbe'}], "no host 'wbe'"),
        ([{'kind': 'k6', 'client': 'clinet'}], "no host 'clinet'"),
        ([{'kind': 'k6', 'min_success': 0}], 'min_success'),
    ],
)
def test_workload_mistakes_fail_when_planning(workloads, problem):
    with pytest.raises(ValueError, match=problem):
        plan(experiment_for(['fabric-blackhole-alert'], workloads=workloads), Paths(CONFIGS))


def test_two_workloads_of_one_kind_plan_once_each_has_a_name():
    plan(
        experiment_for(['fabric-blackhole-alert'], workloads=[{'kind': 'orders'}, {'kind': 'orders', 'name': 'b'}]),
        Paths(CONFIGS),
    )


@pytest.mark.parametrize('field', ['triggers', 'workloads'])
def test_an_experiment_cannot_empty_every_scenarios_triggers_or_workloads(field):
    with pytest.raises(ValueError, match=field):
        experiment_for(['fabric-blackhole-alert'], **{field: []})


def test_a_scenario_needs_at_least_one_workload():
    with pytest.raises(ValueError, match='workloads'):
        Scenario.model_validate({'name': 'x', 'triggers': [{'kind': 'ticket', 'org': 'a'}], 'workloads': []})


@pytest.mark.parametrize(
    'budget',
    [{'deadline_s': -5}, {'deadline_s': 0}, {'model_calls': 0}, {'tokens': -3}, {'tail_s': -1}, {'grace_s': -10}],
)
def test_a_budget_refuses_nonsense_values(budget):
    with pytest.raises(ValueError, match=next(iter(budget))):
        experiment_for(['fabric-blackhole-alert'], budget=budget)


def test_a_negative_cooldown_is_refused():
    with pytest.raises(ValueError, match='cooldown_s'):
        experiment_for(['fabric-blackhole-alert'], monitors=[{'org': 'access', 'cooldown_s': -1}])


def test_duration_s_needs_at_s():
    fault = {'kind': 'port_down', 'target': {'node': 'a1'}, 'duration_s': 30}
    with pytest.raises(ValueError, match='duration_s needs at_s'):
        Scenario.model_validate({'name': 's', 'triggers': [{'kind': 'alert'}], 'faults': [fault]})
    Scenario.model_validate({'name': 's', 'triggers': [{'kind': 'alert'}], 'faults': [{**fault, 'at_s': 5}]})


def test_a_scenario_given_by_path_gets_a_short_name(tmp_path):
    own = tmp_path / 'my' / 'uplink-down.yaml'
    own.parent.mkdir()
    own.write_text((CONFIGS / 'scenarios' / 'access-uplink-down.yaml').read_text())
    paths = Paths(CONFIGS)
    (episode,) = plan(experiment_for([str(own)]), paths)
    assert episode.id.startswith('uplink-down--') and episode.scenario.name == 'uplink-down'
    for selector in ('uplink-down', str(own)):  # by short name, or as the experiment writes it
        assert [e.id for e in plan(experiment_for([str(own)]), paths, only_scenarios=[selector])] == [episode.id]
    with pytest.raises(ValueError, match='two scenarios are named access-uplink-down'):
        plan(experiment_for(['access-uplink-down', str(CONFIGS / 'scenarios' / 'access-uplink-down.yaml')]), paths)


@pytest.mark.parametrize('backend', [{'kind': 'sim'}, {'kind': 'mininet', 'options': {'datapath': 'user'}}])
def test_a_looped_topology_under_standalone_control_is_refused_on_every_backend(backend):
    looped = experiment_for(['generic-core-drop'], topology='mobile', backend=backend)
    with pytest.raises(ValueError, match=r'topology mobile has a loop .* control is standalone'):
        plan(looped, Paths(CONFIGS))
    onos = {**backend, 'control': {'kind': 'onos', 'address': 'nasma-onos'}}
    assert len(plan(experiment_for(['generic-core-drop'], topology='mobile', backend=onos), Paths(CONFIGS))) == 1
    tree = experiment_for(['generic-core-drop'], topology='small-tree', backend=backend)
    assert len(plan(tree, Paths(CONFIGS))) == 1  # trees plan under standalone control as before


def test_a_dual_homed_host_plans_under_standalone_control_and_parallel_switch_links_do_not(tmp_path):
    raw = yaml.safe_load((CONFIGS / 'topologies' / 'small-tree.yaml').read_text())
    dual, parallel = tmp_path / 'dual.yaml', tmp_path / 'parallel.yaml'
    dual.write_text(yaml.safe_dump({**raw, 'name': 'dual', 'links': [*raw['links'], ['amon:1', 'f2:9']]}))
    parallel.write_text(yaml.safe_dump({**raw, 'name': 'parallel', 'links': [*raw['links'], ['f1:9', 'f2:9']]}))
    paths = Paths(CONFIGS)
    assert len(plan(experiment_for(['generic-core-drop'], topology=str(dual)), paths)) == 1
    with pytest.raises(ValueError, match='topology parallel has a loop'):
        plan(experiment_for(['generic-core-drop'], topology=str(parallel)), paths)
    onos = {'kind': 'sim', 'control': {'kind': 'onos', 'address': 'x'}}
    assert len(plan(experiment_for(['generic-core-drop'], topology=str(parallel), backend=onos), paths)) == 1


def test_a_scenario_without_baseline_rules_keeps_its_episode_id():
    """The id from before scenarios could hold baseline rules: adding the empty field renames nothing."""
    from nasma.runner.config import load_experiment

    exp, paths = load_experiment(CONFIGS / 'experiments' / 'oracle-sim.yaml')
    ids = {p.id for p in plan(exp, paths, only_scenarios=['access-uplink-down'], only_treatments=['native'])}
    assert 'access-uplink-down--native--oracle--r0--914ebe8f' in ids


def test_a_monitor_may_notify_its_own_organization():
    plan(experiment_for(['fabric-blackhole-alert'], monitors=[{'org': 'access', 'notify': 'access'}]), Paths(CONFIGS))
