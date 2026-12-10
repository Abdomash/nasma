import asyncio
import time
from types import SimpleNamespace
from typing import Any

import pytest

from nasma.environment import topology as topo
from nasma.environment.workloads import WorkloadSpec, create
from nasma.environment.workloads.base import Sample, Workload

from ..conftest import CONFIGS


class SlowSyncProbe(Workload):
    """A probe slower than its interval that never awaits, as on the simulator at time_scale 0."""

    kind = 'slow'

    async def setup(self, ev: Any) -> None:
        pass

    async def probe(self, ev: Any) -> Sample:
        time.sleep(0.01)
        return Sample(workload=self.name, started_at=0, completed_at=0, success=True)

    def observation(self, healthy: bool) -> str:
        return ''


async def test_a_probe_slower_than_its_interval_still_lets_the_episode_stop_it():
    workload = SlowSyncProbe('slow', {'interval_s': 0.001}, None)  # type: ignore[arg-type]
    ev = SimpleNamespace(bus=SimpleNamespace(emit=lambda *a, **k: None))
    stop = asyncio.Event()
    run = asyncio.create_task(workload.run(ev, stop))  # type: ignore[arg-type]
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(run, 1)
    assert workload.samples


def test_the_orders_ticket_says_could_not_connect_when_curl_could_not_tell(small):
    orders: Any = create(WorkloadSpec.model_validate({'kind': 'orders'}), small)
    orders.failure = 'create=could not connect read=could not connect'
    assert 'fails at once (could not connect)' in orders.observation(healthy=False)
    assert 'refused' not in orders.observation(healthy=False)


@pytest.mark.parametrize(('action', 'seen'), [('REJECT', 'connection refused'), ('DROP', 'times out')])
async def test_the_orders_ticket_describes_the_failure_the_samples_saw(sim, small, action, seen):
    orders: Any = create(WorkloadSpec.model_validate({'kind': 'orders', 'timeout_s': 0.1}), small)
    ev = sim.evaluator()
    rule = {'chain': 'INPUT', 'protocol': 'tcp', 'dport': 80, 'action': action}
    assert (await ev.call('firewall.add', {'host': 'web', 'rule': rule})).ok
    sample = await orders.measure(ev)
    assert not sample.success
    assert seen in orders.observation(healthy=False)


async def test_k6_and_iperf3_keep_their_files_in_the_backends_workdir(small):
    ev = RecordingEv()
    k6: Any = create(WorkloadSpec.model_validate({'kind': 'k6'}), small)
    await k6.setup(ev)
    assert ev.files == [('client', '/tmp/nasma-abcd1234/k6-k6.js')]
    flows: Any = create(WorkloadSpec.model_validate({'kind': 'flows'}), small)
    await flows.setup(ev)
    (command,) = ev.commands
    assert '-I /tmp/nasma-abcd1234/iperf3-flows-web-5201.pid' in command
    assert (
        'kill -0 "$(cat /tmp/nasma-abcd1234/iperf3-flows-web-5201.pid)"' in command
    )  # the server in the pid file lives


async def test_a_flows_name_with_spaces_makes_a_safe_pid_file(small):
    ev = RecordingEv()
    flows: Any = create(WorkloadSpec.model_validate({'kind': 'flows', 'name': 'live video; rm'}), small)
    await flows.setup(ev)
    assert '-I /tmp/nasma-abcd1234/iperf3-live_video__rm-web-5201.pid' in ev.commands[0]


async def test_an_iperf3_that_did_not_stay_up_fails_setup(small):
    ev = RecordingEv(output='iperf3: error - unable to start listener for connections: Address already in use\n')
    flows: Any = create(WorkloadSpec.model_validate({'kind': 'flows'}), small)
    with pytest.raises(RuntimeError, match=r'iperf3 server did not start.*Address already in use'):
        await flows.setup(ev)


class RecordingEv:
    workdir = '/tmp/nasma-abcd1234'

    def __init__(self, output: str = 'running\n'):
        self.files: list[tuple[str, str]] = []
        self.commands: list[str] = []
        self.output = output

    async def write_file(self, host, path, content):
        self.files.append((host, path))

    async def exec(self, node, command, timeout=30.0):
        self.commands.append(command)
        return SimpleNamespace(output=self.output, exit_code=0)


class BusyServer:
    """exec on hosts: an iperf3 server busy until restarted, on a clock each command advances."""

    workdir = '/tmp/nasma-abcd1234'

    def __init__(self, seconds_per_test: float = 1.0, restart_ok: bool = True):
        self.commands: list[tuple[str, str, float]] = []
        self.busy, self.restart_ok, self.per_test = True, restart_ok, seconds_per_test
        self.clock = 0.0
        self.bus = SimpleNamespace(now=lambda: self.clock, emit=lambda *a, **k: None)

    async def exec(self, node: str, command: str, timeout: float = 30.0):
        self.commands.append((node, command, timeout))
        if command.startswith('pid=$(cat '):
            self.clock += 0.3
            self.busy = not self.restart_ok
            return SimpleNamespace(output='', timed_out=False, exit_code=0 if self.restart_ok else 1)
        if self.busy:
            self.clock += 0.1
            busy = '{"error": "the server is busy running a test. try again later"}'
            return SimpleNamespace(output=busy, timed_out=False, exit_code=1)
        spent = min(self.per_test, timeout)
        self.clock += spent
        if spent < self.per_test:
            return SimpleNamespace(output='', timed_out=True, exit_code=None)
        return SimpleNamespace(output='{"end": {"sum": {"lost_percent": 0.0}}}', timed_out=False, exit_code=0)


async def test_a_flows_sample_turned_away_by_a_busy_server_restarts_only_its_own_server(small):
    flows: Any = create(WorkloadSpec.model_validate({'kind': 'flows', 'name': 'live-b'}), small)
    hosts = BusyServer()
    sample = await flows.probe(hosts)
    assert sample.success and 'restarting' in sample.detail
    (restart,) = [c for c in hosts.commands if c[1].startswith('pid=$(cat ')]
    pidfile = '/tmp/nasma-abcd1234/iperf3-live-b-web-5201.pid'
    assert restart[0] == 'web' and f"grep -qF -- '-p 5201 -I {pidfile}'" in restart[1]  # its own daemon only
    assert f'&& kill "$pid" && sleep 0.2 && iperf3 -s -D -p 5201 -I {pidfile}' in restart[1]
    failed = await flows.probe(BusyServer(restart_ok=False))
    assert not failed.success and 'restarting the iperf3 server failed' in failed.detail


async def test_a_flows_probe_ends_within_scoring_s_gap_and_slowest_transaction(small):
    flows: Any = create(WorkloadSpec.model_validate({'kind': 'flows'}), small)
    for hosts in (BusyServer(), BusyServer(seconds_per_test=10), BusyServer(seconds_per_test=2.7)):
        sample = await flows.probe(hosts)
        took = sample.completed_at - sample.started_at
        assert took <= min(flows.policy.max_probe_gap_seconds, flows.policy.max_latency_seconds) + 1e-9, hosts.per_test
    assert not sample.success  # the retry of a 2.7 s test after the busy answer and the restart is cut off at 3 s


def test_the_order_service_listens_without_looking_up_its_own_name(monkeypatch):
    import socket

    from nasma.environment.workloads import order_service

    def stalled(*_):  # a resolver out of reach waits out its timeout
        raise AssertionError('looked up a name')

    monkeypatch.setattr(socket, 'getfqdn', stalled)
    server = order_service.Server(('127.0.0.1', 0), order_service.Handler)
    server.server_close()


def test_a_flows_test_must_fit_the_time_a_probe_has(small):
    with pytest.raises(ValueError, match='cannot end within the 3 s'):
        create(WorkloadSpec.model_validate({'kind': 'flows', 'seconds': 2.5}), small)
    with pytest.raises(ValueError, match=r'at pace 0\.05'):  # paced, a probe has far less time
        create(WorkloadSpec.model_validate({'kind': 'flows', 'pace': 0.05}), small)
    assert create(WorkloadSpec.model_validate({'kind': 'flows', 'seconds': 2}), small)


@pytest.mark.parametrize(
    ('gaps', 'problem'), [({'mean_gap_s': 5, 'max_gap_s': 4}, 'above'), ({'max_gap_s': 7}, 'under 7')]
)
def test_social_think_times_must_leave_sessions_inside_scoring_s_gap(gaps, problem):
    mobile = topo.load(CONFIGS / 'topologies' / 'mobile.yaml')
    with pytest.raises(ValueError, match=problem):
        create(WorkloadSpec.model_validate({'kind': 'social', 'client': 'ue2', **gaps}), mobile)
