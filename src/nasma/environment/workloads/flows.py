"""Bulk and real-time flows with iperf3: does the path carry traffic at the rate and loss it should?

Each sample is a short iperf3 test from the client to an iperf3 server on the
service host. With ``protocol: udp`` (the default) a sample succeeds when loss
stays under ``max_loss_pct``; with ``tcp`` when throughput reaches
``min_mbit``. Tests use a dedicated port, so they never touch the service.

An iperf3 server runs one test at a time. A test whose client was cut off by a
fault keeps it busy long after the path is back, so a sample the server turns
away as busy restarts the server (its own daemon only, found by its pid file)
and tries again at once: service counts as restored as soon as the path is. The
whole probe, retry included, has one deadline within scoring's largest gap and
slowest transaction, so a probe the fault catches still ends in time.
"""

import json
import shlex
from typing import Any, Literal

from pydantic import Field

from ..access import EvaluatorView
from ..topology import Topology
from .base import Sample, Strict, Workload, check_hosts, file_id


class FlowsParams(Strict):
    client: str | None = Field(default=None, description="default: the topology's customer")
    server: str | None = Field(default=None, description="default: the topology's service host")
    protocol: Literal['udp', 'tcp'] = Field(default='udp', description='udp: judged by loss; tcp: by throughput')
    rate_mbit: float = Field(default=5, gt=0, description='UDP send rate')
    seconds: float = Field(default=1, gt=0, description='length of one test')
    max_loss_pct: float = Field(default=5, ge=0, le=100, description='UDP: the most loss a good sample has')
    min_mbit: float = Field(default=1, ge=0, description='TCP: the least throughput a good sample has')
    port: int = Field(default=5201, ge=1, le=65535, description="the iperf3 server's port")


class Flows(Workload[FlowsParams]):
    kind = 'flows'
    requires = frozenset({'exec', 'iperf3'})
    Params = FlowsParams

    def __init__(self, name: str, params: dict[str, Any], topology: Topology):
        super().__init__(name, params, topology)
        p = self.params
        client = p.client or topology.customer
        server = p.server or topology.service
        if not client or not server:
            raise ValueError('flows needs client and server hosts (or topology customer and service)')
        check_hosts('flows', topology, client, server)
        self.client, self.server = str(client), str(server)
        self.server_ip = topology.hosts[self.server].ip
        self.protocol = p.protocol
        self.rate, self.seconds, self.port = p.rate_mbit, p.seconds, p.port
        self.max_loss, self.min_mbit = p.max_loss_pct, p.min_mbit
        self.interval = max(self.interval, self.seconds + 1)
        # the whole probe, retry included, within scoring's largest gap and slowest transaction
        self.budget = min(self.policy.max_probe_gap_seconds, self.policy.max_latency_seconds)
        if self.seconds > self.budget - 1:  # a second for the connection: a longer test always times out
            raise ValueError(
                f'flows: a {self.seconds:g} s test cannot end within the {self.budget:g} s a probe has '
                f'(seconds at most {self.budget - 1:g}, at pace {self.pace:g})'
            )

    def _pidfile(self, ev: EvaluatorView) -> str:
        """In the backend's workdir, one per workload, server and port: how teardown and a restart find it."""
        return f'{ev.workdir}/iperf3-{file_id(f"{self.name}-{self.server}-{self.port}")}.pid'

    def _server(self, ev: EvaluatorView) -> str:
        return f'iperf3 -s -D -p {self.port} -I {shlex.quote(self._pidfile(ev))}'

    async def setup(self, ev: EvaluatorView) -> None:
        # the pid file in the backend's workdir is how teardown stops this server, and only it
        pidfile = shlex.quote(self._pidfile(ev))
        command = (
            f'mkdir -p {shlex.quote(ev.workdir)} && {self._server(ev)} && sleep 0.5 && '
            f'kill -0 "$(cat {pidfile})" && echo running'
        )
        out = await ev.exec(self.server, command, 10)
        if 'running' not in out.output:  # an iperf3 that failed to bind has exited by now
            raise RuntimeError(f'setup: iperf3 server did not start on {self.server}: {out.output.strip()[:160]}')

    def _restart(self, ev: EvaluatorView) -> str:
        """Stop this workload's own daemon, if its pid file names one serving this port, and start a fresh one."""
        own = shlex.quote(f'-p {self.port} -I {self._pidfile(ev)}')
        return (
            f'pid=$(cat {shlex.quote(self._pidfile(ev))}) && tr "\\0" " " < /proc/$pid/cmdline | grep -qF -- {own} '
            f'&& kill "$pid" && sleep 0.2 && {self._server(ev)}'
        )

    async def probe(self, ev: EvaluatorView) -> Sample:
        started = ev.bus.now()
        deadline = started + self.budget
        ok, detail = await self._test(ev, deadline)
        if 'busy' in detail and deadline - ev.bus.now() > self.seconds:  # serving a test a fault cut off
            out = await ev.exec(self.server, self._restart(ev), max(0.1, deadline - ev.bus.now()))
            if out.exit_code == 0 and not out.timed_out:
                ok, detail = await self._test(ev, deadline)
                detail = f'{detail} (after restarting the busy iperf3 server)'
            else:
                detail = f'{detail}; restarting the iperf3 server failed: {out.output.strip()[:120] or "no output"}'
        return Sample(workload=self.name, started_at=started, completed_at=ev.bus.now(), success=ok, detail=detail)

    async def _test(self, ev: EvaluatorView, deadline: float) -> tuple[bool, str]:
        udp = ['-u', '-b', f'{self.rate}M'] if self.protocol == 'udp' else []
        command = f'iperf3 -c {self.server_ip} -p {self.port} -t {self.seconds} -J --connect-timeout 2000 ' + ' '.join(
            udp
        )
        out = await ev.exec(self.client, command, max(0.1, deadline - ev.bus.now()))
        try:
            result = json.loads(out.output)
        except ValueError:
            return False, ('timed out' if out.timed_out else out.output.strip()[:120]) or 'no output'
        end = result.get('end') or {}
        if 'error' in result:
            return False, str(result['error'])
        if self.protocol == 'udp':
            loss = float((end.get('sum') or {}).get('lost_percent', 100))
            return loss <= self.max_loss, f'loss={loss:.1f}%'
        mbit = float((end.get('sum_received') or {}).get('bits_per_second', 0)) / 1e6
        return mbit >= self.min_mbit, f'{mbit:.1f} Mbit/s'

    def endpoints(self) -> list[tuple[str | None, str]]:
        kind = 'UDP' if self.protocol == 'udp' else 'TCP'
        return [
            (
                self.server,
                f'{kind} traffic to {self.server_ip} port {self.port} '
                f'(iperf3, with its control connection on TCP port {self.port})',
            )
        ]

    def observation(self, healthy: bool) -> str:
        if healthy:
            return f'traffic to {self.server_ip} flows normally'
        return f'traffic to {self.server_ip} is dropped or far below the expected rate'
