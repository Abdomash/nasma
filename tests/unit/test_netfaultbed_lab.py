"""Routers on the testbed: `lab up`, which builds them, and the backend that runs BGP faults on them."""

import subprocess
import sys

import pytest

from nasma.environment import bgp
from nasma.environment import topology as topo
from nasma.environment.backends.linux import frr
from nasma.environment.operations import OPERATIONS, Flow
from nasma.environment.workloads import order_service
from nasma.integrations import netfaultbed
from nasma.integrations.netfaultbed import journal
from nasma.integrations.netfaultbed.backend import NetFaultBedBackend
from nasma.integrations.netfaultbed.lab import FRR_DIR, Lab, LabError, in_use, inside, lab_nodes, plan, teardown, wiring
from nasma.integrations.netfaultbed.settings import Ssh
from nasma.integrations.netfaultbed.shell import SshShell

from ..fixtures.fake_netfaultbed import TOKEN, FakeMachines, FakeTestbed, Server, onos_links

netfaultbed.register()

ADDRESSES = {'m1': '203.0.113.11', 'm2': '203.0.113.12'}


def router(n: int, peer: int, ref: str) -> dict:
    return {
        'org': 'isp' if n == 1 else 'hosting',
        'ref': ref,
        'interfaces': [
            {'port': 1, 'ip': f'10.{n}.0.1/24', 'mac': f'02:00:00:00:0{n}:01'},
            {'port': 2, 'ip': f'192.0.2.{n}/24', 'mac': f'02:00:00:00:0{n}:02'},
        ],
        'bgp': {'announce': [f'10.{n}.0.0/24'], 'neighbors': [{'ip': f'192.0.2.{peer}', 'asn': 65000 + peer}]},
    }


# Two members of an exchange, each a router and a host on its own machine, peering across two physical switches.
ROUTED = {
    'name': 'lab',
    'customer': 'c1',
    'service': 'w2',
    'private_dirs': [],
    'orgs': {
        'isp': {'description': 'the ISP', 'asn': 65001},
        'hosting': {'description': 'the hosting provider', 'asn': 65002},
        'exchange': {'description': 'the exchange'},
    },
    'switches': {
        'S1': {'org': 'exchange', 'dpid': '00000000000000a1', 'ref': 'S1', 'carries_other_traffic': True},
        'S2': {'org': 'exchange', 'dpid': '00000000000000a2', 'ref': 'S2', 'carries_other_traffic': True},
        's11': {'org': 'isp', 'dpid': '0000000000000011', 'ref': 'm1:s11', 'carries_other_traffic': True},
        's21': {'org': 'hosting', 'dpid': '0000000000000021', 'ref': 'm2:s21', 'carries_other_traffic': True},
    },
    'routers': {'r1': router(1, 2, 'm1:r1'), 'r2': router(2, 1, 'm2:r2')},
    'hosts': {
        'c1': {
            'ip': '10.1.0.10',
            'gateway': '10.1.0.1',
            'mac': '02:00:00:00:01:00',
            'role': 'customer',
            'ref': 'm1:c1',
        },
        'w2': {
            'org': 'hosting',
            'ip': '10.2.0.20',
            'gateway': '10.2.0.1',
            'mac': '02:00:00:00:02:00',
            'role': 'service',
            'ref': 'm2:w2',
        },
    },
    'links': [
        ['c1', 'r1:1'],
        ['r1:2', 's11:100'],
        ['s11', 'S1:12'],
        ['S1:8', 'S2:7'],
        ['S2:12', 's21'],
        ['s21:100', 'r2:2'],
        ['r2:1', 'w2'],
    ],
}


@pytest.fixture
def routed(monkeypatch, tmp_path):
    t = topo.from_dict(ROUTED)
    machines = FakeMachines(t, ADDRESSES)
    machines.running = {r: frr.bgpd_conf(s) for r, s in bgp.speakers(t).items()}
    waited = []  # the fake machines run no BGP: record that setup waits for it instead
    monkeypatch.setattr(NetFaultBedBackend, '_wait_for_bgp', lambda self, speakers, timeout=60: waited.append(speakers))
    monkeypatch.setenv('NETFAULTBED_TOKEN', TOKEN)
    monkeypatch.setattr(journal, 'STATE', tmp_path / 'netfaultbed.json')
    with Server(FakeTestbed({s.device_id: t.ports(n) for n, s in t.switches.items()}, [], links=onos_links(t))) as url:
        options = {
            'settings': str(tmp_path / 'no-settings.local.yaml'),  # never the developer's own settings file
            'orchestrator': url,
            'onos': f'{url}/onos/v1',
            'ssh': {'user': 'nasma', 'machines': ADDRESSES},
            'frr_dir': FRR_DIR,
        }
        yield t, machines, {**options, 'shell_runner': machines}, waited


def params(operation, **arguments):
    return OPERATIONS[operation].params.model_validate(arguments)


def test_the_lab_builds_routers_and_their_hosts_next_to_the_software_switches():
    t = topo.from_dict(ROUTED)
    assert lab_nodes(t) == ['r1', 'r2', 'c1', 'w2']
    assert plan(t)['m1'] == {
        'nodes': ['r1', 'c1'],
        'ports': [['s11', 's11-eth100']],
        'interfaces': ['c1-eth0', 'r1-eth1', 'r1-eth2', 's11-eth100'],
        'macs': ['02:00:00:00:01:02'],  # only the interface on the software switch reaches ONOS
    }
    assert wiring(t, {'r1': 11, 'c1': 12, 'r2': 21, 'w2': 22})['m1'] == [
        'ip link add c1-eth0 type veth peer name r1-eth1',
        'ip link set c1-eth0 netns 12',
        'ip link set r1-eth1 netns 11',
        'ip link add r1-eth2 type veth peer name s11-eth100',
        'ip link set r1-eth2 netns 11',
        'ip link set s11-eth100 up',
        'ovs-vsctl add-port s11 s11-eth100 -- set interface s11-eth100 ofport_request=100',
    ]
    assert inside(t, 'c1') == [
        'ip link set lo up',
        'ip link set dev c1-eth0 address 02:00:00:00:01:00',
        'ip addr add 10.1.0.10/24 dev c1-eth0',
        'ip link set c1-eth0 up',
        'ip route replace default via 10.1.0.1 proto static',
    ]
    router_setup = inside(t, 'r1')
    assert router_setup[:3] == ['ip link set lo up', 'ip link set r1-eth1 up', 'ip link set r1-eth2 up']
    assert 'sysctl -qw net.ipv4.ip_forward=1' in router_setup


def test_a_lab_link_stays_on_one_machine():
    for far in ('S1:13', 'r2:3'):  # a physical switch, a router on another machine
        raw = {**ROUTED, 'links': [*ROUTED['links'], ['r1:3', far]]}
        raw['routers'] = {**ROUTED['routers'], 'r1': router(1, 2, 'm1:r1')}
        raw['routers']['r1']['interfaces'].append({'port': 3, 'ip': '198.51.100.1/24'})
        if far.startswith('r2'):
            raw['routers']['r2'] = router(2, 1, 'm2:r2')
            raw['routers']['r2']['interfaces'].append({'port': 3, 'ip': '198.51.100.2/24'})
        with pytest.raises(ValueError, match='one machine'):
            plan(topo.from_dict(raw))


def test_teardown_kills_only_the_lab_holders():
    commands = teardown({'nodes': ['c1'], 'ports': [['s11', 's11-eth100']], 'interfaces': ['s11-eth100']})
    assert commands[0] == r"pkill -9 -f 'time\.sleep.*mininet:c1$'"  # never a testbed host's shell
    assert 'ovs-vsctl --if-exists del-port s11 s11-eth100' in commands and commands[-2] == 'rm -rf /run/nasma-lab'
    assert teardown({}) == ['rm -rf /run/nasma-lab', 'true']  # nothing was up: safe to run again


def test_lab_up_refuses_a_node_whose_name_a_process_already_holds():
    # a testbed host of that name: the backend would enter its namespace (run here, unprivileged)
    other = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', 'mininet:nasma-test-c1'])
    try:
        state = {'nodes': ['nasma-test-c1', 'nasma-test-r1'], 'interfaces': ['nasma-test-eth0', 'lo']}
        found = subprocess.run(['sh', '-c', in_use(state)], capture_output=True, text=True, check=True).stdout.split()
        assert found == ['lo', 'mininet:nasma-test-c1']
    finally:
        other.kill()
        other.wait()


async def test_lab_up_and_down_run_in_order_through_the_shell(routed):
    t, machines, options, _ = routed
    lab = Lab(t, **options)
    assert 'r1, r2, c1, w2' in await lab.up()
    sequence = [' '.join(c) for m, c in machines.commands if m == 'm1']
    state = next(i for i, c in enumerate(sequence) if 'state.json' in c)
    holder = next(i for i, c in enumerate(sequence) if 'mininet:r1' in c and 'mnexec -cdn' in c)
    veth = next(i for i, c in enumerate(sequence) if 'type veth' in c)
    assert state < holder < veth
    pid = machines.pids[('m1', 'r1')]
    assert any(f'{frr.DAEMONS}/zebra' in c[-1] for _, c in machines.ran('mnexec', '-a', str(pid)))  # in r1
    assert 'router bgp 65001' in machines.files[('m1', f'{FRR_DIR}/r1/bgpd.conf')]

    assert await Lab(None, **options).down() == 'removed the lab from m1, m2'
    assert any(r"pkill -9 -f 'time\.sleep.*mininet:r1$'" in c[-1] for m, c in machines.commands if m == 'm1')
    assert await Lab(None, **options).down() == 'no lab was up'


async def test_bgp_changes_are_undone_by_one_frr_restart(routed):
    t, machines, options, waited = routed
    backend = NetFaultBedBackend(**options)
    capabilities = backend.capabilities()
    assert {'routers', 'bgp'} <= capabilities.features and 'route.add' in capabilities.operations
    await backend.up(t, backend.control)
    assert list(waited[0]) == ['r1', 'r2']  # setup waits for BGP
    assert {'r1', 'r2', 'c1', 'w2'} <= set(backend.baseline) and 'bgp asn 65001' in backend.baseline['r1']

    shut = backend._undo_steps(
        'bgp.neighbor.set', params('bgp.neighbor.set', host='r1', neighbor='192.0.2.2', admin='down')
    )
    backend.journal.add(shut)
    again = params('bgp.filter.add', host='r1', neighbor='192.0.2.2', prefix='10.2.0.0/24', direction='in')
    assert backend._undo_steps('bgp.filter.add', again) == []  # one restart undoes them all
    (step,) = shut
    assert step['bgpd'] == 'r1' and step['argv'][:3] == ['mnexec', '-a', str(machines.pids[('m1', 'r1')])]
    # zebra too: it holds a copy of every prefix list a filter change wrote
    assert f'-f {FRR_DIR}/r1/bgpd.conf' in step['argv'][-1] and f'-f {FRR_DIR}/r1/zebra.conf' in step['argv'][-1]

    assert await backend.down() == {}
    assert machines.ran('sh', '-c', step['argv'][-1])  # replayed


async def test_static_route_changes_are_undone(routed):
    t, machines, options, _ = routed
    machines.routes['r1'] = ['10.8.0.0/24 via 10.1.0.10 proto static']  # one the operator set before the episode
    backend = NetFaultBedBackend(**options)
    await backend.up(t, backend.control)
    before = backend.baseline['r1']
    for operation, arguments in (
        ('route.add', {'to': '10.9.0.0/24', 'via': '192.0.2.2'}),  # new
        ('route.add', {'to': '10.8.0.0/24', 'via': 'blackhole'}),  # replaces the operator's
        ('route.delete', {'to': '10.9.0.0/24'}),
        ('route.add', {'to': '10.7.0.0/24', 'via': '192.0.2.2'}),
        ('route.delete', {'to': '10.8.0.0/24'}),
    ):
        assert (await backend.apply(operation, params(operation, host='r1', **arguments))).ok, (operation, arguments)
    assert machines.routes['r1'] == ['10.7.0.0/24 via 192.0.2.2 proto static']
    assert await backend.down() == {}  # the snapshot matches again
    assert machines.routes['r1'] == ['10.8.0.0/24 via 10.1.0.10 proto static'] and 'route 10.8.0.0/24' in before


async def test_an_interface_taken_down_and_up_gets_its_routes_back(routed):
    # An agent bounced a web server's interface on the testbed: the kernel dropped its default route, the
    # link came back without it, and every later episode found the service unreachable.
    t, machines, options, _ = routed
    machines.routes['c1'] = ['default via 10.1.0.1 proto static']
    backend = NetFaultBedBackend(**options)
    await backend.up(t, backend.control)
    for admin in ('down', 'up'):
        result = await backend.apply(
            'interface.set', params('interface.set', host='c1', interface='c1-eth0', admin=admin)
        )
        assert result.ok
        machines.routes['c1'] = []  # what the kernel does when the link goes down
    assert await backend.down() == {}  # the snapshot matches again
    assert machines.routes['c1'] == ['default via 10.1.0.1 dev c1-eth0 proto static']


async def test_a_lab_topology_must_mark_its_switches(routed):
    _, machines, options, _ = routed
    raw = {**ROUTED, 'switches': {**ROUTED['switches'], 's21': {'org': 'hosting', 'ref': 'm2:s21'}}}
    backend = NetFaultBedBackend(**options)
    with pytest.raises(RuntimeError, match=r'mark every switch carries_other_traffic: true \(s21 is not\)'):
        await backend.up(topo.from_dict(raw), backend.control)
    assert machines.commands == []  # refused before it held the testbed or reached a machine


async def test_bridge_controller_and_fail_mode_are_refused(routed):
    from nasma.environment.access import Gateway
    from nasma.telemetry import EventBus

    t, machines, options, _ = routed
    backend = NetFaultBedBackend(**options)
    await backend.up(t, backend.control)
    gateway = Gateway(backend, t, EventBus('t'))
    native = gateway.org_view('native')
    uplink = t.link_at('S1', 12).other('S1').port  # s11's port to the physical switch
    for operation, arguments in (
        ('controller.set', {'switch': 's11', 'target': None}),
        ('fail_mode.set', {'switch': 's21', 'mode': 'standalone'}),
        ('port.set', {'switch': 's11', 'port': uplink, 'admin': 'down'}),
    ):
        assert (await native.call(operation, arguments)).denied_by == 'safety', operation
    assert machines.ran('set-controller') == machines.ran('set-fail-mode') == machines.ran('mod-port') == []
    assert (await native.call('port.set', {'switch': 's11', 'port': 100, 'admin': 'up'})).ok  # its port to r1
    assert await backend.down() == {}


def test_a_node_in_the_machines_own_namespace_is_refused(routed):
    t, machines, _, _ = routed
    machines.root_namespace.add(machines.pids[('m1', 'c1')])
    shell = SshShell(Ssh(user='nasma', machines=ADDRESSES), t, machines)
    with pytest.raises(RuntimeError, match='not in a network namespace of its own'):
        shell.pid('c1')
    assert shell.pid('r1') == machines.pids[('m1', 'r1')]


def test_doctor_warns_when_no_router_runs(routed):
    import asyncio

    _, _, options, _ = routed
    checks = {c.name: c for c in asyncio.run(NetFaultBedBackend(**options).doctor())}
    assert not checks['frr routers'].ok and not checks['frr routers'].required


def test_the_order_service_stops_static_servers_in_its_own_namespace_only(monkeypatch):
    port = '48731'
    server = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', 'http.server', port])
    try:
        real = order_service.os.readlink
        elsewhere = lambda path: 'net:[2]' if path == f'/proc/{server.pid}/ns/net' else real(path)  # noqa: E731
        monkeypatch.setattr(order_service.os, 'readlink', elsewhere)
        order_service.stop_static_server(int(port))
        assert server.poll() is None  # another namespace's: left alone
        monkeypatch.setattr(order_service.os, 'readlink', real)
        order_service.stop_static_server(int(port))
        assert server.wait(5) == -15
    finally:
        server.kill()
        server.wait()


async def test_bgp_block_off_removes_only_the_block_and_waits_for_an_idle_testbed(monkeypatch, tmp_path):
    t = topo.from_dict(ROUTED)
    machines = FakeMachines(t, ADDRESSES)
    monkeypatch.setenv('NETFAULTBED_TOKEN', TOKEN)
    monkeypatch.setattr(journal, 'STATE', tmp_path / 'netfaultbed.json')
    fake = FakeTestbed({s.device_id: t.ports(n) for n, s in t.switches.items()}, [], links=onos_links(t))
    with Server(fake) as url:
        options = {'settings': str(tmp_path / 'none.yaml'), 'orchestrator': url, 'onos': f'{url}/onos/v1'}
        lab = Lab(t, **options, ssh={'user': 'nasma', 'machines': ADDRESSES}, frr_dir=FRR_DIR, shell_runner=machines)
        device = t.switches['S1'].device_id
        other = Flow(priority=40000, match={'tcp_dst': 80}, actions=['drop'])
        lab.b.controller.add_flow(device, lab.b.app, other, None)
        assert 'added' in await lab.bgp_block(True, 'S1', '10.2.0.0/24')
        assert 'deleted 1 BGP blocks' in await lab.bgp_block(False, 'S1', '10.2.0.0/24')
        assert [r['priority'] for r in fake.flows[device].values()] == [40000]
        fake.busy = 'run x'
        with pytest.raises(LabError, match='busy'):
            await lab.bgp_block(True, 'S1', '10.2.0.0/24')
