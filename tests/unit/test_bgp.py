"""The BGP model the simulator forwards by, and the FRR configuration and readings Mininet uses."""

import json

import pytest

from nasma.environment import bgp
from nasma.environment import topology as topo
from nasma.environment.access import Gateway
from nasma.environment.backends import Control
from nasma.environment.backends.linux import frr
from nasma.environment.backends.sim import SimBackend
from nasma.telemetry import EventBus

from ..conftest import CONFIGS


@pytest.fixture
def ixp() -> topo.Topology:
    """The exchange network with BGP (test_routing's ixp is the one with static routes)."""
    return topo.load(CONFIGS / 'topologies' / 'ixp.yaml')


@pytest.fixture
async def peering(ixp):
    backend = SimBackend(time_scale=0)
    await backend.up(ixp, Control())
    await backend.start_service('web', 'orders')
    yield Gateway(backend, ixp, EventBus('test'))
    await backend.down()


def settle(config, ixp, reachable=lambda *_: True) -> bgp.Table:
    return bgp.converge(config, bgp.sessions(config, ixp, reachable))


def best(table: bgp.Table, router: str) -> dict[str, tuple]:
    return {p: (r.next_hop, r.as_path) for p, r in table.best[router].items()}


# ---- the model ---------------------------------------------------------------------------------------
def test_routes_passed_on_at_the_exchange_keep_their_next_hop(ixp):
    table = settle(bgp.speakers(ixp), ixp)
    assert best(table, 'r3') == {
        '10.1.0.0/24': ('192.0.2.1', (65001,)),
        '10.3.0.0/24': (None, ()),
        '10.4.0.0/24': ('192.0.2.4', (65001, 65004)),  # through r1's session, but straight to r4
    }
    assert table.advertised['r1']['192.0.2.3'] == ['10.1.0.0/24', '10.4.0.0/24']  # not r3's own back to it


@pytest.mark.parametrize(
    'change',
    [
        lambda c: setattr(c['r3'].peers['192.0.2.1'], 'admin', 'down'),
        lambda c: setattr(c['r1'].peers['192.0.2.3'], 'asn', 65099),  # r1 expects another AS
        lambda c: c['r3'].peers.pop('192.0.2.1'),  # r3 no longer peers with r1
    ],
)
def test_a_session_needs_both_sides_configured_and_up(ixp, change):
    config = bgp.speakers(ixp)
    change(config)
    table = settle(config, ixp)
    assert '10.3.0.0/24' not in table.best['r1'] and '10.1.0.0/24' not in table.best['r3']
    assert '10.4.0.0/24' in table.best['r1']  # the other session is untouched


def test_a_session_the_network_does_not_let_through_stays_down(ixp):
    table = settle(bgp.speakers(ixp), ixp, lambda router, _, neighbor, __: {router, neighbor} != {'r1', 'r4'})
    assert '10.4.0.0/24' not in table.best['r1'] and '10.4.0.0/24' not in table.best['r3']


def test_a_filter_refuses_the_prefix_and_everything_inside_it(ixp):
    config = bgp.speakers(ixp)
    config['r1'].peers['192.0.2.3'].deny_in.append('10.0.0.0/8')
    table = settle(config, ixp)
    assert '10.3.0.0/24' not in table.best['r1']
    assert len(table.received['r1']['192.0.2.3']) == 1 and table.accepted['r1']['192.0.2.3'] == []
    config['r1'].peers['192.0.2.3'].deny_in = ['10.3.0.0/25']  # a more-specific one refuses nothing broader
    assert '10.3.0.0/24' in settle(config, ixp).best['r1']


def test_the_shorter_as_path_wins_and_ties_go_to_the_lowest_router_id(ixp):
    config = bgp.speakers(ixp)
    config['r4'].announce.append('10.3.0.0/24')  # hosting_b also announces hosting's network
    table = settle(config, ixp)
    assert table.best['r1']['10.3.0.0/24'].next_hop == '192.0.2.3'  # router id 10.3.0.1 < 10.4.0.1
    config['r3'].router_id = '10.9.0.1'
    assert settle(config, ixp).best['r1']['10.3.0.0/24'].next_hop == '192.0.2.4'


def test_a_route_holding_the_receivers_own_as_is_refused(ixp):
    config = bgp.speakers(ixp)
    config['r4'].asn = 65003  # same AS as r3: r3 must refuse what came through r4
    config['r1'].peers['192.0.2.4'].asn = 65003
    table = settle(config, ixp)
    assert '10.4.0.0/24' not in table.best['r3'] and '10.4.0.0/24' in table.best['r1']


# ---- the simulator ------------------------------------------------------------------------------------
async def test_bgp_on_the_simulator_needs_its_tcp_connection_through_the_exchange(peering):
    ev = peering.evaluator()
    drop = {'priority': 50000, 'match': {'protocol': 'tcp', 'tcp_dst': 179}, 'actions': ['drop'], 'cookie': '0xb6'}
    assert (await ev.call('flow.add', {'switch': 'f2', 'flow': drop})).ok
    states = {n['neighbor']: n['state'] for n in (await ev.call('bgp.summary', {'host': 'r1'})).data['neighbors']}
    assert states == {'192.0.2.3': 'down', '192.0.2.4': 'down'}
    flows = (await ev.call('switch.flows', {'switch': 'f2', 'cookie': '0xb6'})).data['flows']
    assert flows[0]['packets'] == 0  # checking sessions counts no packets
    assert (await ev.call('flow.delete', {'switch': 'f2', 'cookie': '0xb6'})).ok
    rule = {'chain': 'INPUT', 'protocol': 'tcp', 'source': '192.0.2.1', 'action': 'DROP'}  # every r1 segment
    assert (await ev.call('firewall.add', {'host': 'r3', 'rule': rule})).ok
    states = {n['neighbor']: n['state'] for n in (await ev.call('bgp.summary', {'host': 'r1'})).data['neighbors']}
    assert states == {'192.0.2.3': 'down', '192.0.2.4': 'established'}


async def test_bgp_operations_are_offered_only_on_routers_that_run_bgp(peering):
    names = {s.name for s in peering.org_view('access').specs()}
    assert {'bgp.summary', 'bgp.filter.add', 'route.add'} <= names
    flat = topo.load(CONFIGS / 'topologies' / 'ixp-static.yaml')
    static = Gateway(peering.backend, flat, peering.bus)
    assert not {n for n in (s.name for s in static.org_view('access').specs()) if n.startswith('bgp.')}
    denied = await peering.org_view('access').call('bgp.summary', {'host': 'amon'})
    assert denied.denied_by == 'safety' and "'amon' is not a router that runs BGP" in denied.output


@pytest.mark.parametrize(
    ('kind', 'target', 'params'),
    [
        ('bgp_session_down', 'r3', {'neighbor': '192.0.2.1'}),
        ('bgp_prefix_filtered', 'r1', {'neighbor': '192.0.2.3', 'prefix': '10.3.0.0/24'}),
        ('bgp_hijack', 'r4', {'prefix': '10.3.0.0/25'}),
    ],
)
async def test_each_bgp_fault_breaks_the_service_and_its_owner_repairs_it(peering, kind, target, params):
    from nasma.environment.faults import Fault, FaultSpec

    fault = Fault(FaultSpec(kind=kind, target=topo.Selector(node=target), params=params), peering.topology, 0, None)
    ev, backend = peering.evaluator(), peering.backend
    await fault.inject(ev)
    assert await fault.is_active(ev)
    assert (await backend.http('client', 'GET', 'http://10.3.0.20/', None, 3)).status is None
    owner = peering.org_view(fault.owner)
    assert all([(await owner.call(c.operation, c.arguments)).ok for c in fault.repair_calls()])
    assert not await fault.is_active(ev)
    assert (await backend.http('client', 'GET', 'http://10.3.0.20/', None, 3)).status == 200


@pytest.mark.parametrize(
    ('kind', 'target', 'params', 'error'),
    [
        ('bgp_session_down', 'r3', {'neighbor': '192.0.2.4'}, 'no BGP neighbor'),
        ('bgp_prefix_filtered', 'r1', {'neighbor': '192.0.2.3', 'prefix': '192.168.0.0/16'}, 'already refuses'),
        ('bgp_hijack', 'r4', {'prefix': '10.4.0.0/24'}, 'already announces'),
    ],
)
def test_bgp_faults_refuse_what_the_topology_makes_meaningless(ixp, kind, target, params, error):
    from nasma.environment.faults import Fault, FaultSpec

    with pytest.raises(ValueError, match=error):
        Fault(FaultSpec(kind=kind, target=topo.Selector(node=target), params=params), ixp, 0, None)


# ---- FRR ---------------------------------------------------------------------------------------------
def test_the_frr_configuration_reads_back_as_the_same_speaker(ixp):
    speaker = bgp.speakers(ixp)['r1']
    speaker.peers['192.0.2.3'].admin = 'down'
    speaker.peers['192.0.2.4'].deny_out = ['10.1.0.0/25', '10.1.0.9/32']
    conf = frr.bgpd_conf(speaker)
    assert 'no bgp ebgp-requires-policy' in conf and 'bgp bestpath compare-routerid' in conf
    assert '  maximum-paths 1' in conf  # one best path per prefix, as the model has
    assert 'ip prefix-list in-192.0.2.3 seq 5 deny 172.16.0.0/12 le 32' in conf
    assert 'deny 10.1.0.9/32\n' in conf  # a /32 has nothing inside it to add
    assert frr.parse(conf) == speaker
    assert frr.parse('hostname r1\n') is None


def test_frr_json_reads_as_the_models_rows():
    table = {
        'routes': {
            '10.3.0.0/24': [
                {
                    'valid': True,
                    'bestpath': True,
                    'path': '65003',
                    'peerId': '192.0.2.3',
                    'nexthops': [{'ip': '192.0.2.3'}],
                }
            ],
            '10.1.0.0/24': [
                {'valid': True, 'bestpath': True, 'path': '', 'peerId': '(unspec)', 'nexthops': [{'ip': '0.0.0.0'}]}
            ],
        }
    }
    assert frr.routes(json.dumps(table)) == [
        {'prefix': '10.1.0.0/24', 'next_hop': None, 'as_path': [], 'neighbor': None, 'best': True},
        {'prefix': '10.3.0.0/24', 'next_hop': '192.0.2.3', 'as_path': [65003], 'neighbor': '192.0.2.3', 'best': True},
    ]
    summary = {
        'peers': {'192.0.2.3': {'state': 'Established', 'pfxRcd': 1, 'pfxSnt': 2}, '192.0.2.4': {'state': 'Active'}}
    }
    assert frr.states(json.dumps(summary), {'192.0.2.3': 1}) == {
        '192.0.2.3': {'state': 'established', 'received': 1, 'accepted': 1, 'advertised': 2},
        '192.0.2.4': {'state': 'down', 'received': 0, 'accepted': 0, 'advertised': 0},
    }
    assert frr.received_count('{"totalPrefixCounter": 3}') == 3 and frr.routes('% no BGP') == []


async def test_a_session_is_up_on_both_sides_when_either_can_connect(peering):
    ev = peering.evaluator()
    rule = {'chain': 'INPUT', 'protocol': 'tcp', 'dport': 179, 'action': 'DROP'}  # r1 cannot open it; r3 can
    await ev.call('firewall.add', {'host': 'r3', 'rule': rule})
    r1 = {n['neighbor']: n['state'] for n in (await ev.call('bgp.summary', {'host': 'r1'})).data['neighbors']}
    r3 = {n['neighbor']: n['state'] for n in (await ev.call('bgp.summary', {'host': 'r3'})).data['neighbors']}
    assert r1['192.0.2.3'] == r3['192.0.2.1'] == 'established'


async def test_complete_loss_on_the_peering_path_takes_the_session_down(peering):
    ev = peering.evaluator()
    await ev.call('qdisc.set', {'switch': 'f2', 'interface': 'f2-eth2', 'loss_pct': 100})
    states = {n['neighbor']: n['state'] for n in (await ev.call('bgp.summary', {'host': 'r1'})).data['neighbors']}
    assert states['192.0.2.3'] == 'down'


async def test_default_is_announced_as_0_0_0_0_0_and_an_unknown_neighbor_fails(peering):
    ev = peering.evaluator()
    assert (await ev.call('bgp.announce.add', {'host': 'r4', 'prefix': 'default'})).ok
    assert '0.0.0.0/0' in (await ev.call('bgp.summary', {'host': 'r4'})).data['announce']
    missing = await ev.call('bgp.neighbor.set', {'host': 'r4', 'neighbor': '192.0.2.9', 'admin': 'up'})
    assert missing.denied_by == 'safety' and missing.output == 'r4 has no BGP neighbor 192.0.2.9 (neighbors: 192.0.2.1)'


def test_a_router_id_must_be_an_address():
    with pytest.raises(ValueError, match='not an IPv4 address'):
        topo.Bgp(router_id='r1')
