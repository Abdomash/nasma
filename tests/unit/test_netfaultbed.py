"""The netfaultbed integration against a fake testbed: its service, ONOS, and machines over SSH."""

import os

import pytest
import yaml

from nasma.environment import topology as topo
from nasma.environment.access import Gateway
from nasma.environment.backends import Control, create
from nasma.environment.faults import Fault, FaultSpec
from nasma.environment.topology import Selector
from nasma.integrations import netfaultbed
from nasma.integrations.netfaultbed import journal
from nasma.integrations.netfaultbed.backend import STOP_STARTED
from nasma.integrations.netfaultbed.topology import convert, live_differences
from nasma.runner import experiment
from nasma.runner.config import Experiment, Paths, load_experiment, skipped
from nasma.telemetry import EventBus

from ..conftest import CONFIGS
from ..fixtures.fake_netfaultbed import TOKEN, FakeMachines, FakeTestbed, Server, onos_links

netfaultbed.register()

DEV = {
    'S1': 'of:00000000000000a1',
    'S2': 'of:00000000000000a2',
    's11': 'of:0000000000000011',
    's12': 'of:0000000000000012',
    's21': 'of:0000000000000021',
}
ADDRESSES = {'m1': '203.0.113.11', 'm2': '203.0.113.12'}
TOPOLOGY = {
    'name': 'fake-testbed',
    'customer': 'h1_1',
    'service': 'h2_1',
    'orgs': {o: {'description': f'the {o} domain'} for o in ('ran', 'transport', 'core')},
    'switches': {
        'S1': {'org': 'transport', 'role': 'transport', 'dpid': DEV['S1'][3:], 'ref': 'S1'},
        'S2': {'org': 'transport', 'role': 'transport', 'dpid': DEV['S2'][3:], 'ref': 'S2'},
        's11': {'org': 'ran', 'role': 'gateway', 'dpid': DEV['s11'][3:], 'ref': 'm1:s11'},
        's12': {'org': 'ran', 'role': 'base_station', 'dpid': DEV['s12'][3:], 'ref': 'm1:s12'},
        's21': {'org': 'core', 'role': 'gateway', 'dpid': DEV['s21'][3:], 'ref': 'm2:s21'},
    },
    'hosts': {
        'h1_1': {'ip': '172.16.1.1', 'role': 'customer', 'ref': 'm1:h1_1'},
        'h2_1': {'org': 'core', 'ip': '172.16.2.1', 'role': 'service', 'ref': 'm2:h2_1'},
    },
    'links': [['S1:8', 'S2:7'], ['s11', 's12'], ['h1_1', 's12'], ['s11', 'S1:11'], ['h2_1', 's21'], ['s21', 'S2:11']],
}


@pytest.fixture
def testbed(monkeypatch, tmp_path):
    t = topo.from_dict(TOPOLOGY)
    path = {
        'src': 'h1_1',
        'dst': 'h2_1',
        'dst_ip': '172.16.2.1',
        'ports': [(DEV['S1'], 8), (DEV['S2'], 7), (DEV['S1'], 11), (DEV['S2'], 11)],
        'devices': list(DEV.values()),
    }
    fake = FakeTestbed({DEV[n]: t.ports(n) for n in t.switches}, [path], links=onos_links(t))
    machines = FakeMachines(t, ADDRESSES)
    monkeypatch.setenv('NETFAULTBED_TOKEN', TOKEN)
    monkeypatch.setenv('NETFAULTBED_ONOS_PASSWORD', 'rocks')
    monkeypatch.setattr(journal, 'STATE', tmp_path / 'netfaultbed.json')
    with Server(fake) as url:
        options = {
            'settings': str(tmp_path / 'no-settings.local.yaml'),  # never the developer's own settings file
            'orchestrator': url,
            'onos': f'{url}/onos/v1',
            'topology': 'demo',
            'ssh': {'user': 'nasma', 'machines': ADDRESSES},
            'shell_runner': machines,
        }
        yield fake, machines, t, options


def backend_for(options):
    return create('netfaultbed', control=Control(kind='onos', address='192.0.2.1'), **options)


@pytest.fixture
async def gateway(testbed):
    fake, machines, t, options = testbed
    backend = backend_for(options)
    await backend.up(t, backend.control)
    yield fake, machines, Gateway(backend, t, EventBus('t'))
    await backend.down()


def test_the_plugin_registers_its_backend_and_workload():
    from nasma.environment import backends, workloads

    assert 'netfaultbed' in backends.BACKENDS and 'netfaultbed_paths' in workloads.KINDS


async def test_nodes_on_machines_are_reached_over_ssh_and_physical_switches_through_onos(gateway):
    fake, machines, g = gateway
    ev = g.evaluator()
    assert (await ev.call('port.set', {'switch': 's12', 'port': 1, 'admin': 'down'})).ok
    assert machines.ran('mod-port', 's12', 'down')[0][0] == 'm1' and machines.admin[('s12', 1)] == 'down'
    assert (await ev.call('qdisc.set', {'switch': 's11', 'interface': 's11-eth1', 'delay_ms': 50})).ok
    assert machines.qdisc['s11-eth1'].startswith('qdisc netem') and 'delay 50.0ms' in machines.qdisc['s11-eth1']
    rule = {'action': 'DROP', 'protocol': 'tcp', 'dport': 80}
    assert (await ev.call('firewall.add', {'host': 'h2_1', 'rule': rule})).ok
    machine, command = machines.ran('iptables', '-I')[0]
    assert machine == 'm2' and command[:3] == ['mnexec', '-a', str(machines.pids[('m2', 'h2_1')])]

    assert (await ev.call('port.set', {'switch': 'S1', 'port': 8, 'admin': 'down'})).ok
    assert fake.enabled[(DEV['S1'], 8)] is False
    refused = await ev.call('qdisc.set', {'switch': 'S1', 'interface': 'S1-eth8', 'delay_ms': 5})
    assert not refused.ok and 'physical switch' in refused.output


async def test_flows_go_through_onos_under_our_application(gateway):
    fake, _, g = gateway
    ev = g.evaluator()
    flow = {'priority': 45000, 'match': {'protocol': 'tcp', 'ip_dst': '172.16.2.1', 'tcp_dst': 80}, 'actions': ['drop']}
    assert (await ev.call('flow.add', {'switch': 's21', 'flow': {**flow, 'cookie': '0x5e0'}})).ok
    stored = next(iter(fake.flows[DEV['s21']].values()))
    assert stored['appId'] == 'org.nasma.agents' and stored['treatment']['instructions'] == []
    listed = (await ev.call('switch.flows', {'switch': 's21', 'cookie': '0x5e0'})).data['flows']
    assert listed[0]['match'] == flow['match']
    assert (await ev.call('flow.delete', {'switch': 's21', 'cookie': '0x5e0'})).ok and not fake.flows[DEV['s21']]


async def test_only_data_ports_of_physical_switches_can_change(gateway):
    fake, _, g = gateway
    backend = g.backend
    result = await backend.apply('port.set', backend_params('port.set', switch='S1', port=1, admin='down'))
    assert result.denied_by == 'safety' and fake.enabled[(DEV['S1'], 8)]


async def test_raw_commands_are_not_offered(gateway):
    _, _, g = gateway
    result = await g.evaluator().call('shell.host', {'host': 'h2_1', 'command': 'ip route'})
    assert result.denied_by == 'unsupported' and 'cannot be undone' in result.output


async def test_teardown_undoes_every_change(testbed):
    fake, machines, t, options = testbed
    backend = backend_for(options)
    await backend.up(t, backend.control)
    ev = Gateway(backend, t, EventBus('t')).evaluator()
    machines.qdisc['s12-eth1'] = (
        'qdisc netem 8001: root refcnt 2 limit 1000 delay 5ms rate 50Mbit'  # the link's own shaping
    )
    backend.baseline = await backend._snapshots()
    await ev.call('port.set', {'switch': 's12', 'port': 2, 'admin': 'down', 'mtu': 1400})
    await ev.call('qdisc.clear', {'switch': 's12', 'interface': 's12-eth1'})
    await ev.call('port.set', {'switch': 'S2', 'port': 7, 'admin': 'down'})
    await ev.call('firewall.add', {'host': 'h1_1', 'rule': {'action': 'DROP', 'protocol': 'icmp'}})
    await ev.call('flow.add', {'switch': 'S1', 'flow': {'actions': ['drop'], 'cookie': '0x1'}})
    assert journal.STATE.exists() and len(backend.journal.undo) == 5

    assert await backend.down() == {}
    assert machines.admin[('s12', 2)] == 'up' and machines.mtu['s12-eth2'] == 1500
    assert (
        machines.qdisc['s12-eth1'].startswith('qdisc netem') and 'delay 5ms rate 50Mbit' in machines.qdisc['s12-eth1']
    )
    assert fake.enabled[(DEV['S2'], 7)] and not machines.rules['h1_1'] and not fake.flows[DEV['S1']]
    assert not journal.STATE.exists()


async def test_teardown_stops_only_this_episodes_processes(testbed):
    # the machines are shared: a pattern such as `iperf3 -s` would stop other people's processes too
    _, machines, t, options = testbed
    backend = backend_for(options)
    await backend.up(t, backend.control)
    workdir = backend.workdir
    await backend.down()
    kills = machines.ran('nasma-stop')
    assert {m for m, _ in kills} == {'m1', 'm2'}
    assert all(c == ['sh', '-c', STOP_STARTED, 'nasma-stop', workdir] for _, c in kills)  # this episode's workdir
    assert all(c[-1] == workdir for _, c in machines.ran('rm', '-rf'))


async def test_a_change_nasma_did_not_make_invalidates_the_episode(testbed):
    _, machines, t, options = testbed
    backend = backend_for(options)
    await backend.up(t, backend.control)
    machines.admin[('s11', 1)] = 'down'  # someone else, or a step that could not be undone
    assert (await backend.down())['changed'] == ['s11']


async def test_a_crashed_run_is_found_and_cleaned(testbed):
    fake, machines, t, options = testbed
    backend = backend_for(options)
    await backend.up(t, backend.control)
    evaluator = Gateway(backend, t, EventBus('t')).evaluator()
    await evaluator.call('port.set', {'switch': 'S1', 'port': 8, 'admin': 'down'})
    rule = {'chain': 'INPUT', 'action': 'DROP', 'protocol': 'tcp', 'dport': 80}
    await evaluator.call('firewall.add', {'host': 'h2_1', 'rule': rule})  # ... and the process dies here
    machines.gone.add(machines.pids[('m2', 'h2_1')])  # then the testbed restarts h2_1: its process is gone
    after = backend_for(options)
    assert (await after.leftovers())['changes'] == 2
    with pytest.raises(RuntimeError, match='nasma clean'):
        await after.up(t, after.control)
    (skipped,) = (await after.clean())['errors']  # the step inside the gone namespace is moot, not stuck
    assert skipped.startswith('skipped: namespace gone') and not machines.ran('iptables', '-D')
    assert fake.enabled[(DEV['S1'], 8)] and not journal.STATE.exists()


async def test_the_testbed_is_held_or_must_be_idle(testbed):
    fake, _, t, options = testbed
    fake.busy = 'run 20261112-101010_smoke_test'
    with pytest.raises(RuntimeError, match='busy'):
        await backend_for(options).up(t, Control(kind='onos', address='192.0.2.1'))
    fake.busy, fake.hold_supported = 'idle', True
    backend = backend_for(options)
    await backend.up(t, backend.control)
    assert fake.holder == 'nasma'
    await backend.down()
    assert fake.holder is None


async def test_the_live_network_must_match_the_topology(testbed):
    fake, machines, t, options = testbed
    machines.bridges['m1'].discard('s12')
    fake.topology = 'other'
    with pytest.raises(RuntimeError, match='runs topology other'):
        await backend_for(options).up(t, Control(kind='onos', address='192.0.2.1'))
    fake.topology = 'demo'
    with pytest.raises(RuntimeError, match='s12 is not running on m1'):
        await backend_for(options).up(t, Control(kind='onos', address='192.0.2.1'))
    assert live_differences(t, set(DEV.values()) - {DEV['S2']}, {'m1': {'s11', 's12'}, 'm2': {'s21'}}) == [
        f'S2 ({DEV["S2"]}) is not connected to ONOS'
    ]
    # a link the topology gives the wrong port: ONOS sees S1 on another port of s11
    seen = set(onos_links(t))
    wrong = next(link for link in t.links if {link.a.node, link.b.node} == {'s11', 'S1'})
    s11, s1 = wrong.end('s11'), wrong.end('S1')
    seen.discard((DEV['s11'], s11.port, DEV['S1'], s1.port))
    seen.discard((DEV['S1'], s1.port, DEV['s11'], s11.port))
    seen.add((DEV['s11'], s11.port + 1, DEV['S1'], s1.port))
    fake.links = sorted(seen)
    with pytest.raises(
        RuntimeError, match=f'{s11} - {s1} is not a link ONOS sees|{s1} - {s11} is not a link ONOS sees'
    ):
        await backend_for(options).up(t, Control(kind='onos', address='192.0.2.1'))


async def test_faults_inject_and_owners_repair_through_the_testbed(gateway):
    fake, _, g = gateway
    fault = Fault(FaultSpec(kind='port_down', target=Selector(link=('S1', 'S2'))), g.topology, 0, None)
    await fault.inject(g.evaluator())
    assert await fault.is_active(g.evaluator()) and not fake.enabled[(DEV['S1'], 8)]
    for call in fault.repair_calls():
        assert (await g.org_view('transport').call(call.operation, call.arguments)).ok
    assert not await fault.is_active(g.evaluator()) and fake.enabled[(DEV['S1'], 8)]


def test_an_episode_runs_end_to_end_on_the_testbed(testbed, tmp_path, monkeypatch):
    from nasma.integrations.netfaultbed import backend

    _, machines, _, options = testbed
    options = {k: v for k, v in options.items() if k != 'shell_runner'}  # options are plain data
    monkeypatch.setattr(backend, 'run', machines)
    configs = tmp_path / 'configs'
    (configs / 'topologies').mkdir(parents=True)
    (configs / 'scenarios').mkdir()
    (configs / 'topologies' / 'fake-testbed.yaml').write_text(yaml.safe_dump(TOPOLOGY))
    (configs / 'scenarios' / 'transport-blackhole.yaml').write_text(
        yaml.safe_dump(
            {
                'description': 'A transport switch drops traffic to the service.',
                'topology': 'fake-testbed',
                'control': 'onos',
                'trigger': {'kind': 'ticket', 'org': '@customer-edge'},
                'faults': [
                    {
                        'kind': 'flow_rule',
                        'target': {'node': 'S1'},
                        'params': {'match': {'protocol': 'ip', 'ip_dst': '${service_ip}'}, 'actions': ['drop']},
                    }
                ],
                'workloads': [{'kind': 'netfaultbed_paths', 'paths': [{'src': 'h1_1', 'dst': 'h2_1'}]}],
            }
        )
    )
    monkeypatch.chdir(tmp_path)
    exp = Experiment.model_validate(
        {
            'name': 'testbed',
            'topology': 'fake-testbed',
            'treatments': ['independent', 'a2a'],
            'backend': {'kind': 'netfaultbed', 'control': {'kind': 'onos', 'address': '192.0.2.1'}, 'options': options},
            'budget': {'deadline_s': 30, 'tail_s': 14},
            'pace': 0.05,
        }
    )
    results = {s['treatment']: s for s in experiment.run(exp, Paths(configs), report=lambda _: None)}
    assert all(r['valid'] for r in results.values()), [r['error'] for r in results.values()]
    assert results['a2a']['recovered'] and not results['independent']['recovered']
    assert results['a2a']['ticket_org'] == 'ran' and results['a2a']['faults'][0]['owner'] == 'transport'


def backend_params(operation, **arguments):
    from nasma.environment.operations import OPERATIONS

    return OPERATIONS[operation].params.model_validate(arguments)


def test_testbed_topology_files_convert_with_the_testbeds_names():
    raw = convert(
        {
            'name': 'mini',
            'domains': {'ran': {'label': 'RAN'}, 'transport': {'label': 'Transport'}},
            'physical': {'switches': {'S1': {'domain': 'transport', 'role': 'transport'}}},
            'templates': {
                'ran': {
                    'switches': {1: {'role': 'gateway'}, 2: {'role': 'base_station'}},
                    'links': [{'a': 1, 'b': 2}],
                    'hosts': [
                        {'k': 1, 'sw': 2, 'kind': 'user'},
                        {'k': 2, 'sw': 1, 'kind': 'server', 'label': 'application server 1'},
                    ],
                }
            },
            'pods': {1: {'template': 'ran', 'domain': 'ran'}},
        },
        {
            'switches': [{'name': 'S1', 'dpid': 'of:00000000000000a1'}],
            'links': {'data': []},
            'nodes': [{'name': 'm1', 'pod': 1, 'data_port': {'switch': 'S1', 'port': 11}}],
        },
    )
    t = topo.from_dict(raw)
    assert t.switches['s11'].ref == 'm1:s11' and t.switches['s11'].dpid == '0000000000000011'
    assert t.hosts['h1_1'].ip == '172.16.1.1' and t.customer == 'h1_1' and t.service == 'h1_2'
    assert t.interfaces('s11') == ['s11-eth1', 's11-eth2', 's11-eth3']  # switch link, host, uplink (pod order)


def test_pod_switch_names_that_would_collide_are_refused():
    # pod 1 switch 11 and pod 11 switch 1 are both s111, with the same dpid: one would silently replace the other
    eleven = {'switches': {i: {} for i in range(1, 12)}, 'hosts': []}
    with pytest.raises(ValueError, match='s111'):
        convert(
            {
                'templates': {'big': eleven, 'small': {'switches': {1: {}}, 'hosts': []}},
                'pods': {1: {'template': 'big', 'domain': 'ran'}, 11: {'template': 'small', 'domain': 'core'}},
            },
            {'nodes': [{'name': 'm1', 'pod': 1}, {'name': 'm11', 'pod': 11}]},
        )


def test_the_twin_drops_every_testbed_reference():
    raw = convert(
        {
            'name': 'mini',
            'domains': {'ran': {'label': 'RAN'}},
            'physical': {'switches': {'S1': {'domain': 'ran', 'role': 'transport'}}},
            'templates': {'ran': {'switches': {1: {}}, 'hosts': [{'k': 1, 'sw': 1, 'kind': 'user'}]}},
            'pods': {1: {'template': 'ran', 'domain': 'ran'}},
        },
        {
            'switches': [{'name': 'S1', 'dpid': 'of:00000000000000b7'}],
            'nodes': [{'name': 'm1', 'pod': 1, 'data_port': {'switch': 'S1', 'port': 11}}],
        },
        twin=True,
    )
    t = topo.from_dict(raw)
    assert raw['name'] == 'netfaultbed-twin-mini' and '00000000000000b7' not in yaml.safe_dump(raw)
    assert all(not n.ref for n in [*t.switches.values(), *t.hosts.values()])


async def test_doctor_checks_the_orchestrator_onos_and_every_machine(testbed):
    _, machines, _, options = testbed
    checks = {c.name: c for c in await backend_for(options).doctor()}
    assert checks['orchestrator'].ok and 'version 0.10.0, topology demo' in checks['orchestrator'].detail
    assert checks['onos'].ok and checks['m1'].ok and checks['m2'].ok and checks['leftovers'].ok
    assert {m for m, _ in machines.commands} == {'m1', 'm2'}


def test_the_testbed_scenarios_fit_the_twin_and_no_other_topology():
    paths = Paths(CONFIGS)
    testbed = sorted(n for n in paths.scenario_names() if n.startswith('testbed-'))
    bench, _ = load_experiment(CONFIGS / 'experiments' / 'netfaultbed-bench.yaml')
    assert sorted(bench.scenarios) == testbed
    onos = {'kind': 'sim', 'control': {'kind': 'onos', 'address': 'x'}}
    for topology in ('netfaultbed-twin-mobile_v1', 'mobile', 'small-tree', 'chain-5'):
        exp = type(bench).model_validate({**bench.model_dump(), 'topology': topology, 'backend': onos})
        fits = set(testbed) - set(skipped(exp, paths))
        if topology == 'netfaultbed-twin-mobile_v1':
            assert fits == set(testbed)
        else:  # transport-blackhole targets a role, so it also fits the mobile network
            assert fits <= {'testbed-transport-blackhole'}, (topology, fits)


def test_the_path_workload_tells_agents_which_paths_count_but_not_which_fail(small):
    from nasma.environment import workloads

    def lines(params):
        w = workloads.create(workloads.WorkloadSpec.model_validate({'kind': 'netfaultbed_paths', **params}), small)
        text = small.describe('access', 'x', endpoints=w.endpoints())
        return [line for line in text.splitlines() if line.startswith('Service:')]

    assert lines({}) == ["Service: the customers use every path between the testbed's pod hosts, probed every second."]
    (only,) = lines({'paths': [{'src': 'site1.h1_1', 'dst': 'site2'}, {'src': 'site3'}]})
    assert 'site1.h1_1 to site2, site3 to any' in only and 'fail' not in only


def test_the_stop_script_stops_what_the_episode_started_and_spares_a_reader_of_its_files(tmp_path):
    import subprocess

    workdir = str(tmp_path / 'nasma-ep')
    os.makedirs(workdir)
    ours = subprocess.Popen(['sh', '-c', 'sleep 30; true', f'{workdir}/server'])  # runs from a file in the workdir
    (tmp_path / 'nasma-ep' / 'server.pid').write_text(f'{ours.pid}\n')
    (tmp_path / 'nasma-ep' / 'server.log').write_text('')
    reader = subprocess.Popen(['tail', '-f', f'{workdir}/server.log'])  # names the workdir, wrote no pidfile
    try:
        subprocess.run(['sh', '-c', STOP_STARTED, 'nasma-stop', workdir], check=True, timeout=10)
        assert ours.wait(5) == -9
        assert reader.poll() is None
    finally:
        for p in (ours, reader):
            p.kill()
            p.wait()


async def test_rules_on_physical_switches_go_in_the_table_the_settings_name(testbed):
    fake, _, t, options = testbed
    backend = backend_for({**options, 'physical_flow_table': 100})
    await backend.up(t, backend.control)
    try:
        ev = Gateway(backend, t, EventBus('t')).evaluator()
        flow = {'priority': 45000, 'match': {'protocol': 'tcp', 'tcp_dst': 179}, 'actions': ['drop']}
        assert (await ev.call('flow.add', {'switch': 'S1', 'flow': flow})).ok
        assert (await ev.call('flow.add', {'switch': 's21', 'flow': flow})).ok
        assert [r.get('tableId') for r in fake.flows[DEV['S1']].values()] == [100]  # a physical switch
        assert [r.get('tableId') for r in fake.flows[DEV['s21']].values()] == [
            None
        ]  # a software switch: ONOS's default
    finally:
        await backend.down()


async def test_teardown_waits_for_onos_to_finish_removing_our_flows(testbed):
    fake, _, t, options = testbed
    fake.removal_reads = 3  # ONOS lists a deleted flow as PENDING_REMOVE for a while
    backend = backend_for(options)
    await backend.up(t, backend.control)
    ev = Gateway(backend, t, EventBus('t')).evaluator()
    flow = {'priority': 45000, 'match': {'protocol': 'tcp', 'tcp_dst': 179}, 'actions': ['drop']}
    assert (await ev.call('flow.add', {'switch': 'S1', 'flow': flow})).ok
    assert await backend.down() == {}  # neither a changed snapshot nor a listed flow
    assert not fake.flows[DEV['S1']]


DROP_80 = {'action': 'DROP', 'protocol': 'tcp', 'dport': 80}
ACCEPT_22 = ['INPUT', '-p', 'tcp', '--dport', '22', '-j', 'ACCEPT']


async def test_deleting_a_rule_that_is_not_there_leaves_nothing_to_put_back(gateway):
    _, machines, g = gateway
    assert not (await g.evaluator().call('firewall.delete', {'host': 'h2_1', 'rule': DROP_80})).ok
    assert g.backend.journal.undo == []
    assert await g.backend.down() == {} and machines.rules['h2_1'] == []  # teardown inserted nothing


async def test_a_deleted_rule_is_put_back_where_it_was(testbed):
    _, machines, t, options = testbed
    machines.rules['h2_1'] = [ACCEPT_22, ['INPUT', '-p', 'tcp', '--dport', '80', '-j', 'DROP'], ACCEPT_22[:]]
    before = [r[:] for r in machines.rules['h2_1']]
    backend = backend_for(options)
    await backend.up(t, backend.control)
    assert (
        await Gateway(backend, t, EventBus('t')).evaluator().call('firewall.delete', {'host': 'h2_1', 'rule': DROP_80})
    ).ok
    assert await backend.down() == {} and machines.rules['h2_1'] == before


async def test_a_change_that_failed_is_not_undone(testbed):
    _, machines, t, options = testbed
    machines.rules['h2_1'] = [['INPUT', '-p', 'tcp', '--dport', '80', '-j', 'DROP']]  # the operator's own
    backend = backend_for(options)
    await backend.up(t, backend.control)
    machines.fail['iptables -I'] = 'iptables: Resource temporarily unavailable.'
    assert not (
        await Gateway(backend, t, EventBus('t')).evaluator().call('firewall.add', {'host': 'h2_1', 'rule': DROP_80})
    ).ok
    del machines.fail['iptables -I']
    assert backend.journal.undo == []  # undoing the add would delete the operator's rule
    assert await backend.down() == {} and len(machines.rules['h2_1']) == 1


@pytest.mark.parametrize(
    ('operation', 'arguments', 'read'),
    [
        ('qdisc.set', {'switch': 's11', 'interface': 's11-eth1', 'delay_ms': 50}, 'tc qdisc show'),
        ('interface.set', {'host': 'h2_1', 'interface': 'h2_1-eth0', 'admin': 'down'}, 'ip -o link show'),
        ('port.set', {'switch': 's12', 'port': 1, 'admin': 'down'}, 'dump-ports-desc'),
        ('route.delete', {'host': 'h2_1', 'to': '10.9.0.0/16'}, 'ip route'),
        ('firewall.delete', {'host': 'h2_1', 'rule': DROP_80}, 'iptables -S'),
    ],
)
async def test_a_change_whose_undo_cannot_be_read_is_not_run(gateway, operation, arguments, read):
    _, machines, g = gateway
    machines.fail[read] = 'ssh: connect to host: Connection timed out'
    result = await g.backend.apply(operation, backend_params(operation, **arguments))
    machines.fail.clear()
    assert not result.ok and 'could not record how to undo' in result.output and 'timed out' in result.output
    assert g.backend.journal.undo == []


TBF = 'qdisc tbf 8001: root refcnt 2 rate 50Mbit burst 15000b lat 50ms'


async def test_the_links_own_shaping_is_no_impairment_and_clearing_keeps_it(testbed):
    _, machines, t, options = testbed
    machines.qdisc['s12-eth1'] = TBF  # the testbed shapes this link itself
    backend = backend_for(options)
    await backend.up(t, backend.control)
    ev = Gateway(backend, t, EventBus('t')).evaluator()
    read = await ev.call('switch.qdiscs', {'switch': 's12'})
    assert read.data['qdiscs'] == {} and "The links' own shaping" in read.output
    assert (await ev.call('qdisc.set', {'switch': 's12', 'interface': 's12-eth1', 'loss_pct': 5})).ok
    assert 's12-eth1' in (await ev.call('switch.qdiscs', {'switch': 's12'})).data['qdiscs']
    cleared = await ev.call('qdisc.clear', {'switch': 's12', 'interface': 's12-eth1'})
    assert cleared.ok and machines.qdisc['s12-eth1'].startswith('qdisc tbf') and 'rate 50Mbit' in cleared.output
    assert (await ev.call('switch.qdiscs', {'switch': 's12'})).data['qdiscs'] == {}
    assert await backend.down() == {}


async def test_a_hold_that_could_not_be_released_is_released_by_the_next_episode(testbed):
    fake, _, t, options = testbed
    fake.hold_supported, fake.release_fails = True, True
    backend = backend_for(options)
    await backend.up(t, backend.control)
    assert await backend.down() == {}  # the episode itself is fine
    assert fake.holder == 'nasma' and journal.STATE.exists()  # the hold is on record, not forgotten
    assert await backend_for(options).leftovers() == {'hold': True}
    fake.release_fails = False
    after = backend_for(options)
    await after.up(t, after.control)  # releases the old hold, then takes its own
    await after.down()
    assert fake.holder is None and not journal.STATE.exists()


async def test_a_cookie_matches_however_it_is_written(gateway):
    fake, _, g = gateway
    ev = g.evaluator()
    flow = {'priority': 45000, 'match': {'tcp_dst': 80}, 'actions': ['drop'], 'cookie': '0x5e0'}
    assert (await ev.call('flow.add', {'switch': 's21', 'flow': flow})).ok
    assert len((await ev.call('switch.flows', {'switch': 's21', 'cookie': '0x05E0'})).data['flows']) == 1
    assert (await ev.call('flow.delete', {'switch': 's21', 'cookie': '0x05e0'})).ok and not fake.flows[DEV['s21']]


async def test_a_physical_switch_config_reads_like_any_other(gateway):
    _, _, g = gateway
    output = (await g.evaluator().call('switch.config', {'switch': 'S1'})).output
    assert output.splitlines()[1:] == ['fail_mode: secure', 'connected: true']


async def test_doctor_reads_a_topology_given_by_name(testbed):
    _, _, _, options = testbed
    backend = backend_for(options)
    state = backend.orchestrator.state

    async def by_name():
        return {**(found := await state()), 'topology': found['topology']['name']}

    backend.orchestrator.state = by_name
    checks = {c.name: c for c in await backend.doctor()}
    assert checks['orchestrator'].ok and 'topology demo' in checks['orchestrator'].detail


async def test_a_path_probed_this_instant_is_fresh(small):
    from types import SimpleNamespace

    from nasma.integrations.netfaultbed.workload import NetFaultBedPaths

    async def paths():
        return [{'src': 'a', 'dst': 'b', 'age_s': 0, 'rtt_ms': 1.0, 'loss_pct': 0}]

    ev = SimpleNamespace(backend=SimpleNamespace(orchestrator=SimpleNamespace(paths=paths)), bus=EventBus('t'))
    sample = await NetFaultBedPaths('paths', {}, small).probe(ev)  # type: ignore[arg-type]
    assert sample.success and sample.detail == '1 paths, 0 failing'


def test_every_ssh_shell_shares_one_socket_directory():
    from nasma.integrations.netfaultbed.settings import Ssh
    from nasma.integrations.netfaultbed.shell import SshShell

    assert (
        SshShell(Ssh(user='u', machines=ADDRESSES)).control_dir
        == SshShell(Ssh(user='u', machines=ADDRESSES)).control_dir
    )


async def test_setup_reads_only_the_interfaces_a_machine_has(testbed):
    # s11's uplink is port 2 in the topology, but on the machine it is the network card, not s11-eth2
    _, machines, t, options = testbed
    del machines.mtu['s11-eth2']
    machines.fail['tc qdisc show dev s11-eth2'] = 'Cannot find device "s11-eth2"'
    backend = backend_for(options)
    await backend.up(t, backend.control)  # the snapshots tolerate the missing device too
    assert await backend.down() == {}


@pytest.mark.parametrize(
    ('listed', 'source'),
    [('198.51.100.0/24', '198.51.100.5/24'), (None, '0.0.0.0/0')],  # iptables prints the network, or no -s
)
async def test_a_deleted_rule_is_found_however_its_address_was_written(testbed, listed, source):
    _, machines, t, options = testbed
    machines.rules['h2_1'] = [['INPUT', *(['-s', listed] if listed else []), '-j', 'DROP']]
    backend = backend_for(options)
    await backend.up(t, backend.control)
    params = backend_params('firewall.delete', host='h2_1', rule={'source': source, 'action': 'DROP'})
    (step,) = backend._undo_steps('firewall.delete', params)
    assert step['argv'][3:7] == ['iptables', '-I', 'INPUT', '1']
    await backend.down()


async def test_a_link_shaped_by_several_disciplines_is_left_alone(testbed):
    _, machines, t, options = testbed
    machines.qdisc['s12-eth1'] = f'{TBF}\nqdisc netem 10: parent 8001:1 limit 1000 delay 5ms'
    backend = backend_for(options)
    await backend.up(t, backend.control)
    ev = Gateway(backend, t, EventBus('t')).evaluator()
    for operation, extra in (('qdisc.clear', {}), ('qdisc.set', {'loss_pct': 5})):
        refused = await ev.call(operation, {'switch': 's12', 'interface': 's12-eth1', **extra})
        assert refused.denied_by == 'safety' and 'several queueing disciplines' in refused.output
    assert 'delay 5ms' in machines.qdisc['s12-eth1'] and backend.journal.undo == []
    assert await backend.down() == {}


def test_an_ingress_discipline_beside_the_root_is_not_layered_shaping():
    assert not journal.layered(f'{TBF}\nqdisc ingress ffff: parent ffff:fff1 ----------------')
    assert journal.layered(f'{TBF}\nqdisc netem 10: parent 8001:1 limit 1000 delay 5ms')
