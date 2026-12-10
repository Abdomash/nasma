import pytest
import yaml

from nasma.environment import topology as topo
from nasma.environment import workloads
from nasma.environment.topology import Selector
from nasma.environment.workloads.flows import Flows
from nasma.environment.workloads.orders import Orders
from nasma.environment.workloads.social.workload import Social
from nasma.runner.config import Scenario, load_experiment

from ..conftest import CONFIGS, is_tree


def test_the_small_tree_is_a_tree_with_four_organizations(small):
    assert is_tree(small)
    assert small.operating_orgs() == ['access', 'fabric', 'hosting', 'hosting_b']
    assert small.operated('fabric') == ['f1', 'f2', 'fmon']
    assert set(small.operated('native')) == set(small.nodes) - {'client'}
    assert small.org_of('client') is None


def test_selectors_resolve_roles_links_and_ports(small):
    assert [t.node for t in small.select(Selector(role='core'))] == ['f1', 'f2']
    assert str(small.select(Selector(link=('a1', 'f1')))[0]) == 'a1:3'
    assert small.select(Selector(link=('f2', 'f1')))[0].interface == 'f2-eth1'
    assert small.select(Selector(port='h1:2'))[0].port == 2
    assert [t.node for t in small.select(Selector(org='hosting', kind='host'))] == ['web']
    with pytest.raises(ValueError, match='matches nothing'):
        small.select(Selector(role='spine'))
    with pytest.raises(ValueError, match='no link'):
        small.select(Selector(link=('a1', 'h1')))


def test_an_organization_sees_its_nodes_and_the_links_that_touch_them(small):
    text = small.describe('access', 'standalone')
    assert 'a1: switch' in text and 'amon: host' in text
    assert 'f2' not in text.split('Links:')[0]
    assert 'a1-eth3 <-> f1-eth1' in text  # the boundary link is visible
    assert 'f1-eth3 <-> f2-eth1' not in text  # the fabric's internal link is not


def test_an_agent_in_a_team_sees_the_nodes_it_operates_and_the_ones_it_reads(small):
    text = small.describe('fabric', 'standalone', nodes=['fmon'], reads=['f1'])
    operates, reads = text.split('read but not change')
    assert 'fmon: host' in operates and 'f1: switch' not in operates and 'f1: switch' in reads
    assert 'f2: switch' not in text and 'f1-eth3 <-> f2-eth1' in text  # f1's links show, f2 itself does not
    assert 'other agents of your organization' in text
    assert 'You operate no nodes yourself.' in small.describe('fabric', 'standalone', nodes=[], reads=['f1'])
    assert 'operated by another agent of your organization' in small.describe('hosting', 'standalone', nodes=['h1'])


def test_generators_build_valid_topologies():
    chain = topo.from_dict(
        {
            'name': 'c',
            'generator': 'chain',
            'orgs': {o: {'description': o} for o in 'abc'},
            'params': {'orgs': ['a', 'b', 'c'], 'switches_per_org': 2},
        }
    )
    assert is_tree(chain) and chain.customer == 'client' and chain.org_of('web') == 'c'
    spine = topo.from_dict(
        {
            'name': 'ls',
            'generator': 'leaf_spine',
            'orgs': {o: {'description': o} for o in ('core', 'x', 'y')},
            'params': {'spines': 2, 'leaves': 2, 'spine_org': 'core', 'leaf_orgs': ['x', 'y']},
        }
    )
    assert not is_tree(spine)
    assert [t.node for t in spine.select(Selector(role='spine'))] == ['s1', 's2']


def test_bad_topologies_are_refused():
    base = {
        'name': 'bad',
        'orgs': {'a': {'description': 'a'}},
        'switches': {'s1': {'org': 'a'}},
        'hosts': {'h': {'ip': '10.0.0.1'}},
        'links': [['h', 's1']],
    }
    with pytest.raises(ValueError, match='outside'):
        topo.from_dict(base)
    with pytest.raises(ValueError, match='unknown organization'):
        topo.from_dict({**base, 'subnet': '10.0.0.0/8', 'switches': {'s1': {'org': 'zz'}}})
    with pytest.raises(ValueError, match='unknown node'):
        topo.from_dict({**base, 'subnet': '10.0.0.0/8', 'links': [['h', 's9']]})


def test_a_loop_is_found_wherever_it_is(small):
    assert small.loop() is None
    mobile = topo.load(CONFIGS / 'topologies' / 'mobile.yaml')
    assert mobile.loop() is not None and not is_tree(mobile)
    raw = small.model_dump()
    raw['links'].append({'a': {'node': 'f1', 'port': 9}, 'b': {'node': 'f2', 'port': 9}})  # a second f1-f2 link
    assert topo.Topology.model_validate(raw).loop() is not None


def test_a_dual_homed_host_closes_no_loop(small):
    raw = small.model_dump()
    raw['links'].append({'a': {'node': 'amon', 'port': 1}, 'b': {'node': 'f2', 'port': 9}})  # amon also on f2
    raw['links'].append({'a': {'node': 'web', 'port': 1}, 'b': {'node': 'h1', 'port': 9}})  # web twice on h1
    assert topo.Topology.model_validate(raw).loop() is None  # hosts do not forward frames
    spine = topo.from_dict(
        {
            'name': 'ls',
            'generator': 'leaf_spine',
            'params': {'spine_org': 'x', 'leaf_orgs': ['x'] * 4},
            'orgs': {'x': {'description': 'x'}},
        }
    )
    assert spine.loop() is not None


@pytest.mark.parametrize(
    'selector',
    [
        {'kind': 'swich'},
        {'port': 'f1:1', 'org': 'nobody'},
        {'port': 'f1:1', 'first': True},
        {'link': ['a1', 'f1'], 'node': 'f2'},
        {'link': ['a1', 'f1'], 'role': 'core'},
    ],
)
def test_selectors_that_would_select_the_wrong_thing_are_refused(selector):
    with pytest.raises(ValueError):
        Selector.model_validate(selector)


def test_a_misspelled_kind_fails_the_scenario():
    with pytest.raises(ValueError, match='swich'):
        Scenario.model_validate(
            {
                'name': 's',
                'triggers': [{'kind': 'ticket'}],
                'faults': [{'kind': 'device_down', 'target': {'kind': 'swich'}}],
            }
        )


@pytest.mark.parametrize(
    ('change', 'what'),
    [
        (lambda d: d['hosts']['amon'].update(ip=d['hosts']['client']['ip']), 'same IP'),
        (lambda d: d['hosts']['amon'].update(mac=d['hosts']['client']['mac'].upper()), 'same MAC'),
        (lambda d: d['switches']['f1'].update(dpid=d['switches']['a1']['dpid']), 'same dpid'),
    ],
)
def test_two_nodes_with_one_address_are_refused(small, change, what):
    raw = small.model_dump()
    change(raw)
    with pytest.raises(ValueError, match=what):
        topo.Topology.model_validate(raw)


def test_the_prompt_names_the_service_port():
    raw = topo.load(CONFIGS / 'topologies' / 'small-tree.yaml').model_dump()
    text = topo.Topology.model_validate({**raw, 'service_port': 8081}).describe('access', 'standalone')
    assert 'http://172.16.250.20:8081/ (TCP port 8081) on web, operated by hosting' in text


def test_every_organization_is_told_every_endpoint_the_workloads_score():
    exp, paths = load_experiment(CONFIGS / 'experiments' / 'mobile-tickets.yaml')
    mobile = paths.topology(exp.topology)
    built = [workloads.create(spec, mobile) for spec in exp.workloads or []]
    scored = {
        *(w.origin_url for w in built if isinstance(w, Social)),
        *(w.edge_url for w in built if isinstance(w, Social)),
        *(w.url for w in built if isinstance(w, Orders)),
        *(f'{w.server_ip} port {w.port}' for w in built if isinstance(w, Flows)),
    }
    assert len(scored) == 4
    endpoints = [e for w in built for e in w.endpoints()]
    for org in mobile.operating_orgs():
        services = [line for line in mobile.describe(org, 'x', endpoints=endpoints).splitlines() if 'Service' in line]
        for address in scored:
            assert any(address in line for line in services), (org, address)
        assert any('UDP traffic' in line for line in services)


def test_a_nodes_selector_refuses_a_name_the_topology_lacks(small):
    with pytest.raises(ValueError, match="no node 'f9'"):
        small.select(Selector(nodes=['f1', 'f9']))


@pytest.mark.parametrize(
    ('generator', 'params'),
    [
        ('leaf_spine', {'spinez': 3, 'spine_org': 's', 'leaf_orgs': ['a', 'b', 'c', 'd']}),
        ('chain', {'orgs': ['a', 'b'], 'switches_per_orgs': 3}),
        ('campus', {'buildings': 2, 'floorz': 3}),
    ],
)
def test_a_generator_refuses_a_parameter_it_does_not_take(generator, params):
    with pytest.raises(ValueError, match=f"{generator}: unknown parameter '(spinez|switches_per_orgs|floorz)'"):
        topo.from_dict({'name': 't', 'generator': generator, 'params': params})


def test_a_generator_names_a_parameter_it_needs_and_was_not_given():
    params = {'spines': 2, 'leaves': 2, 'leaf_orgs': ['a', 'b']}
    with pytest.raises(ValueError, match="leaf_spine: missing parameter 'spine_org'"):
        topo.from_dict({'name': 't', 'generator': 'leaf_spine', 'params': params})


def test_leaf_spine_host_names_never_collide():
    orgs = [f'o{j}' for j in range(11)]
    t = topo.from_dict(
        {
            'name': 't',
            'orgs': {o: {'description': o} for o in ['s', *orgs]},
            'generator': 'leaf_spine',
            'params': {'leaves': 11, 'hosts_per_leaf': 12, 'spine_org': 's', 'leaf_orgs': orgs},
        }
    )
    assert len(t.hosts) == 132 and 'h0112' in t.hosts and 'h1102' in t.hosts


def test_reserved_and_unmodelled_things_are_refused(small):
    raw = small.model_dump()
    with pytest.raises(ValueError, match="'native' is a reserved word"):
        topo.Topology.model_validate({**raw, 'orgs': {**raw['orgs'], 'native': {'description': 'x'}}})
    with pytest.raises(ValueError, match='dpid'):
        topo.Switch(org='a', dpid='zz')
    assert topo.Switch(org='a', dpid='1A').device_id == 'of:000000000000001a'
    ixp = yaml.safe_load((CONFIGS / 'topologies' / 'ixp.yaml').read_text())
    ixp['routers']['r3']['bgp']['neighbors'].append({'ip': '192.0.2.4', 'asn': 65003})
    with pytest.raises(ValueError, match='iBGP is not modelled'):
        topo.from_dict(ixp)
