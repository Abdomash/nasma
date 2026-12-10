"""Organizations that meet at routers: the topology rules, what agents are offered, and the simulator's walk."""

import pytest

from nasma.environment import topology as topo
from nasma.environment.access import Gateway
from nasma.environment.backends import Control
from nasma.environment.backends.sim import SimBackend
from nasma.environment.faults import variables
from nasma.telemetry import EventBus

from ..conftest import CONFIGS


@pytest.fixture
def ixp() -> topo.Topology:
    return topo.load(CONFIGS / 'topologies' / 'ixp-static.yaml')


@pytest.fixture
async def routed(ixp):
    backend = SimBackend(time_scale=0)
    await backend.up(ixp, Control())
    await backend.start_service('web', 'orders')
    yield Gateway(backend, ixp, EventBus('test'))
    await backend.down()


def edited(ixp: topo.Topology, change) -> dict:
    raw = ixp.model_dump()
    change(raw)
    return raw


# ---- topology ------------------------------------------------------------------------------------------
def test_a_flat_topology_keeps_its_identity(small):
    """Episode ids hash the topology: fields added for routers stay out while unset."""
    identity = small.identity()
    assert 'routers' not in identity
    assert all('asn' not in o for o in identity['orgs'].values())
    assert all('gateway' not in h for h in identity['hosts'].values())


def test_routers_are_nodes_of_their_organization(ixp):
    assert ixp.routed and 'r1' in ixp.nodes and ixp.kind_of('r1') == 'router'
    assert ixp.org_of('r3') == 'hosting' and 'r3' in ixp.operated('hosting')
    assert [t.node for t in ixp.select(topo.Selector(kind='router'))] == ['r1', 'r3', 'r4']
    assert ixp.prefix_of('client') == 24 and ixp.network_of('web') == '10.3.0.0/24'
    assert ixp.address_owner('192.0.2.3') == ('r3', 2) and ixp.address_owner('10.3.0.20') == ('web', None)
    assert ixp.loop() is None  # routers do not forward frames, so they close no loop


def test_routed_fault_variables_name_networks_not_one_subnet(ixp):
    names = variables(ixp)
    assert 'subnet' not in names
    assert names['customer_prefix'] == '10.1.0.0/24' and names['service_prefix'] == '10.3.0.0/24'


@pytest.mark.parametrize(
    ('change', 'error'),
    [
        (lambda t: t.update(subnet='10.0.0.0/8'), 'sets no subnet'),
        (lambda t: t['hosts']['web'].update(gateway=None), 'names its gateway'),
        (lambda t: t['hosts']['web'].update(gateway='10.3.0.99'), 'no router interface address'),
        (lambda t: t['hosts']['web'].update(ip='10.4.0.20'), 'outside its gateway network'),
        (lambda t: t['routers']['r3']['interfaces'][1].update(port=9), 'every linked port needs an interface'),
        (lambda t: t['routers']['r3']['routes'].append({'to': '10.9.0.0/24', 'via': '10.8.0.1'}), 'none of its'),
        (lambda t: t['routers']['r3']['interfaces'][0].update(ip='10.3.0.0/24'), 'host address'),
        (lambda t: t['routers']['r4']['interfaces'][1].update(ip='192.0.2.3/24'), 'same IP'),
        (lambda t: t['routers']['r3'].update(bgp={'neighbors': [{'ip': '192.0.2.1', 'asn': 65001}]}), 'needs an asn'),
    ],
)
def test_bad_routed_topologies_are_refused(ixp, change, error):
    with pytest.raises(ValueError, match=error):
        topo.Topology.model_validate(edited(ixp, change))


def test_a_gateway_needs_routers(small):
    raw = small.model_dump()
    raw['hosts']['web']['gateway'] = '172.16.0.1'
    with pytest.raises(ValueError, match='a gateway needs routers'):
        topo.Topology.model_validate(raw)


def test_bgp_neighbors_must_match_the_far_organization(ixp):
    def peer(t):
        t['orgs']['access']['asn'], t['orgs']['hosting']['asn'] = 65001, 65003
        t['routers']['r1']['bgp'] = {'neighbors': [{'ip': '192.0.2.3', 'asn': 65099}]}

    with pytest.raises(ValueError, match='is in AS 65003, not 65099'):
        topo.Topology.model_validate(edited(ixp, peer))


def test_the_prompt_describes_networks_routers_and_gateways(ixp):
    text = ixp.describe('access', 'with no controller')
    assert 'Separate IP networks' in text and 'one IPv4 subnet' not in text
    assert 'r1: router (border), interfaces r1-eth1 10.1.0.1/24' in text
    assert 'amon: host (monitoring host), 10.1.0.2/24, gateway 10.1.0.1' in text


# ---- what agents are offered -------------------------------------------------------------------------
def test_router_operations_appear_only_where_there_are_routers(sim, routed):
    flat = {s.name for s in sim.org_view('access').specs()}
    assert 'host.routes' in flat and not {'route.add', 'route.delete'} & flat
    schemas = {s['function']['name']: s['function']['parameters'] for s in routed.org_view('access').tools().schemas()}
    assert schemas['route_add']['properties']['host']['enum'] == ['amon', 'r1']  # amon has a gateway
    assert set(schemas['host_routes']['properties']['host']['enum']) == {'amon', 'r1'}


async def test_a_routed_host_gets_its_lost_gateway_back_with_route_add(routed):
    view, ev = routed.org_view('access'), routed.evaluator()
    for admin in ('down', 'up'):  # as on Linux, cycling the interface loses the default route
        await view.call('interface.set', {'host': 'amon', 'interface': 'amon-eth0', 'admin': admin})
    assert (await routed.backend.http('amon', 'GET', 'http://10.3.0.20/', None, 3)).status is None
    assert (await view.call('route.add', {'host': 'amon', 'to': 'default', 'via': '10.1.0.1'})).ok
    assert (await routed.backend.http('amon', 'GET', 'http://10.3.0.20/', None, 3)).status == 200
    refused = await view.call('route.add', {'host': 'a1', 'to': '10.9.0.0/24', 'via': '10.1.0.1'})
    assert refused.denied_by == 'safety' and "'a1' is not a router or a host with a gateway" in refused.output
    assert (await ev.call('route.add', {'host': 'amon', 'to': '10.1.0.0/24', 'via': 'blackhole'})).output.endswith(
        'a static route would replace it'
    )


async def test_route_operations_need_a_backend_that_builds_routers(routed):
    routed.backend.capabilities = lambda: (
        type(routed.backend).capabilities(routed.backend).model_copy(update={'features': {'http'}})
    )
    gateway = Gateway(routed.backend, routed.topology, routed.bus)
    assert 'route.add' not in {s.name for s in gateway.org_view('access').specs()}


# ---- the simulator's walk ---------------------------------------------------------------------------
async def test_the_customer_reaches_the_service_across_two_routers(routed):
    ev = routed.evaluator()
    assert (await routed.backend.http('client', 'GET', 'http://10.3.0.20/', None, 3)).status == 200
    trace = await ev.call('probe.traceroute', {'host': 'client', 'destination': '10.3.0.20'})
    assert trace.output.split('\n')[1:] == [
        ' 1  10.1.0.1  0.050 ms',
        ' 2  192.0.2.3  0.100 ms',
        ' 3  10.3.0.20  0.050 ms',
    ]
    from_router = await ev.call('probe.ping', {'host': 'r1', 'destination': '10.3.0.20', 'count': 1})
    assert ' 0% packet loss' in from_router.output


async def test_a_missing_return_route_breaks_replies_and_shows_in_traceroute(routed):
    ev = routed.evaluator()
    assert (await ev.call('route.delete', {'host': 'r3', 'to': '10.1.0.0/24'})).ok
    ping = await ev.call('probe.ping', {'host': 'client', 'destination': '10.3.0.20', 'count': 1})
    assert ping.data['reason'] == 'r3: no route to 10.1.0.10'
    trace = (await ev.call('probe.traceroute', {'host': 'client', 'destination': '10.3.0.20'})).output.split('\n')[1:]
    assert trace[0].endswith('10.1.0.1  0.050 ms') and trace[1].endswith('* * *') and len(trace) == 8
    assert not (await ev.call('route.delete', {'host': 'r3', 'to': '10.1.0.0/24'})).ok  # nothing left to delete
    assert (await ev.call('route.add', {'host': 'r3', 'to': '10.1.0.0/24', 'via': '192.0.2.1'})).ok
    assert (await routed.backend.http('client', 'GET', 'http://10.3.0.20/', None, 3)).status == 200


async def test_a_next_hop_must_be_on_a_connected_network(routed):
    result = await routed.evaluator().call('route.add', {'host': 'r3', 'to': '10.9.0.0/24', 'via': '10.8.0.1'})
    assert not result.ok and 'none of its networks' in result.output


async def test_a_blackhole_and_a_routing_loop_are_reported(routed):
    ev = routed.evaluator()
    await ev.call('route.add', {'host': 'r1', 'to': '10.3.0.0/25', 'via': 'blackhole'})
    ping = await ev.call('probe.ping', {'host': 'client', 'destination': '10.3.0.20', 'count': 1})
    assert ping.data['reason'] == 'r1: route 10.3.0.0/25 discards it (blackhole)'
    await ev.call('route.delete', {'host': 'r1', 'to': '10.3.0.0/25'})
    await ev.call('route.add', {'host': 'r1', 'to': '10.3.0.0/24', 'via': '192.0.2.4'})
    await ev.call('route.add', {'host': 'r4', 'to': '10.3.0.0/24', 'via': '192.0.2.1'})
    ping = await ev.call('probe.ping', {'host': 'client', 'destination': '10.3.0.20', 'count': 1})
    assert 'TTL exceeded' in ping.data['reason']


async def test_an_interface_set_down_loses_its_static_routes_as_on_linux(routed):
    ev = routed.evaluator()
    before = await ev.snapshot('r3')
    await ev.call('interface.set', {'host': 'r3', 'interface': 'r3-eth2', 'admin': 'down'})
    await ev.call('interface.set', {'host': 'r3', 'interface': 'r3-eth2', 'admin': 'up'})
    routes = (await ev.call('host.routes', {'host': 'r3'})).data['routes']
    assert not [r for r in routes if r['proto'] == 'static']
    assert (await routed.backend.http('client', 'GET', 'http://10.3.0.20/', None, 3)).status is None
    assert await ev.snapshot('r3') != before
    await ev.call('route.add', {'host': 'r3', 'to': '10.1.0.0/24', 'via': '192.0.2.1'})
    assert await ev.snapshot('r3') == before


async def test_the_route_missing_fault_is_injected_checked_and_repaired_by_its_owner(routed):
    from nasma.environment.faults import Fault, FaultSpec

    fault = Fault(
        FaultSpec(kind='route_missing', target=topo.Selector(node='r3'), params={'to': '10.1.0.0/24'}),
        routed.topology,
        0,
        None,
    )
    assert fault.owner == 'hosting'
    ev = routed.evaluator()
    await fault.inject(ev)
    assert await fault.is_active(ev)
    await ev.call('route.add', {'host': 'r3', 'to': '10.1.0.0/24', 'via': 'blackhole'})
    assert await fault.is_active(ev)  # a route to the network is not enough: it must lead back
    owner = routed.org_view('hosting')
    assert all([(await owner.call(c.operation, c.arguments)).ok for c in fault.repair_calls()])
    assert not await fault.is_active(ev)


def test_route_missing_refuses_a_route_the_topology_does_not_have(ixp):
    from nasma.environment.faults import Fault, FaultSpec

    with pytest.raises(ValueError, match=r'no static route to 10\.9\.0\.0/24'):
        Fault(
            FaultSpec(kind='route_missing', target=topo.Selector(node='r3'), params={'to': '10.9.0.0/24'}), ixp, 0, None
        )


async def test_a_routed_hosts_snapshot_holds_its_default_route(routed):
    ev = routed.evaluator()
    before = await ev.snapshot('amon')
    for admin in ('down', 'up'):
        await ev.call('interface.set', {'host': 'amon', 'interface': 'amon-eth0', 'admin': admin})
    assert await ev.snapshot('amon') != before


async def test_a_down_interface_carries_no_routes(routed):
    ev = routed.evaluator()
    await ev.call('interface.set', {'host': 'r3', 'interface': 'r3-eth2', 'admin': 'down'})
    routes = (await ev.call('host.routes', {'host': 'r3'})).data['routes']
    assert '192.0.2.0/24' not in {r['to'] for r in routes}
    assert not (await ev.call('route.add', {'host': 'r3', 'to': '10.1.0.0/24', 'via': '192.0.2.1'})).ok


async def test_a_static_route_cannot_replace_a_network_the_router_is_on(routed, ixp):
    result = await routed.evaluator().call('route.add', {'host': 'r3', 'to': '10.3.0.0/24', 'via': 'blackhole'})
    assert not result.ok and 'a network it is on' in result.output
    with pytest.raises(ValueError, match='would replace it'):
        topo.Topology.model_validate(
            edited(ixp, lambda t: t['routers']['r3']['routes'].append({'to': '10.3.0.0/24', 'via': 'blackhole'}))
        )


async def test_default_is_one_route_however_it_is_written(routed):
    ev = routed.evaluator()
    assert (await ev.call('route.add', {'host': 'r1', 'to': 'default', 'via': '192.0.2.3'})).ok
    assert (await ev.call('route.add', {'host': 'r1', 'to': '0.0.0.0/0', 'via': 'blackhole'})).ok
    defaults = [r for r in (await ev.call('host.routes', {'host': 'r1'})).data['routes'] if r['to'] == 'default']
    assert defaults == [{'to': 'default', 'via': 'blackhole', 'proto': 'static'}]


async def test_a_router_reaches_the_service_and_its_own_address(routed):
    assert (await routed.backend.http('r3', 'GET', 'http://10.3.0.20/', None, 3)).status == 200
    ev = routed.evaluator()
    assert (
        ' 0% packet loss' in (await ev.call('probe.ping', {'host': 'r3', 'destination': '10.3.0.1', 'count': 1})).output
    )
    unknown = await ev.call('probe.http', {'host': 'r1', 'url': 'http://example.test/'})
    assert unknown.ok and 'timed out' in unknown.output  # as from a host: there is no such address


async def test_a_flat_host_with_two_links_lists_both_and_traceroute_reads_as_before(small):
    raw = small.model_dump()
    raw['links'].append({'a': {'node': 'amon', 'port': 1}, 'b': {'node': 'f2', 'port': 9}})
    t = topo.Topology.model_validate(raw)
    backend = SimBackend(time_scale=0)
    await backend.up(t, Control())
    ev = Gateway(backend, t, EventBus('test')).evaluator()
    names = [i['name'] for i in (await ev.call('host.interfaces', {'host': 'amon'})).data['interfaces']]
    assert names == ['amon-eth0', 'amon-eth1']
    trace = await ev.call('probe.traceroute', {'host': 'client', 'destination': '172.16.250.20'})
    assert trace.output == ' 1  172.16.250.20  0.050 ms'
    await ev.call('port.set', {'switch': 'h1', 'port': 2, 'admin': 'down'})
    trace = await ev.call('probe.traceroute', {'host': 'client', 'destination': '172.16.250.20'})
    assert trace.output == ' 1  * * *\n 2  * * *\n 3  * * *'


async def test_denials_on_a_flat_topology_read_as_before(sim):
    assert (await sim.org_view('fabric').call('host.routes', {'host': 'f1'})).output == "'f1' is not a host"


@pytest.mark.parametrize(
    ('line', 'to'),
    [('10.3.0.20 via 192.0.2.3 dev r1-eth2 proto bgp', '10.3.0.20/32'), ('default via 10.1.0.1 dev c-eth0', 'default')],
)
def test_kernel_destinations_read_as_prefixes(line, to):
    from nasma.environment.backends.linux.operations import parse_routes

    assert parse_routes(line)[0]['to'] == to
