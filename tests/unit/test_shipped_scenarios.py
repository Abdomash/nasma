"""Every shipped scenario is admitted on the simulator under every experiment that runs it.

Each tracked experiment is planned as written (its topology, control mode, workloads, monitors and
triggers), then moved to the simulator with the oracle. A case is skipped only when its workloads need
what the simulator cannot run (SIM_CANNOT_RUN), so any other skip, or a skip that went away, fails the test.
"""

import asyncio
import json

import pytest

from nasma.agents.models import ModelSpec
from nasma.runner import admission
from nasma.runner.config import BackendSpec, EpisodePlan, load_experiment, plan

from ..conftest import shipped_experiments

# What the simulator cannot run, by workload kind: it runs no commands, so neither iperf3 nor k6.
SIM_CANNOT_RUN = {'flows': 'iperf3', 'k6': 'k6'}


def expected_skip(episode: EpisodePlan) -> str | None:
    tools = sorted({SIM_CANNOT_RUN[w.kind] for w in episode.scenario.workloads if w.kind in SIM_CANNOT_RUN})
    return f'the simulator cannot run {" or ".join(tools)}' if tools else None


def on_the_simulator() -> list:
    """One case per distinct (scenario as the experiment runs it, topology, control mode)."""
    cases: dict[str, object] = {}
    for path in shipped_experiments():
        exp, paths = load_experiment(path)
        if exp.topology.endswith('.local'):  # imported from the hardware: only that experiment is skipped
            cases[path.stem] = pytest.param(None, id=path.stem)
            continue
        control = exp.backend.control
        if control.kind == 'onos':  # the simulator's controller needs an address, not a container name
            control = control.model_copy(update={'address': '127.0.0.1'})
        sim = exp.model_copy(
            update={
                'backend': BackendSpec(kind='sim', control=control, options={'time_scale': 0}),
                'models': [ModelSpec(name='oracle', provider='oracle')],
                'treatments': ['native'],
                'teams': None,
                'repeats': 1,
                'pace': 0.05,
            }
        )
        for p in plan(sim, paths):
            key = json.dumps([p.scenario.model_dump(), p.topology.name, control.kind], sort_keys=True, default=str)
            cases.setdefault(key, pytest.param(p, id=f'{path.stem}:{p.scenario.name}'))
    return list(cases.values())


CASES = on_the_simulator()


@pytest.mark.parametrize('episode', CASES)
def test_every_shipped_scenario_is_admitted_under_the_experiments_that_run_it(request, episode: EpisodePlan | None):
    case = request.node.callspec.id
    if episode is None:
        pytest.skip(f'{case}: its topology is imported from the hardware and stays out of git')
    (result,) = asyncio.run(admission.admit([episode], 1, report=lambda _: None)).values()
    if why := expected_skip(episode):
        assert result.get('skipped'), f'{case} is admitted on the simulator now: update SIM_CANNOT_RUN'
        pytest.skip(f'{case}: {why}')
    assert not result.get('skipped'), f'{case} was skipped: {result["skipped"]}'
    assert result['admitted'], result.get('reasons')
