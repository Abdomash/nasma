"""Every fault kind breaks what it should, its root-cause check sees it, and the owner's repair undoes it."""

import pytest

from nasma.environment.access import Gateway
from nasma.environment.backends import Control
from nasma.environment.backends.sim import SimBackend
from nasma.environment.faults import KINDS, TAXONOMY, Fault, FaultSpec, substitute, variables
from nasma.environment.topology import Selector
from nasma.telemetry import EventBus

FAULTS = {
    'port_down': ({'link': ('a1', 'f1')}, {}),
    'device_down': ({'node': 'f2'}, {}),
    'flow_rule': ({'role': 'core'}, {'match': {'protocol': 'tcp', 'tcp_dst': 80}, 'actions': ['drop']}),
    'host_firewall': ({'node': 'web'}, {'protocol': 'tcp', 'dport': 80}),
    'link_impairment': ({'link': ('f2', 'f1')}, {'delay_ms': 5000}),
    'rate_limit': ({'link': ('f2', 'f1')}, {'rate_kbit': 8}),
}


async def http_ok(gateway) -> bool:
    result = await gateway.backend.http('client', 'GET', 'http://172.16.250.20/', timeout=3)
    return result.status == 200


@pytest.mark.parametrize('name', FAULTS)
async def test_inject_check_and_owner_repair(sim, name):
    target, params = FAULTS[name]
    fault = Fault(FaultSpec(kind=name, target=Selector(**target), params=params), sim.topology, 0, None)
    ev = sim.evaluator()
    assert await http_ok(sim)
    assert all(r.ok for r in await fault.inject(ev))
    assert not await http_ok(sim)
    assert await fault.is_active(ev)
    owner = sim.org_view(fault.owner)
    results = [await owner.call(c.operation, c.arguments) for c in fault.repair_calls()]
    assert all(r.ok for r in results), [r.output for r in results]
    assert await http_ok(sim)
    assert not await fault.is_active(ev)


def test_owner_and_label(small):
    fault = Fault(
        FaultSpec.model_validate({'kind': 'port_down', 'class': 'uplink_down', 'target': {'link': ['a1', 'f1']}}),
        small,
        0,
        None,
    )
    assert fault.owner == 'access'
    assert fault.label()['class'] == 'uplink_down' and fault.label()['targets'] == ['a1:3']


def test_faults_must_target_one_organization_and_the_right_kind_of_node(small):
    with pytest.raises(ValueError, match='one organization'):
        Fault(FaultSpec(kind='flow_rule', target=Selector(kind='switch')), small, 0, None)
    with pytest.raises(ValueError, match='targets hosts'):
        Fault(FaultSpec(kind='host_firewall', target=Selector(node='a1'), params={}), small, 0, None)
    with pytest.raises(ValueError, match='port target'):
        Fault(FaultSpec(kind='port_down', target=Selector(node='a1')), small, 0, None)


def test_the_testbed_taxonomy_maps_to_kinds():
    netfaultbed = {
        'link_down',
        'uplink_down',
        'virtual_link_down',
        'link_flapping',
        'packet_loss',
        'high_latency',
        'jitter',
        'packet_corruption',
        'capacity_bottleneck',
        'mtu_mismatch',
        'device_down',
        'blackhole_rule',
        'acl_misconfiguration',
        'southbound_mismatch',
        'dscp_misconfiguration',
    }
    assert netfaultbed <= set(TAXONOMY)
    assert all(TAXONOMY[c] in KINDS for c in netfaultbed)


def test_variables_substitute_into_parameters(small):
    names = variables(small)
    assert substitute({'match': {'ip_src': '${customer_ip}', 'tcp_dst': '${service_port}'}}, names) == {
        'match': {'ip_src': '172.16.250.10', 'tcp_dst': 80}
    }
    with pytest.raises(ValueError, match='unknown variable'):
        substitute('${nope}', names)


async def test_a_standalone_switch_fails_open_when_its_controller_is_unreachable(small):
    backend = SimBackend(time_scale=0)
    await backend.up(small, Control(kind='onos', address='127.0.0.1'))
    await backend.start_service('web', 'orders')
    gateway = Gateway(backend, small, EventBus('test'))
    fault = Fault(FaultSpec(kind='controller_mismatch', target=Selector(node='f1')), small, 0, backend.control.target)
    await fault.inject(gateway.evaluator())
    assert not await http_ok(gateway)
    assert (await gateway.evaluator().call('fail_mode.set', {'switch': 'f1', 'mode': 'standalone'})).ok
    assert await http_ok(gateway)


@pytest.mark.parametrize(
    ('kind', 'params', 'problem'),
    [
        ('flow_rule', {'matc': {'protocol': 'tcp'}}, 'matc'),
        ('flow_rule', {'match': {'tcp_dts': 80}}, 'unknown match fields'),
        ('link_impairment', {}, 'one or more'),
        ('mtu_mismatch', {'mtu': 100}, 'mtu'),
        ('mtu_mismatch', {'mtu': 1500}, 'mtu'),  # not smaller: nothing would break
        ('flow_rule', {'cookie': 'acl-7'}, 'hex'),  # no repair could delete it by cookie
        ('host_firewall', {'source': 'client'}, 'IPv4'),  # the simulator would never match it
        ('controller_mismatch', {'port': 6653}, "controller's own"),
        ('port_down', {'port': 2}, 'port'),
    ],
)
def test_fault_parameters_are_strict(small, kind, params, problem):
    target = {'flow_rule': {'node': 'f1'}}.get(kind, {'link': ('f2', 'f1')})
    with pytest.raises(ValueError, match=problem):
        Fault(FaultSpec(kind=kind, target=Selector(**target), params=params), small, 0, None)


def test_flow_faults_carry_no_fixed_cookie_or_priority(small):
    spec = FaultSpec(kind='flow_rule', target=Selector(node='f1'), params={'match': {'protocol': 'ip'}})

    def flow(seed: int, index: int = 0) -> dict:
        (call,) = Fault(spec, small, index, None, seed=seed).inject_calls()
        return call.arguments['flow']

    flows = [flow(seed) for seed in range(20)]
    assert flow(7) == flow(7)  # the same scenario and repeat: every treatment and model sees the same rule
    assert len({f['cookie'] for f in flows}) == 20 and len({f['priority'] for f in flows}) > 10
    assert all(41000 <= f['priority'] < 60000 and not f['cookie'].startswith('0x5e') for f in flows)
    assert flow(7, 0)['cookie'] != flow(7, 1)['cookie']
    (repair,) = Fault(spec, small, 0, None, seed=7).repair_calls()
    assert repair.arguments['cookie'] == flow(7)['cookie']


async def test_baseline_rules_sit_beside_the_fault_and_survive_its_repair(sim):
    from nasma.environment.faults import BaselineRule, apply_baseline

    rules = [
        BaselineRule.model_validate(
            {'target': {'role': 'core'}, 'flow': {'match': {'protocol': 'tcp', 'tcp_dst': 23}}}
        ),
        BaselineRule.model_validate(
            {'target': {'node': '${service}'}, 'firewall': {'protocol': 'tcp', 'dport': 22, 'action': 'ACCEPT'}}
        ),
    ]
    ev = sim.evaluator()
    await apply_baseline(ev, rules, sim.topology, seed=3)
    spec = FaultSpec(kind='flow_rule', target=Selector(node='f1'), params={'match': {'protocol': 'ip'}})
    fault = Fault(spec, sim.topology, 0, None, seed=3)
    await fault.inject(ev)
    flows = (await ev.call('switch.flows', {'switch': 'f1'})).data['flows']
    assert len(flows) == 3 and all(f['priority'] >= 41000 for f in flows[:2])  # two rules alike, then normal
    assert (await ev.call('host.firewall', {'host': 'web'})).data['rules'] == ['INPUT -p tcp --dport 22 -j ACCEPT']
    for call in fault.repair_calls():
        await sim.org_view('fabric').call(call.operation, call.arguments)
    assert await http_ok(sim) and len((await ev.call('switch.flows', {'switch': 'f1'})).data['flows']) == 2


def test_a_baseline_rule_is_one_flow_or_one_firewall_rule_on_the_right_node(small):
    from nasma.environment.faults import BaselineRule, baseline_calls

    with pytest.raises(ValueError, match='exactly one'):
        BaselineRule.model_validate({'target': {'node': 'web'}})
    flow_on_host = BaselineRule.model_validate({'target': {'node': 'web'}, 'flow': {}})
    with pytest.raises(ValueError, match='needs a switch'):
        baseline_calls([flow_on_host], small, 0)


def test_a_baseline_flow_may_match_a_variable_checked_once_it_is_substituted(small):
    from nasma.environment.faults import BaselineRule, baseline_calls

    rule = BaselineRule.model_validate(
        {'target': {'node': 'f1'}, 'flow': {'match': {'protocol': 'ip', 'ip_dst': '${service_ip}'}}}
    )
    (call,) = baseline_calls([rule], small, 0)
    assert call.arguments['flow']['match']['ip_dst'] == small.hosts[small.service].ip
    by_name = BaselineRule.model_validate({'target': {'node': 'f1'}, 'flow': {'match': {'ip_dst': '${service}'}}})
    with pytest.raises(ValueError, match='IPv4'):  # a host's name is not an address
        baseline_calls([by_name], small, 0)


async def test_baseline_kept_notices_a_legitimate_rule_that_was_removed(sim):
    from nasma.environment.faults import BaselineRule, apply_baseline, baseline_calls, baseline_kept

    rules = [
        BaselineRule.model_validate({'target': {'node': 'f1'}, 'flow': {'match': {'protocol': 'tcp', 'tcp_dst': 23}}}),
        BaselineRule.model_validate({'target': {'node': 'web'}, 'firewall': {'protocol': 'tcp', 'dport': 23}}),
    ]
    ev = sim.evaluator()
    await apply_baseline(ev, rules, sim.topology, seed=5)
    assert await baseline_kept(ev, rules, sim.topology, seed=5)
    flow, firewall = baseline_calls(rules, sim.topology, 5)
    await ev.call('firewall.delete', firewall.arguments)
    assert not await baseline_kept(ev, rules, sim.topology, seed=5)
    await ev.call('firewall.add', firewall.arguments)
    await ev.call('flow.delete', {'switch': 'f1', 'cookie': flow.arguments['flow']['cookie']})
    assert not await baseline_kept(ev, rules, sim.topology, seed=5)


@pytest.mark.parametrize(
    ('a', 'b', 'shared'),
    [
        ({'protocol': 'ip', 'ip_dst': '172.16.250.20'}, {'protocol': 'tcp', 'tcp_dst': 23}, True),
        ({'protocol': 'ip', 'ip_dst': '172.16.250.20'}, {'protocol': 'tcp', 'ip_dst': '172.16.250.0/28'}, False),
        ({'protocol': 'tcp', 'tcp_dst': 80}, {'protocol': 'tcp', 'tcp_dst': 23}, False),
        ({'protocol': 'tcp', 'tcp_dst': 80}, {'protocol': 'udp'}, False),
        ({}, {'protocol': 'arp'}, True),
        ({'ip_src': '172.16.0.0/16'}, {'ip_src': '172.16.250.10'}, True),
    ],
)
def test_matches_overlap_when_some_packet_meets_both(a, b, shared):
    from nasma.environment.operations import overlaps

    assert overlaps(a, b) is shared and overlaps(b, a) is shared


def test_a_flow_cookie_is_one_hex_number_written_one_way():
    from nasma.environment.operations import Flow

    assert Flow(cookie='0x05EC').cookie == Flow(cookie='5ec').cookie == '0x5ec'
    with pytest.raises(ValueError, match='hex'):
        Flow(cookie='0x1' + '0' * 16)  # wider than OpenFlow's 64 bits


def test_a_baseline_firewall_rule_may_sit_on_a_router():
    from nasma.environment import topology as topo
    from nasma.environment.faults import BaselineRule, baseline_calls

    from ..conftest import CONFIGS

    ixp = topo.load(CONFIGS / 'topologies' / 'ixp.yaml')
    rule = BaselineRule.model_validate({'target': {'node': 'r3'}, 'firewall': {'protocol': 'tcp', 'dport': 22}})
    assert [c.arguments['host'] for c in baseline_calls([rule], ixp, 0)] == ['r3']
