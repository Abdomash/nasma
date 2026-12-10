"""The gateway: scope, validation, safety, limits, and the views agents and the evaluator get."""

import pytest
from pydantic import ValidationError

from nasma.environment.access import Gateway, Limits
from nasma.environment.backends.linux.ovs import parse_firewall
from nasma.environment.operations import OPERATIONS, FirewallRule, Flow, FlowDelete
from nasma.telemetry import EventBus


async def test_an_organization_acts_only_on_its_own_nodes(sim):
    access = sim.org_view('access')
    assert (await access.call('switch.flows', {'switch': 'a1'})).ok
    denied = await access.call('switch.flows', {'switch': 'f1'})
    assert denied.denied_by == 'scope' and 'not a switch you operate' in denied.output
    assert (await sim.org_view('native').call('switch.flows', {'switch': 'f1'})).ok


async def test_probes_start_from_own_hosts_toward_anything(sim):
    access = sim.org_view('access')
    ok = await access.call('probe.http', {'host': 'amon', 'url': 'http://172.16.250.20/'})
    assert ok.ok and 'HTTP 200' in ok.output
    assert (await access.call('probe.ping', {'host': 'web', 'destination': '172.16.250.2'})).denied_by == 'scope'


async def test_invalid_and_unsafe_calls_are_refused_before_the_backend(sim):
    fabric = sim.org_view('fabric')
    bad = await fabric.call('flow.add', {'switch': 'f1', 'flow': {'match': {'tcp_port': 80}, 'actions': ['drop']}})
    assert bad.denied_by == 'invalid' and 'unknown match fields' in bad.output
    assert (await fabric.call('port.set', {'switch': 'f1', 'port': 9, 'admin': 'down'})).denied_by == 'safety'
    assert (await fabric.call('flow.delete', {'switch': 'f1'})).denied_by == 'invalid'  # needs match, cookie or all
    # a host operation on a switch (or the reverse) would run somewhere else: on Mininet, on the machine itself
    wrong = await fabric.call('host.firewall', {'host': 'f1'})
    assert wrong.denied_by == 'safety' and "'f1' is not a host" in wrong.output
    assert (await fabric.call('probe.http', {'host': 'f1', 'url': 'http://127.0.0.1/'})).denied_by == 'safety'
    assert (await fabric.call('switch.flows', {'switch': 'fmon'})).denied_by == 'safety'


async def test_tools_are_generated_per_organization(sim):
    tools = sim.org_view('hosting').tools()
    assert 'flow_add' in tools and 'firewall_add' in tools and 'controller_view' not in tools  # no ONOS here
    schema = next(s for s in tools.schemas() if s['function']['name'] == 'switch_flows')
    assert schema['function']['parameters']['properties']['switch']['enum'] == ['h1']
    monitor = sim.org_view('access', kind='monitor').tools()
    assert 'switch_ports' in monitor and 'flow_add' not in monitor
    assert '$ref' not in str(tools.schemas()) and '$defs' not in str(tools.schemas())
    firewall = next(s for s in tools.schemas() if s['function']['name'] == 'firewall_delete')
    rule = firewall['function']['parameters']['properties']['rule']
    assert 'source' in rule['properties']


async def test_a_rule_can_be_given_back_as_host_firewall_lists_it(sim):
    hosting = sim.org_view('hosting')
    rule = {'source': '172.16.250.1/32', 'protocol': 'tcp', 'dport': 80}
    assert (await hosting.call('firewall.add', {'host': 'web', 'rule': rule})).ok
    (line,) = (await hosting.call('host.firewall', {'host': 'web'})).data['rules']
    assert line == 'INPUT -s 172.16.250.1 -p tcp --dport 80 -j DROP'
    assert (await hosting.call('firewall.delete', {'host': 'web', 'rule': line})).ok
    for line in (
        'INPUT -p tcp --dport 22',
        'INPUT -i eth0 -j DROP',
        'INPUT -j DROP -j ACCEPT',
        'INPUT -s -p -j DROP',
        'INPUT -j DROP/32',
        'INPUT -s 10.0.0.1 -m tcp/32 -j DROP',
    ):
        with pytest.raises(ValidationError):
            FirewallRule.model_validate(line)
    assert parse_firewall(
        '-P INPUT ACCEPT\n'
        '-A INPUT -s 10.0.0.1/32 -p tcp -m tcp --dport 80 -j DROP\n'
        '-A INPUT -s 10.0.0.1/32 -j REJECT --reject-with icmp-port-unreachable\n'
        '-A INPUT -m socket -j DROP'
    ) == ['INPUT -s 10.0.0.1 -p tcp --dport 80 -j DROP', 'INPUT -s 10.0.0.1 -j REJECT', 'INPUT -m socket -j DROP']


async def test_an_agent_in_a_team_has_part_of_its_organization(sim):
    one = sim.org_view('fabric', name='fabric/f1-agent', nodes=['f1'])
    assert (await one.call('switch.flows', {'switch': 'f1'})).ok
    denied = await one.call('switch.flows', {'switch': 'f2'})  # its own organization's, but another agent's
    assert denied.denied_by == 'scope' and 'not a switch you operate (yours: f1)' in denied.output
    manager = sim.org_view('fabric', nodes=['fmon'], reads=['f1', 'f2'])
    assert (await manager.call('switch.flows', {'switch': 'f2'})).ok
    change = await manager.call('port.set', {'switch': 'f2', 'port': 1, 'admin': 'down'})
    assert change.denied_by == 'scope' and 'read but not change' in change.output
    assert (await manager.call('probe.ping', {'host': 'fmon', 'destination': '172.16.250.20'})).ok
    # tools name only the nodes each may use, and no tool has nothing to act on
    tools = {s['function']['name']: s['function']['parameters']['properties'] for s in manager.tools().schemas()}
    assert tools['switch_flows']['switch']['enum'] == ['f1', 'f2'] and 'port_set' not in tools
    assert tools['firewall_add']['host']['enum'] == ['fmon']
    assert (manager.nodes(), manager.reads()) == (['fmon'], ['f1', 'f2'])
    assert sim.org_view('fabric', nodes=['a1', 'f1']).nodes() == ['f1']  # never beyond its organization
    # by default a manager neither reads nor changes its agents' nodes: it is told to ask
    asks = sim.org_view('fabric', nodes=['fmon'], manages=['f1', 'f2'])
    for operation, arguments in (
        ('switch.flows', {'switch': 'f2'}),
        ('port.set', {'switch': 'f2', 'port': 1, 'admin': 'down'}),
    ):
        refused = await asks.call(operation, arguments)
        assert (
            refused.denied_by == 'scope'
            and "'f2' is a switch an agent in your team operates: ask that agent" in refused.output
        )
    assert 'switch_flows' not in asks.tools() and (asks.nodes(), asks.reads()) == (['fmon'], [])
    assert (await asks.call('switch.flows', {'switch': 'a1'})).output.endswith('(yours: fmon)')  # not in its team
    assert set(sim.bus.of('operation')[-1].data['actor']) == {'kind', 'org', 'name'}


async def test_monitors_read_and_limits_cap_writes(small):
    from nasma.environment.backends import Control
    from nasma.environment.backends.sim import SimBackend

    backend = SimBackend(time_scale=0)
    await backend.up(small, Control())
    gateway = Gateway(backend, small, EventBus('t'), limits=Limits(max_writes=1, dry_run=False))
    assert (
        await gateway.org_view('access', kind='monitor').call('port.set', {'switch': 'a1', 'port': 1, 'admin': 'down'})
    ).denied_by == 'scope'
    agent = gateway.org_view('access')
    assert (await agent.call('port.set', {'switch': 'a1', 'port': 2, 'admin': 'down'})).ok
    assert (await agent.call('port.set', {'switch': 'a1', 'port': 2, 'admin': 'up'})).denied_by == 'limit'
    dry = Gateway(backend, small, EventBus('t'), limits=Limits(dry_run=True)).org_view('access')
    result = await dry.call('port.set', {'switch': 'a1', 'port': 1, 'admin': 'down'})
    assert result.ok and 'dry run' in result.output and backend.ifaces[('a1', 1)].admin


async def test_every_call_is_an_operation_event_visible_to_the_callers_organization(sim):
    await sim.org_view('access').call('switch.ports', {'switch': 'a1'})
    await sim.evaluator().call('switch.ports', {'switch': 'f1'})
    events = sim.bus.of('operation')
    assert [e.visibility for e in events] == ['org:access', 'evaluator']
    assert events[0].data['actor']['org'] == 'access' and events[0].data['ok']


def test_operation_parameters_validate():
    with pytest.raises(ValidationError):
        Flow(actions=['explode'])
    with pytest.raises(ValidationError):
        FirewallRule(dport=80)  # needs a protocol
    with pytest.raises(ValidationError):
        FlowDelete(switch='s1')
    assert Flow(match={'protocol': 'tcp', 'tcp_dst': 80}, actions=['drop']).text().endswith('actions[drop]')
    assert all(s.tool_name.replace('_', '').isalnum() for s in OPERATIONS.values())


@pytest.mark.parametrize(
    ('operation', 'arguments', 'writes'),
    [
        ('shell.switch', {'switch': 's1', 'program': 'ovs-ofctl', 'args': 'dump-flows'}, False),
        ('shell.switch', {'switch': 's1', 'program': 'ovs-ofctl', 'args': 'del-flows cookie=0x1/-1'}, True),
        ('shell.switch', {'switch': 's1', 'program': 'tc', 'args': 'show dev s1-eth1'}, False),
        ('port.set', {'switch': 's1', 'port': 1, 'admin': 'up'}, True),
    ],
)
def test_raw_commands_count_as_writes_only_when_they_change_something(operation, arguments, writes):
    spec = OPERATIONS[operation]
    assert spec.changes(spec.params.model_validate(arguments)) is writes


@pytest.mark.parametrize(
    ('command', 'writes'),
    [
        # the usual forms: a write unless a known read form
        ('ip route', False),
        ('iptables -L -n | grep DROP', False),
        ('ping -c 1 10.0.0.2', False),
        ('ip route add default via 10.0.0.1', True),
        ('iptables -D INPUT 1', True),
        ('sysctl -w net.ipv4.ip_forward=1', True),
        ('ip r a 10.9.0.0/16 dev web-eth0', True),
        ('ip l s web-eth0 down', True),
        ('iptables -IINPUT -j DROP', True),
        ('iptables -FINPUT', True),
        ('iptables -nvL INPUT', False),
        ('arp -s 10.0.0.9 00:00:00:00:00:09', True),
        ('arping -U -I web-eth0 10.0.0.9', True),
        ('date -s 2000-01-01', True),
        ('date +%s', False),
        ('hostname evil', True),
        ('curl -X POST http://10.0.0.2/orders', True),
        ('curl -s -m 5 http://10.0.0.2/', False),
        ('sort -o /srv/org/x /srv/org/y', True),
        ('cat access.log | sort | uniq -c', False),
        ('tc -s qdisc show dev h1-eth0', False),
        # sh splits at an operator with no spaces around it, and so must the classifier
        ('echo x|ip link set h1-eth0 down', True),
        ('ping -c1 10.0.0.1|ip route del default', True),
        ('ip a;ip link set h1-eth0 down', True),
        ('echo x#|ip link set h1-eth0 down', True),
        # batch mode runs whatever stdin says; iproute2 takes any prefix of -batch, with - or --
        ("echo 'link set h1-eth0 down' | ip -bat -", True),
        ('ip --batch -', True),
        ('ip -b cmds', True),
        ("echo 'qdisc add dev h1-eth0 root netem loss 100%' | tc -ba -", True),
        ('ip -f inet addr show', True),  # an option with a value: counted, to be safe
        ('ip -j -br -s addr show', False),
        ('ip --json --color=always link', False),
        ('ip -6 route show ::/0', False),
        # curl writes a file only through an output option
        ("curl -s -o /dev/null -w '%{http_code}' http://10.0.0.2/", False),
        ('curl -so/dev/null http://10.0.0.2/', False),
        ('curl -s --output - http://10.0.0.2/', False),
        ('curl -so/srv/org/x http://10.0.0.2/', True),
        ('curl -s --output=x http://10.0.0.2/', True),
        ('curl -sK cfg http://10.0.0.2/', True),
        ('curl -sXPOST http://10.0.0.2/orders', True),
        ('curl -s --request=head http://10.0.0.2/', False),
        ('echo x | sort -no/srv/org/x', True),
        ('cut -d/ -f2 access.log | sort -t/ -k2 | uniq -c', False),
        ('grep "GET /orders" access.log', False),
        # sh expands variables and globs into words the classifier would not see
        ('ip link${IFS}set${IFS}h1-eth0${IFS}down', True),
        ('echo x | sort ${u:--o/srv/org/y}', True),
        ('echo x | sort *', True),
        ('cat /srv/org/*.log', False),
        # curl over another scheme sends what it is given; %output{} writes a file
        ('curl -s -m 2 telnet://10.0.0.2:8080', True),
        ('curl -s gopher://10.0.0.2:8080/_POST', True),
        ("curl -s -o /dev/null -w '%output{/srv/org/w}hi' http://10.0.0.2/", True),
    ],
)
def test_host_commands_count_as_writes_unless_every_stage_only_reads(command, writes):
    spec = OPERATIONS['shell.host']
    assert spec.changes(spec.params.model_validate({'host': 'h1', 'command': command})) is writes


@pytest.mark.parametrize(
    'url',
    [
        'gopher://172.16.250.20:80/_POST%20/orders%20HTTP/1.1%0d%0a%0d%0a',
        'dict://172.16.250.20:80/x',
        'file:///etc/passwd',
        '172.16.250.20/',
        'http://172.16.250.20/[1-1000]',
        'http://172.16.250.20/{a,b}',
        'http:///nohost',
        'http://172.16.250.20:x/',
        'http://172.16.250.20/\x7f',
        'http://172.16.250.20/\x85',
    ],
)
async def test_probe_http_takes_only_http_urls_without_globs(sim, url):
    # a probe is a read: dry-run, the write budget and the monitors' read-only scope skip it
    for view in (sim.org_view('access'), sim.org_view('access', kind='monitor')):
        result = await view.call('probe.http', {'host': 'amon', 'url': url})
        assert result.denied_by == 'invalid', result


@pytest.mark.parametrize('operation', ['probe.ping', 'probe.traceroute'])
@pytest.mark.parametrize('destination', ['-f', 'web', '172.16.250', '172.16.250.20; ls', '::1'])
async def test_probe_destinations_are_ipv4_addresses(sim, operation, destination):
    result = await sim.org_view('access').call(operation, {'host': 'amon', 'destination': destination})
    assert result.denied_by == 'invalid' and 'IPv4' in result.output


async def test_a_head_probe_reports_what_get_does_without_the_body(sim):
    ev = sim.evaluator()
    get = await ev.call('probe.http', {'host': 'amon', 'url': 'http://172.16.250.20/'})
    head = await ev.call('probe.http', {'host': 'amon', 'url': 'http://172.16.250.20/', 'method': 'HEAD'})
    assert get.data['status'] == head.data['status'] == 200
    assert 'Acme' in get.output and 'Acme' not in head.output


@pytest.mark.parametrize('method', ['GET', 'HEAD'])
@pytest.mark.parametrize(
    ('url', 'seen'),
    [
        ('http://172.16.250.20/', 'HTTP 200'),
        ('http://172.16.250.20:80/', 'HTTP 200'),
        ('https://172.16.250.20/', 'connection refused'),  # 443: nothing listens
        ('https://172.16.250.20:443/', 'connection refused'),
        ('https://172.16.250.20:80/', 'TLS handshake failed'),  # the service speaks plain HTTP
        ('http://172.16.250.20:443/', 'connection refused'),
    ],
)
async def test_the_simulator_serves_plain_http_only(sim, method, url, seen):
    result = await sim.evaluator().call('probe.http', {'host': 'amon', 'url': url, 'method': method})
    assert seen in result.output
    response = await sim.backend.http('amon', method, url)
    assert (response.status == 200) == (seen == 'HTTP 200')
    assert seen == 'HTTP 200' or seen in (response.error or '')


async def test_switches_that_carry_other_traffic_keep_their_settings_and_others_traffic():
    from nasma.environment.backends import Control
    from nasma.environment.backends.sim import SimBackend
    from nasma.environment.topology import load

    from ..conftest import CONFIGS

    twin = load(CONFIGS / 'topologies' / 'l3-twin.yaml')  # S1-S2 between the bridges s61 and s71
    backend = SimBackend(time_scale=0)
    await backend.up(twin, Control())
    gateway = Gateway(backend, twin, EventBus('t'))
    drop = ['drop']
    refused = [
        ('controller.set', {'switch': 's61', 'target': None}, 'controller and fail mode stay'),
        ('fail_mode.set', {'switch': 'S1', 'mode': 'standalone'}, 'controller and fail mode stay'),
        ('port.set', {'switch': 's61', 'port': 2, 'admin': 'down'}, 'only its ports to routers change (100)'),
        ('port.set', {'switch': 'S1', 'port': 8, 'mtu': 9000}, 'ports to routers change (none)'),
        ('qdisc.set', {'switch': 'S2', 'interface': 'S2-eth7', 'delay_ms': 5}, 'ports to routers'),
        ('qdisc.clear', {'switch': 's71', 'interface': 's71-eth2'}, 'ports to routers'),
        *(
            ('flow.add', {'switch': 'S1', 'flow': {'match': match, 'actions': drop}}, "only this topology's traffic")
            for match in ({}, {'tcp_dst': 179}, {'ip_dst': '172.16.0.0/16'}, {'in_port': 2}, {'ip_dst': '10.0.0.0/8'})
        ),
        ('flow.delete', {'switch': 'S1', 'all': True}, 'by cookie'),
        ('flow.delete', {'switch': 'S1', 'match': {'tcp_dst': 179}}, 'by cookie'),
    ]
    try:
        for actor in (gateway.org_view('native'), gateway.evaluator()):  # the evaluator too: every backend alike
            for operation, arguments, why in refused:
                result = await actor.call(operation, arguments)
                assert result.denied_by == 'safety' and why in result.output, (operation, arguments, result.output)

        native = gateway.org_view('native')
        assert (await native.call('port.set', {'switch': 's61', 'port': 100, 'admin': 'up'})).ok
        assert (await native.call('qdisc.clear', {'switch': 's71', 'interface': 's71-eth100'})).ok
        for i, match in enumerate(
            (
                {'tcp_dst': 179, 'ip_dst': '10.255.0.0/24'},  # what the bgp_blocked scenario adds
                {'ip_src': '10.7.0.20'},
                {'eth_dst': '02:00:00:00:06:02'},
                {'in_port': 100, 'tcp_dst': 179},
            )
        ):
            switch = 's61' if 'in_port' in match else 'S1'
            flow = {'match': match, 'actions': ['drop'], 'cookie': f'0x{i + 1}'}
            assert (await native.call('flow.add', {'switch': switch, 'flow': flow})).ok, match
        assert (await native.call('flow.delete', {'switch': 'S1', 'cookie': '0x1'})).ok
        assert (await native.call('switch.config', {'switch': 'S1'})).ok  # reads stay open
    finally:
        await backend.down()


def test_the_flag_leaves_episode_ids_alone_while_unset(small):
    assert 'carries_other_traffic' not in small.identity()['switches']['a1']


@pytest.mark.parametrize(
    'match',
    [
        {'tcp_dst': 'http'},
        {'ip_dscp': 'af11'},
        {'in_port': 'LOCAL'},
        {'ip_proto': '0x06'},
        {'tcp_dst': 70000},
        {'ip_dscp': True},
        {'ip_dst': '172.16.250'},
        {'eth_src': 'aa:bb'},
    ],
)
async def test_flow_match_values_are_checked_so_a_bad_one_never_reaches_a_switch(sim, match):
    result = await sim.org_view('fabric').call('flow.add', {'switch': 'f1', 'flow': {'match': match}})
    assert result.denied_by == 'invalid'
    assert (await sim.backend.http('amon', 'GET', 'http://172.16.250.20/')).status == 200


async def test_match_values_in_their_written_forms_are_taken_and_matched(sim):
    Flow(match={'in_port': '1', 'ip_src': '10.0.0.0/8', 'eth_dst': '0A:00:00:00:00:01', 'ip_proto': 6})
    flow = {'match': {'eth_type': '0x0800', 'tcp_dst': '80'}, 'actions': ['drop'], 'priority': 2000}
    assert (await sim.evaluator().call('flow.add', {'switch': 'f1', 'flow': flow})).ok
    assert (await sim.backend.http('amon', 'GET', 'http://172.16.250.20/', timeout=0.1)).status is None


async def test_an_http_probe_loses_packets_as_customer_traffic_does(sim):
    ev = sim.evaluator()
    for interface in ('f1-eth1', 'f1-eth3'):
        assert (await ev.call('qdisc.set', {'switch': 'f1', 'interface': interface, 'loss_pct': 100})).ok
    result = await ev.call('probe.http', {'host': 'amon', 'url': 'http://172.16.250.20/'})
    assert 'timed out' in result.output and result.data['status'] is None


@pytest.mark.parametrize('url', ['http://127.0.0.1:80/stats', 'http://172.16.250.20:80/stats'])
async def test_a_host_reaches_itself_by_loopback_and_by_its_own_address(sim, url):
    ev = sim.evaluator()
    assert (await ev.call('probe.http', {'host': 'web', 'url': url})).data['status'] == 200
    assert (await sim.backend.http('web', 'GET', url)).status == 200
    for destination in ('127.0.0.1', '172.16.250.20'):
        assert (await ev.call('probe.ping', {'host': 'web', 'destination': destination})).data['loss_pct'] == 0
    assert (await ev.call('firewall.add', {'host': 'web', 'rule': {'protocol': 'tcp', 'dport': 80}})).ok
    assert (await ev.call('probe.http', {'host': 'web', 'url': url})).data[
        'status'
    ] is None  # its firewall still applies
