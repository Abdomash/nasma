"""The campus generator, its shipped files, and the chain generator's names at large sizes."""

import subprocess
import sys
from collections import Counter

import pytest

from nasma.environment import topology as topo
from nasma.runner import roster
from nasma.runner.config import Paths

from ..conftest import CONFIGS, ROOT, connected, is_tree


def campus(**params) -> topo.Topology:
    return topo.from_dict({'name': 'c', 'generator': 'campus', 'params': {'buildings': 3, **params}})


@pytest.mark.parametrize(('name', 'switches', 'orgs'), [('campus-10', 244, 13), ('campus-20', 484, 23)])
def test_the_shipped_campuses_have_their_sizes(name, switches, orgs):
    for variant in (name, f'{name}-tree'):
        t = Paths(CONFIGS).topology(variant)
        assert len(t.switches) == switches and len(t.orgs) == orgs == len(t.operating_orgs())
        assert len(t.hosts) == 3 * (orgs - 3) + 1  # a monitoring host and two users per building, and web
        assert (t.loop() is None) == variant.endswith('-tree') and connected(t)


@pytest.mark.parametrize(
    ('params', 'names'),
    [
        ({'buildings': 120, 'access_per_building': 4, 'users_per_building': 3}, ['b001a01', 'b120d2', 'b120mon']),
        ({'access_per_building': 110, 'distribution_per_building': 12}, ['b01a001', 'b03a110', 'b03d01', 'b03d12']),
    ],
)
def test_names_are_unique_and_interfaces_fit_linux(params, names):
    t = campus(**params)
    per = params.get('distribution_per_building', 2) + params['access_per_building']
    assert len(t.switches) == 4 + params.get('buildings', 3) * per  # names that collided would have merged
    assert all(n in t.nodes for n in names)
    assert max(len(i) for n in t.nodes for i in t.interfaces(n)) <= 15
    assert len({h.ip for h in t.hosts.values()}) == len(t.hosts)


def test_each_building_is_an_organization_that_operates_its_own_switches_and_monitor():
    t = campus()
    assert t.operating_orgs() == ['isp', 'central', 'datacenter', 'bldg01', 'bldg02', 'bldg03']
    assert t.operated('central') == ['core1', 'core2'] and t.operated('datacenter') == ['dc1', 'web']
    b2 = t.operated('bldg02')
    assert b2[:2] == ['b02d1', 'b02d2'] and len(b2) == 2 + 22 + 1 and 'b02mon' in b2
    assert t.org_of('b02u1') is None and t.customer == 'b01u1' and t.service == 'web'
    assert t.hosts['b02u1'].ip == '172.16.2.10' and t.hosts['b02mon'].ip == '172.16.2.2'
    assert t.hosts['web'].ip == '172.16.250.20'
    assert t.resolve_org('@customer-edge') == 'bldg01' and t.resolve_org('@service') == 'datacenter'
    assert "(the customer's building)" in t.orgs['bldg01'].description
    assert '172.16.2.10' in t.orgs['bldg02'].ticket


def test_floors_group_the_access_switches():
    t = campus()
    access = [t.switches[n] for n in t.operated('bldg02') if t.switches.get(n) and t.switches[n].role == 'access']
    floors = Counter(s.label.split('floor ')[1] for s in access)
    assert sorted(floors.values()) == [5, 5, 6, 6] and set(floors) == {
        '1 access switch',
        '2 access switch',
        '3 access switch',
        '4 access switch',
    }


def test_dual_homing_links_every_switch_to_both_switches_above_it():
    t = campus()
    up = {n: {e.node for _, e in t.neighbors(n) if e.node in t.switches} for n in t.switches}
    assert {'core1', 'core2'} <= up['b03d2'] and {'core1', 'core2'} <= up['dc1'] and {'core1', 'core2'} <= up['isp1']
    assert up['b03a17'] == {'b03d1', 'b03d2'}
    assert 'core2' in up['core1'] and t.loop() is not None and not is_tree(t)


def test_the_tree_variant_gives_each_switch_one_uplink():
    t = campus(dual_homed=False)
    assert is_tree(t) and t.loop() is None
    up = {n: {e.node for _, e in t.neighbors(n) if e.node in t.switches} for n in t.switches}
    assert up['b03a01'] == {'b03d1'} and up['b03a02'] == {'b03d2'}
    assert 'core1' in up['b03d1'] and 'core2' in up['b03d2'] and 'core1' in up['dc1']


@pytest.mark.parametrize(
    'params',
    [{'buildings': 0}, {'buildings': 250}, {'customer_building': 4}, {'subnet': '10.0.0.0/24'}, {'floors': 3}],
)
def test_bad_campus_parameters_are_refused(params):
    with pytest.raises((ValueError, TypeError)):
        campus(**params)


def test_chain_names_stay_short_unless_they_would_collide():
    def chain(orgs: list[str], per_org: int) -> topo.Topology:
        return topo.from_dict(
            {
                'name': 'c',
                'generator': 'chain',
                'orgs': {o: {'description': o} for o in orgs},
                'params': {'orgs': orgs, 'switches_per_org': per_org},
            }
        )

    short = chain(['isp', 'metro', 'cloud'], 2)
    assert list(short.switches) == ['i11', 'i12', 'm21', 'm22', 'c31', 'c32']  # the names episode ids were made with
    many = [f'x{i}' for i in range(20)]  # one initial: x1 + 12 and x11 + 2 would both be x112
    long = chain(many, 25)
    assert len(long.switches) == 500 and 'x0112' in long.switches and 'x1102' in long.switches


def test_the_campus_teams_fit_and_give_every_building_a_manager_and_its_floors():
    paths = Paths(CONFIGS)
    for name in ('campus-10', 'campus-20'):
        for variant in (name, f'{name}-tree'):
            members = roster.build('teams', paths.teams(name), paths.topology(variant))
            buildings = int(name.split('-')[1])
            assert len(members) == buildings * 5 + 3 + 2  # buildings, central and its two, datacenter, isp
    b = {m.id: m for m in roster.build('teams', paths.teams('campus-20'), paths.topology('campus-20'))}
    assert b['bldg07'].nodes == ('b07d1', 'b07d2', 'b07mon') and b['bldg07'].access == 'none'
    assert b['bldg07/floor-2'].nodes[0] == 'b07a07' and b['central'].nodes == ()


def test_the_campus_teams_and_monitors_are_what_the_script_writes():
    done = subprocess.run(
        [sys.executable, 'scripts/campus_configs.py', '--check'], cwd=ROOT, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
