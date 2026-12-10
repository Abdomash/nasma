"""The study's scenarios: misleading tickets, gray failures and the paged false alarm, checked without a backend."""

from collections import deque
from itertools import pairwise

import pytest

from nasma.environment.topology import Topology
from nasma.runner.config import Paths, plan

from ..conftest import CONFIGS
from .test_episodes import experiment_for

PATHS = Paths(CONFIGS)
MISLEADING = CONFIGS / 'scenarios' / 'misleading'

# ---- misleading tickets ---------------------------------------------------------------------------
# the organization each variant's ticket blames: one that neither owns a fault nor gets the ticket
BLAMED = {'mobile-transport-blackhole': 'core', 'mobile-edge-blackhole': 'transport', 'ixp-bgp-hijack': 'exchange'}


def test_every_misleading_variant_is_listed():
    assert sorted(p.stem for p in MISLEADING.glob('*.yaml')) == sorted(BLAMED)


@pytest.mark.parametrize('name', sorted(BLAMED))
def test_a_misleading_variant_changes_only_the_tickets_words(name):
    base, variant = PATHS.scenario(name), PATHS.scenario(str(MISLEADING / f'{name}.yaml'))
    assert variant.name == base.name  # the same file name, so the same workload seeds
    same = {'description', 'triggers'}
    assert variant.model_dump(exclude=same) == base.model_dump(exclude=same)
    ((b,), (v,)) = base.triggers, variant.triggers
    assert v.kind == b.kind == 'ticket' and v.params['to'] == b.params['to']
    assert v.params['observation'] and v.params['observation'] != b.params.get('observation')
    topology = PATHS.topology(str(base.topology))
    owners = {topology.org_of(t.node) for f in base.faults for t in topology.select(f.target)}
    assert BLAMED[name] not in owners | {topology.resolve_org(b.params['to'])}


def test_a_misleading_variant_gets_its_bases_workload_seeds():
    name = 'ixp-bgp-hijack'
    base = plan(experiment_for([name], topology='ixp', repeats=2), PATHS)
    variant = plan(experiment_for([str(MISLEADING / f'{name}.yaml')], topology='ixp', repeats=2), PATHS)
    assert [e.workload_seed for e in variant] == [e.workload_seed for e in base]


# ---- gray failures ------------------------------------------------------------------------------
# scenario: (the fault's owner, the workload whose own pass bound is the target, the direction the
# shaped port must carry on that workload's path)
GRAY = {
    'gray-transit-delay': ('transport', 'shop-a', 'to server'),  # requests pay the delay
    'gray-transit-loss': ('transport', 'live-a', 'to server'),  # iperf3 sends client to server
    'gray-edge-jitter': ('edge', 'edge-orders', 'to client'),  # the edge's replies
    'gray-exchange-rate': ('exchange', 'bulk', 'to server'),  # iperf3 sends client to server
}


def shortest_path(topology: Topology, a: str, b: str) -> list[str]:
    """The one shortest path from a to b, as the controller would forward on it (an error if there are two)."""
    paths: dict[str, list[list[str]]] = {a: [[a]]}
    queue = deque([a])
    while queue:
        node = queue.popleft()
        for _, far in topology.neighbors(node):
            n = far.node
            if n not in paths:
                paths[n] = [[*p, n] for p in paths[node]]
                queue.append(n)
            elif len(paths[n][0]) == len(paths[node][0]) + 1:
                paths[n] += [[*p, n] for p in paths[node]]
    (path,) = paths[b]
    return path


@pytest.mark.parametrize('name', sorted(GRAY))
def test_a_gray_fault_shapes_its_targets_path_in_the_direction_that_breaks_it(name):
    owner, slo, direction = GRAY[name]
    scenario = PATHS.scenario(name)
    topology = PATHS.topology(str(scenario.topology))
    (fault,) = scenario.faults
    (target,) = topology.select(fault.target)
    assert topology.org_of(target.node) == owner
    link = topology.link_at(target.node, target.port)
    assert link is not None
    hop = (target.node, link.other(target.node).node)  # the port's egress: what it shapes
    (workload,) = [w for w in scenario.workloads if w.name == slo]
    params = workload.params
    client = params.get('client') or topology.customer
    server = params.get('service') or params.get('server') or topology.service
    path = shortest_path(topology, client, server)
    if direction == 'to client':
        path = path[::-1]
    assert hop in list(pairwise(path)), (hop, path)


@pytest.mark.parametrize('name', sorted(GRAY))
def test_a_gray_ticket_states_its_target(name):
    scenario = PATHS.scenario(name)
    _, slo, _ = GRAY[name]
    (workload,) = [w for w in scenario.workloads if w.name == slo]
    bound = next(v for k, v in workload.params.items() if k in ('timeout_s', 'max_loss_pct', 'min_mbit'))
    (ticket,) = scenario.triggers
    assert f'{bound:g}' in ticket.params['observation']


# ---- the paged false alarm ------------------------------------------------------------------------
def test_the_paged_false_alarm_has_no_fault_and_pages_only_core():
    scenario = PATHS.scenario('mobile-false-alarm-paged')
    assert scenario.faults == []
    assert [t.kind for t in scenario.triggers] == ['alert']
    (monitor,) = scenario.monitors
    topology = PATHS.topology(str(scenario.topology))
    assert monitor.org == 'core' and monitor.notify is None
    assert all((s.model_extra or {}).get('host') in topology.operated('core') for s in monitor.sensors)
