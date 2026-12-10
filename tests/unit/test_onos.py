"""Typed flows and ONOS flow rules (the core ONOS client), and the checks that an ONOS is fit for NASMA."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from nasma.environment import topology as topo
from nasma.environment.backends import Control, mininet
from nasma.environment.backends.mininet import MininetBackend
from nasma.environment.controllers.onos import FLOW_RULE_MANAGER, Onos, criteria, from_onos, to_onos
from nasma.environment.operations import Flow

from ..conftest import CONFIGS


def test_typed_flows_round_trip_through_onos_rules():
    flow = Flow(
        priority=40000,
        match={'protocol': 'udp', 'ip_src': '172.16.1.0/24', 'udp_dst': 53, 'in_port': 3},
        actions=['output:2'],
    )
    rule = to_onos('of:1', flow)
    assert {'type': 'IP_PROTO', 'protocol': 17} in rule['selector']['criteria']
    back = from_onos({**rule, 'id': '7'})
    assert back.match == flow.match and back.actions == ['output:2']
    assert criteria({'protocol': 'arp'}) == [{'type': 'ETH_TYPE', 'ethType': '0x806'}]


def test_a_drop_reads_as_drop_however_the_switch_reports_it():
    dropped = to_onos('of:1', Flow(match={'tcp_dst': 179}, actions=['drop']))
    assert from_onos({**dropped, 'id': '1'}).actions == ['drop']
    hardware = {**dropped, 'id': '2', 'treatment': {'instructions': [{'type': 'NOACTION'}], 'deferred': []}}
    assert from_onos(hardware).actions == ['drop']


# ---- whether an ONOS is fit for NASMA, against a stand-in ONOS --------------------------------------
@pytest.fixture
def fake_onos():
    """A stand-in ONOS REST API with both apps active; set ``config`` to the FlowRuleManager's properties."""
    state = {'config': {'allowExtraneousRules': 'true'}}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.endswith('/applications'):
                names = ('org.onosproject.openflow', 'org.onosproject.fwd')
                body = {'applications': [{'name': n, 'state': 'ACTIVE'} for n in names]}
            elif self.path.endswith(f'/configuration/{FLOW_RULE_MANAGER}'):
                body = {FLOW_RULE_MANAGER: state['config']}
            else:
                body = {}
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    yield f'http://127.0.0.1:{server.server_port}/onos/v1', state
    server.shutdown()


@pytest.mark.parametrize('value', ['true', True, {'value': 'true', 'type': 'boolean'}])
def test_an_onos_that_keeps_extraneous_rules_is_ready(fake_onos, value):
    url, state = fake_onos
    state['config'] = {'allowExtraneousRules': value}
    assert Onos(url).reachable() == (True, '2 apps active, allowExtraneousRules on')


@pytest.mark.parametrize('config', [{'allowExtraneousRules': 'false'}, {'allowExtraneousRules': False}, {}])
def test_an_onos_that_deletes_extraneous_rules_is_not(fake_onos, config):
    url, state = fake_onos
    state['config'] = config
    ok, detail = Onos(url).reachable()
    assert not ok and 'allowExtraneousRules' in detail


async def test_doctor_and_setup_refuse_an_onos_that_deletes_injected_flows(fake_onos, monkeypatch):
    url, state = fake_onos
    state['config'] = {'allowExtraneousRules': 'false'}
    control = Control(kind='onos', address='127.0.0.1', rest_url=url)
    backend = MininetBackend(control=control)
    check = next(c for c in await backend.doctor() if c.name == 'onos')
    assert not check.ok and 'allowExtraneousRules' in check.detail

    built = []
    monkeypatch.setattr(mininet.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(backend, '_up', lambda: built.append(True))
    with pytest.raises(RuntimeError, match=r'setup: onos: .*allowExtraneousRules'):
        await backend.up(topo.load(CONFIGS / 'topologies' / 'small-tree.yaml'), control)
    assert built == []  # refused before any network, so before any fault

    state['config'] = {'allowExtraneousRules': 'true'}
    await backend.up(topo.load(CONFIGS / 'topologies' / 'small-tree.yaml'), control)
    assert built == [True]
    check = next(c for c in await backend.doctor() if c.name == 'onos')
    assert check.ok


def test_ether_types_other_than_ipv4_and_arp_keep_their_number():
    def match(eth_type):
        return from_onos({'id': '1', 'selector': {'criteria': [{'type': 'ETH_TYPE', 'ethType': eth_type}]}}).match

    assert match('0x800') == {'protocol': 'ip'} and match('0x0806') == {'protocol': 'arp'}
    assert match('0x88cc') == {'eth_type': '0x88cc'} and match('0x8942') == {'eth_type': '0x8942'}
