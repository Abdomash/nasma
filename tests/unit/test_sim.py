"""The simulator's timing, its random draws and its order service, as the workloads meet them."""

import ipaddress
import socket
import time

import pytest

from nasma.environment import topology as topo
from nasma.environment.access import Gateway
from nasma.environment.backends import Control
from nasma.environment.backends.sim import SimBackend
from nasma.environment.workloads import create
from nasma.environment.workloads.base import WorkloadSpec
from nasma.telemetry import EventBus

from ..conftest import CONFIGS


async def running(t: topo.Topology, time_scale: float = 0, seed: int = 0) -> Gateway:
    backend = SimBackend(time_scale=time_scale, seed=seed)
    await backend.up(t, Control())
    await backend.start_service(t.service or '', 'orders')
    return Gateway(backend, t, EventBus('test'))


@pytest.mark.parametrize('time_scale', [0, 0.001])
async def test_an_order_takes_the_seconds_the_simulator_modelled_at_any_time_scale(small, time_scale):
    gateway = await running(small, time_scale)
    ev = gateway.evaluator()
    orders = create(WorkloadSpec.model_validate({'kind': 'orders'}), small)
    await ev.call('qdisc.set', {'switch': 'f1', 'interface': 'f1-eth3', 'delay_ms': 1000})
    sample = await orders.probe(ev)
    # two requests, each counting the one-way delay twice: past the 3 s an order may take
    assert sample.success and sample.completed_at - sample.started_at == pytest.approx(4.004)


async def test_a_paced_order_takes_paced_seconds_against_a_paced_bound(small):
    ev = (await running(small)).evaluator()
    orders = create(WorkloadSpec.model_validate({'kind': 'orders', 'pace': 0.05}), small)
    await ev.call('qdisc.set', {'switch': 'f1', 'interface': 'f1-eth3', 'delay_ms': 1000})
    sample = await orders.probe(ev)
    assert sample.completed_at - sample.started_at == pytest.approx(4.004 * 0.05)
    assert orders.policy.max_latency_seconds == pytest.approx(3 * 0.05)


async def test_the_simulator_waits_its_modelled_seconds_paced(small):
    gateway = await running(small, time_scale=1)
    gateway.backend.pace = 0.01
    await gateway.evaluator().call('qdisc.set', {'switch': 'f1', 'interface': 'f1-eth3', 'delay_ms': 1000})
    began = time.monotonic()
    result = await gateway.backend.http('client', 'GET', 'http://172.16.250.20/')
    assert result.seconds == pytest.approx(2.002) and time.monotonic() - began < 0.5


def test_time_scale_above_one_is_refused():
    # waiting longer than the modelled seconds would space probes past the scoring gap and change verdicts
    with pytest.raises(ValueError, match='time_scale'):
        SimBackend(time_scale=2)


async def test_a_link_s_own_delay_adds_to_the_path_and_is_listed_apart(small):
    shaped = topo.Topology.model_validate(
        {**small.model_dump(), 'links': [{**link.model_dump(), 'delay_ms': 10} for link in small.links]}
    )
    gateway = await running(shaped)
    result = await gateway.backend.http('client', 'GET', 'http://172.16.250.20/')
    hops = len(gateway.backend.walk('client', _packet(gateway, '172.16.250.20')).hops) - 1
    assert result.status == 200 and result.seconds == pytest.approx(2 * 2 * hops * 10 / 1000 + 0.002)
    listed = await gateway.evaluator().call('switch.qdiscs', {'switch': 'f1'})
    assert listed.data == {'qdiscs': {}} and "The links' own shaping" in listed.output and 'delay 10' in listed.output
    assert listed.output.startswith('no impairments\n')


def _packet(gateway, ip):
    from nasma.environment.backends.sim import Packet

    return Packet(gateway.backend.source_ip('client', ip), ip, 'tcp', 40000, 80)


async def test_agents_probes_do_not_shift_what_the_workload_meets(small):
    """Two runs alike but for the agents' probes: the customer's requests meet the same losses."""

    async def outcomes(probing: bool) -> list[int | None]:
        gateway = await running(small, seed=7)
        ev = gateway.evaluator()
        await ev.call('qdisc.set', {'switch': 'f1', 'interface': 'f1-eth3', 'loss_pct': 50, 'jitter_ms': 5})
        out = []
        for _ in range(30):
            if probing:
                await gateway.org_view('fabric').call('probe.ping', {'host': 'fmon', 'destination': '172.16.250.20'})
            out.append((await gateway.backend.http('client', 'GET', 'http://172.16.250.20/')).status)
        return out

    alone = await outcomes(False)
    assert None in alone and 200 in alone and await outcomes(True) == alone


def test_the_controller_s_name_is_looked_up_once(monkeypatch):
    calls = []

    def lookup(name):
        calls.append(name)
        return '10.0.0.9'

    monkeypatch.setattr(socket, 'gethostbyname', lookup)
    control = Control(kind='onos', address='nasma-onos')
    assert control.target == control.target == 'tcp:10.0.0.9:6653' and calls == ['nasma-onos']


@pytest.mark.parametrize(
    'order', [{'order_id': 'x' * 65, 'sku': 'a', 'quantity': 1}, {'order_id': 'ok', 'sku': '', 'quantity': 1}]
)
async def test_the_simulated_order_service_refuses_what_the_real_one_does(small, order):
    gateway = await running(small)
    result = await gateway.backend.http('client', 'POST', 'http://172.16.250.20/orders', order)
    assert result.status == 422


async def test_a_qdisc_call_must_set_something(small):
    gateway = await running(small)
    result = await gateway.evaluator().call('qdisc.set', {'switch': 'f1', 'interface': 'f1-eth3'})
    assert result.denied_by == 'invalid' and 'one or more' in result.output


async def test_a_route_through_a_down_interface_says_so():
    ixp = topo.load(CONFIGS / 'topologies' / 'ixp-static.yaml')
    gateway = await running(ixp)
    ev = gateway.evaluator()
    route = next(r for r in ixp.routers['r3'].routes)
    iface = next(i for i in ixp.routers['r3'].interfaces if ipaddress.ip_address(route.via) in i.network)
    await ev.call('interface.set', {'host': 'r3', 'interface': f'r3-eth{iface.port}', 'admin': 'down'})
    result = await ev.call('route.add', {'host': 'r3', 'to': route.to, 'via': route.via})
    assert not result.ok and 'interface to next hop' in result.output and 'is down' in result.output
