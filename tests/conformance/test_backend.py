"""What every backend must do. Runs against the simulator everywhere and against Mininet in the dev container.

Integrations reuse this suite: ``backend_case`` returns (backend, control) for a name.
"""

import os
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from nasma.environment.access import Gateway
from nasma.environment.backends import Control, create
from nasma.environment.operations import OPERATIONS, HttpProbe, ShellHost
from nasma.environment.topology import load
from nasma.telemetry import EventBus

from ..conftest import CONFIGS

BACKENDS = [
    pytest.param('sim', id='sim'),
    pytest.param('mininet', id='mininet', marks=pytest.mark.mininet),
]


def backend_case(name):
    if name == 'sim':
        return create('sim', time_scale=0), Control()
    if name == 'mininet':
        options = {'datapath': os.environ.get('NASMA_DATAPATH', 'user')}
        return create('mininet', **options), Control()
    raise ValueError(name)


@pytest.fixture(params=BACKENDS)
async def running(request, small):
    backend, control = backend_case(request.param)
    assert await backend.leftovers() == {}, 'leftovers from an earlier run'
    await backend.up(small, control)
    try:
        yield Gateway(backend, small, EventBus('conformance'))
    finally:
        assert await backend.down() == {}, 'teardown left something behind'


async def test_capabilities_name_only_known_operations(running):
    caps = running.backend.capabilities()
    assert caps.operations <= set(OPERATIONS)
    typed = {n for n, s in OPERATIONS.items() if 'typed' in s.toolsets and not s.requires}
    assert typed <= caps.operations, f'missing typed operations: {typed - caps.operations}'


async def test_reads_return_text_and_the_structured_data_faults_rely_on(running):
    ev = running.evaluator()
    ports = await ev.call('switch.ports', {'switch': 'a1'})
    assert ports.ok and {p['port'] for p in ports.data['ports']} == {1, 2, 3}
    assert {'port', 'admin', 'mtu'} <= set(ports.data['ports'][0])
    flows = await ev.call('switch.flows', {'switch': 'a1'})
    assert flows.ok and isinstance(flows.data['flows'], list)
    config = await ev.call('switch.config', {'switch': 'a1'})
    assert config.ok and {'controller', 'fail_mode', 'connected'} <= set(config.data)
    assert (await ev.call('switch.qdiscs', {'switch': 'f2'})).data['qdiscs'] == {}
    assert (await ev.call('host.firewall', {'host': 'web'})).data['rules'] == []
    assert (await ev.call('host.interfaces', {'host': 'web'})).ok


async def test_the_order_service_works_from_the_customer(running):
    backend = running.backend
    await backend.start_service('web', 'orders')
    created = await backend.http(
        'client', 'POST', 'http://172.16.250.20/orders', {'order_id': 'c-1', 'sku': 'S', 'quantity': 2}, 5
    )
    assert created.status == 201, created
    read = await backend.http('client', 'GET', 'http://172.16.250.20/orders/c-1', None, 5)
    assert read.status == 200 and '"quantity": 2' in read.body
    assert (await backend.service_state('web', 'orders'))['order_ids'] == ['c-1']


async def test_changes_take_effect_and_show_in_reads_and_snapshots(running):
    ev = running.evaluator()
    backend = running.backend
    await backend.start_service('web', 'orders')
    before = await ev.snapshot('f1')
    flow = {'priority': 45000, 'match': {'protocol': 'tcp', 'tcp_dst': 80}, 'actions': ['drop'], 'cookie': '0x5ec'}
    assert (await ev.call('flow.add', {'switch': 'f1', 'flow': flow})).ok
    listed = (await ev.call('switch.flows', {'switch': 'f1', 'cookie': '0x5ec'})).data['flows']
    assert len(listed) == 1 and listed[0]['match']['tcp_dst'] == 80 and listed[0]['actions'] == ['drop']
    assert (await backend.http('client', 'GET', 'http://172.16.250.20/', None, 3)).status is None
    assert await ev.snapshot('f1') != before
    assert (await ev.call('flow.delete', {'switch': 'f1', 'cookie': '0x5ec'})).ok
    assert (await backend.http('client', 'GET', 'http://172.16.250.20/', None, 5)).status == 200
    assert await ev.snapshot('f1') == before

    rule = {'chain': 'INPUT', 'protocol': 'tcp', 'dport': 80, 'source': '172.16.250.10', 'action': 'DROP'}
    assert (await ev.call('firewall.add', {'host': 'web', 'rule': rule})).ok
    assert len((await ev.call('host.firewall', {'host': 'web'})).data['rules']) == 1
    assert (await backend.http('client', 'GET', 'http://172.16.250.20/', None, 3)).status is None
    assert (await backend.http('amon', 'GET', 'http://172.16.250.20/', None, 5)).status == 200  # only the customer
    assert (await ev.call('firewall.delete', {'host': 'web', 'rule': rule})).ok

    assert (await ev.call('port.set', {'switch': 'a1', 'port': 3, 'admin': 'down'})).ok
    port = next(p for p in (await ev.call('switch.ports', {'switch': 'a1'})).data['ports'] if p['port'] == 3)
    assert port['admin'] == 'down'
    assert (await ev.call('port.set', {'switch': 'a1', 'port': 3, 'admin': 'up'})).ok


async def test_probes_report_reachability(running):
    ev = running.evaluator()
    await running.backend.start_service('web', 'orders')
    ping = await ev.call('probe.ping', {'host': 'amon', 'destination': '172.16.250.20', 'count': 2})
    assert ping.ok and ' 0% packet loss' in ping.output
    http = await ev.call('probe.http', {'host': 'amon', 'url': 'http://172.16.250.20/'})
    assert http.ok and '200' in http.output
    await ev.call('port.set', {'switch': 'h1', 'port': 2, 'admin': 'down'})
    ping = await ev.call('probe.ping', {'host': 'amon', 'destination': '172.16.250.20', 'count': 1})
    assert '100% packet loss' in ping.output


@pytest.mark.parametrize(
    ('match', 'deleted'),
    [
        ({'tcp_dst': 81}, False),
        ({'protocol': 'udp'}, False),
        ({'ip_src': '172.16.251.0/24'}, False),
        ({'protocol': 'ip'}, True),
        ({'tcp_dst': '80'}, True),
        ({'ip_src': '172.16.250.10/32'}, True),
        ({'ip_src': '172.16.250.0/24', 'protocol': 'tcp'}, True),
    ],
)
async def test_flow_delete_removes_every_flow_at_least_as_specific_as_its_match(running, match, deleted):
    ev = running.evaluator()
    flow = {
        'priority': 45000,
        'match': {'protocol': 'tcp', 'ip_src': '172.16.250.10', 'tcp_dst': 80},
        'actions': ['drop'],
        'cookie': '0x5ed',
    }
    assert (await ev.call('flow.add', {'switch': 'f1', 'flow': flow})).ok
    assert (await ev.call('flow.delete', {'switch': 'f1', 'match': match})).ok
    left = (await ev.call('switch.flows', {'switch': 'f1', 'cookie': '0x5ed'})).data['flows']
    assert (not left) is deleted
    flows = (await ev.call('switch.flows', {'switch': 'f1'})).data['flows']
    assert any(f['priority'] == 0 for f in flows), 'the learning-switch flow is not at least as specific'


async def test_host_commands_reach_the_hosts_network_and_files_but_nothing_else(running):
    backend = running.backend
    if 'shell.host' not in backend.capabilities().operations:
        pytest.skip('no raw commands on this backend')

    async def sh(command):
        return await backend.apply('shell.host', ShellHost(host='web', command=command))

    assert (await sh('echo hi | sort -o note')).ok and (await sh('cat /srv/org/note')).output.strip() == 'hi'
    assert not (await sh(f'ls {Path(__file__).resolve().parents[2]}')).ok  # the repository, the runs, ...
    root = {'bin', 'dev', 'etc', 'lib', 'lib32', 'lib64', 'libx32', 'proc', 'run', 'sbin'}
    root |= {'srv', 'sys', 'tmp', 'usr', 'var'}
    assert set((await sh('ls /')).output.split()) <= root
    assert 'KEY' not in (await sh('cat /proc/1/environ')).output
    assert not (await sh('sort -o /usr/x /etc/hosts')).ok and not (await sh('date -s 2000-01-01')).ok
    assert (await sh('ip link set web-eth0 mtu 1400')).ok
    assert 'mtu 1400' in (await sh('ip -o link show web-eth0')).output


@pytest.mark.parametrize('method', HttpProbe.model_fields['method'].annotation.__args__)
async def test_every_probe_method_reports_the_status_get_does(running, method):
    ev = running.evaluator()
    await running.backend.start_service('web', 'orders')
    for path, status in (('/', 200), ('/orders/none', 404)):
        result = await ev.call('probe.http', {'host': 'amon', 'url': f'http://172.16.250.20{path}', 'method': method})
        assert result.ok and result.data['status'] == status, result.output


async def test_advertised_operations_are_the_ones_the_backend_implements(running):
    backend = running.backend
    advertised = backend.capabilities().operations
    assert advertised == backend.implemented()
    for name in advertised:
        assert callable(getattr(backend, '_op_' + name.replace('.', '_'), None)), name


# ---- organizations that meet at routers ----------------------------------------------------------------
@asynccontextmanager
async def network(backend_name: str, topology: str):
    """A backend up on a configs topology with the order service on web. down() also runs when up() fails,
    so a half-built network does not fail the next test. On Mininet with BGP, up() returns once FRR has the
    routes the model predicts."""
    backend, control = backend_case(backend_name)
    assert await backend.leftovers() == {}, 'leftovers from an earlier run'
    try:
        await backend.up(load(CONFIGS / 'topologies' / f'{topology}.yaml'), control)
        await backend.start_service('web', 'orders')
        yield Gateway(backend, backend.topology, EventBus('conformance'))
    finally:
        assert await backend.down() == {}, 'teardown left something behind'


@pytest.fixture(params=BACKENDS)
async def routed(request):
    async with network(request.param, 'ixp-static') as gateway:
        yield gateway


async def test_traffic_crosses_routers_between_networks(routed):
    ev = routed.evaluator()
    assert (await routed.backend.http('client', 'GET', 'http://10.3.0.20/', None, 5)).status == 200
    assert (await routed.backend.http('xmon', 'GET', 'http://10.4.0.30/', None, 3)).status is None  # nothing there
    ping = await ev.call('probe.ping', {'host': 'r1', 'destination': '10.3.0.20', 'count': 1})
    assert ' 0% packet loss' in ping.output
    trace = (await ev.call('probe.traceroute', {'host': 'client', 'destination': '10.3.0.20'})).output
    assert trace.rindex('10.1.0.1') < trace.rindex('192.0.2.3') < trace.rindex('10.3.0.20')
    interfaces = (await ev.call('host.interfaces', {'host': 'r1'})).data['interfaces']
    assert sorted(i['address'] for i in interfaces) == ['10.1.0.1/24', '192.0.2.1/24']
    routes = (await ev.call('host.routes', {'host': 'r1'})).data['routes']
    assert {(r['to'], r['via']) for r in routes if r['proto'] == 'static'} == {
        ('10.3.0.0/24', '192.0.2.3'),
        ('10.4.0.0/24', '192.0.2.4'),
    }


async def test_static_routes_change_forwarding_and_the_router_snapshot(routed):
    ev, backend = routed.evaluator(), routed.backend
    before = await ev.snapshot('r3')
    assert (await ev.call('route.delete', {'host': 'r3', 'to': '10.1.0.0/24'})).ok
    assert (await backend.http('client', 'GET', 'http://10.3.0.20/', None, 3)).status is None
    assert await ev.snapshot('r3') != before
    assert not (await ev.call('route.delete', {'host': 'r3', 'to': '10.1.0.0/24'})).ok
    assert not (await ev.call('route.delete', {'host': 'r3', 'to': '10.3.0.0/24'})).ok  # connected, not static
    assert not (await ev.call('route.add', {'host': 'r3', 'to': '10.1.0.0/24', 'via': '10.8.0.1'})).ok
    assert (await ev.call('route.add', {'host': 'r3', 'to': '10.1.0.0/24', 'via': '192.0.2.1'})).ok
    assert (await backend.http('client', 'GET', 'http://10.3.0.20/', None, 5)).status == 200
    assert await ev.snapshot('r3') == before
    assert (await ev.call('route.add', {'host': 'r1', 'to': '10.3.0.0/25', 'via': 'blackhole'})).ok
    assert (await backend.http('client', 'GET', 'http://10.3.0.20/', None, 3)).status is None
    assert (await ev.call('route.delete', {'host': 'r1', 'to': '10.3.0.0/25'})).ok


async def test_setting_a_router_interface_down_loses_its_static_routes(routed):
    ev = routed.evaluator()
    for admin in ('down', 'up'):
        assert (await ev.call('interface.set', {'host': 'r3', 'interface': 'r3-eth2', 'admin': admin})).ok
    routes = (await ev.call('host.routes', {'host': 'r3'})).data['routes']
    assert not [r for r in routes if r['proto'] == 'static']
    assert (await routed.backend.http('client', 'GET', 'http://10.3.0.20/', None, 3)).status is None


@pytest.fixture(params=BACKENDS)
async def peering(request):
    async with network(request.param, 'ixp') as gateway:
        yield gateway


async def served(gateway, expected: bool, timeout: float = 30) -> bool:
    """Whether the customer's request comes to *expected* (served or not) within *timeout*: BGP on Mininet
    takes seconds to act on a change, the simulator none."""
    import asyncio
    import time

    deadline = time.monotonic() + timeout
    while True:
        status = (await gateway.backend.http('client', 'GET', 'http://10.3.0.20/', None, 2)).status
        if (status == 200) == expected:
            return True
        if time.monotonic() > deadline:
            return False
        await asyncio.sleep(0.5)


async def test_bgp_sessions_and_routes_match_the_model(peering):
    from nasma.environment import bgp

    ev = peering.evaluator()
    assert await served(peering, True)
    summary = (await ev.call('bgp.summary', {'host': 'r1'})).data
    assert summary['asn'] == 65001 and summary['announce'] == ['10.1.0.0/24']
    assert [(n['neighbor'], n['state'], n['accepted']) for n in summary['neighbors']] == [
        ('192.0.2.3', 'established', 1),
        ('192.0.2.4', 'established', 1),
    ]
    assert summary['neighbors'][0]['deny_in'] == ['172.16.0.0/12', '192.168.0.0/16']
    speakers = bgp.speakers(peering.topology)
    table = bgp.converge(speakers, bgp.sessions(speakers, peering.topology))
    for router in speakers:
        rows = (await ev.call('bgp.routes', {'host': router})).data['routes']
        assert rows == bgp.route_rows(table, router), router


async def test_bgp_changes_break_and_restore_the_service(peering):
    ev = peering.evaluator()
    assert await served(peering, True)
    before = await ev.snapshot('r1')
    for change, undo in (
        (
            ('bgp.neighbor.set', {'host': 'r3', 'neighbor': '192.0.2.1', 'admin': 'down'}),
            ('bgp.neighbor.set', {'host': 'r3', 'neighbor': '192.0.2.1', 'admin': 'up'}),
        ),
        (
            ('bgp.filter.add', {'host': 'r1', 'neighbor': '192.0.2.3', 'direction': 'in', 'prefix': '10.3.0.0/24'}),
            ('bgp.filter.delete', {'host': 'r1', 'neighbor': '192.0.2.3', 'direction': 'in', 'prefix': '10.3.0.0/24'}),
        ),
    ):
        assert (await ev.call(*change)).ok, change
        assert await served(peering, False), change
        assert (await ev.call(*undo)).ok, undo
        assert await served(peering, True), undo
    # a hijack: the more-specific route wins at the owner too, so traffic for it loops between r3 and r4
    assert (await ev.call('bgp.announce.add', {'host': 'r4', 'prefix': '10.3.0.0/25'})).ok
    assert await served(peering, False)
    assert (await ev.call('bgp.announce.delete', {'host': 'r4', 'prefix': '10.3.0.0/25'})).ok
    assert await served(peering, True)
    assert await ev.snapshot('r1') == before
    assert not (await ev.call('bgp.announce.delete', {'host': 'r4', 'prefix': '10.3.0.0/25'})).ok
    assert not (await ev.call('bgp.neighbor.set', {'host': 'r4', 'neighbor': '192.0.2.9', 'admin': 'up'})).ok


async def test_a_router_snapshot_holds_its_bgp_configuration_not_what_it_learned(peering):
    ev = peering.evaluator()
    assert await served(peering, True)
    before = await ev.snapshot('r1')
    assert 'bgp neighbor 192.0.2.3 deny in 172.16.0.0/12' in before
    assert (await ev.call('bgp.neighbor.set', {'host': 'r3', 'neighbor': '192.0.2.1', 'admin': 'down'})).ok
    assert await served(peering, False)
    assert await ev.snapshot('r1') == before  # r1 lost routes, but nobody changed r1
    assert (await ev.call('bgp.neighbor.set', {'host': 'r3', 'neighbor': '192.0.2.1', 'admin': 'up'})).ok


async def test_mininet_routers_send_no_redirects_and_filter_no_reverse_paths(routed):
    if not routed.backend.capabilities().has('exec'):
        pytest.skip('only a backend that runs commands has the kernel settings')
    keys = ' '.join(f'net.ipv4.conf.r1-eth2.{k}' for k in ('send_redirects', 'rp_filter'))
    out = (await routed.backend.exec('r1', f'sysctl -n {keys}')).output.split()
    assert out == ['0', '0']
