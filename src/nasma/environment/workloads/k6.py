"""Load from k6: many virtual users running a script against the service, every request a sample.

k6 runs in the customer host's namespaces for the whole episode and writes its
results as JSON lines; the workload reads new lines every interval and turns
each ``http_req_duration`` point into a sample (success when k6 judged the
response expected). Healthy means at least ``min_success`` of the requests in a
window succeed within the latency bound.
"""

import asyncio
import contextlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import Field

from ...telemetry.scoring import RecoveryPolicy
from ..access import EvaluatorView
from ..topology import Topology
from .base import Sample, Strict, Workload, check_hosts, file_id

BROWSE = """
import http from 'k6/http';
import { sleep } from 'k6';
const SERVICE = __ENV.SERVICE;
export default function () {
  http.get(`${SERVICE}/`, { timeout: '3s', tags: { name: 'home' } });
  const id = `k6-${__VU}-${__ITER}`;
  http.post(`${SERVICE}/orders`, JSON.stringify({ order_id: id, sku: 'SKU-K6', quantity: 1 }),
            { headers: { 'Content-Type': 'application/json' }, timeout: '3s', tags: { name: 'order' } });
  sleep(Number(__ENV.THINK || 1));
}
"""


class K6Params(Strict):
    client: str | None = Field(default=None, description="default: the topology's customer")
    service: str | None = Field(default=None, description="default: the topology's service host")
    vus: int = Field(default=5, ge=1, description='virtual users')
    think_s: float = Field(default=1, ge=0, description='pause between iterations of each user')
    script: str | None = Field(
        default=None,
        description='path to your own k6 script, which gets the service URL in $SERVICE (default: browse and order)',
    )
    min_success: float = Field(default=0.95, gt=0, le=1, description='healthy: this fraction of requests succeeds')
    max_latency_s: float = Field(default=3, gt=0, description='healthy: within this latency')


class K6(Workload[K6Params]):
    kind = 'k6'
    requires = frozenset({'exec', 'k6', 'http', 'files'})
    Params = K6Params

    def __init__(self, name: str, params: dict[str, Any], topology: Topology):
        super().__init__(name, params, topology)
        p = self.params
        client = p.client or topology.customer
        service = p.service or topology.service
        if not client or not service:
            raise ValueError('k6 needs client and service hosts (or topology customer and service)')
        check_hosts('k6', topology, client, service)
        self.client: str = client
        self.url = f'http://{topology.hosts[service].ip}:{topology.service_port}'
        self.vus, self.think = p.vus, p.think_s
        self.script = Path(p.script).read_text() if p.script else BROWSE
        self.policy = RecoveryPolicy(
            window_seconds=10 * self.pace,
            max_latency_seconds=p.max_latency_s,
            min_success_fraction=p.min_success,
            max_probe_gap_seconds=5 * self.pace,
            min_samples=4,
        )
        self.service = str(service)
        self.base = ''  # set in setup, in the backend's workdir
        self.offset = 0

    async def setup(self, ev: EvaluatorView) -> None:
        self.base = f'{ev.workdir}/k6-{file_id(self.name)}'
        await ev.write_file(self.client, f'{self.base}.js', self.script)

    async def probe(self, ev: EvaluatorView) -> Sample:
        started = ev.bus.now()
        result = await ev.http(self.client, 'GET', f'{self.url}/', None, 3)
        return Sample(
            workload=self.name,
            started_at=started,
            completed_at=ev.bus.now(),
            success=result.status == 200,
            detail=f'status={result.status or result.error}',
        )

    async def run(self, ev: EvaluatorView, stop: asyncio.Event) -> None:
        command = (
            f'rm -f {self.base}.json; SERVICE={self.url} THINK={self.think} nohup k6 run --quiet '
            f'--summary-mode=disabled --vus {self.vus} --duration 24h --out json={self.base}.json {self.base}.js '
            f'> {self.base}.log 2>&1 & echo $! > {self.base}.pid'
        )
        await ev.exec(self.client, command, 10)
        await asyncio.sleep(1)
        if (
            'running'
            not in (await ev.exec(self.client, f'kill -0 "$(cat {self.base}.pid)" && echo running', 10)).output
        ):
            log = (await ev.exec(self.client, f'tail -c 400 {self.base}.log', 10)).output
            raise RuntimeError(f'k6 did not start: {log.strip()}')
        try:
            while not stop.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), self.interval)
                await self._collect(ev)
        finally:
            await ev.exec(self.client, f'kill "$(cat {self.base}.pid)"', 10)
            await self._collect(ev)

    async def _collect(self, ev: EvaluatorView) -> None:
        out = await ev.exec(self.client, f'tail -c +{self.offset + 1} {self.base}.json 2>/dev/null', 10)
        text = out.output
        complete = text[: text.rfind('\n') + 1]
        self.offset += len(complete.encode())
        now_wall, now = datetime.now().astimezone(), ev.bus.now()
        for line in complete.splitlines():
            try:
                point = json.loads(line)
            except ValueError:
                continue
            if point.get('type') != 'Point' or point.get('metric') != 'http_req_duration':
                continue
            data = point['data']
            at = datetime.fromisoformat(data['time'])
            completed = max(0.0, now - (now_wall - at).total_seconds())
            seconds = float(data['value']) / 1000
            tags = data.get('tags') or {}
            ok = str(tags.get('expected_response')) == 'true'
            sample = Sample(
                workload=self.name,
                started_at=max(0.0, completed - seconds),
                completed_at=completed,
                success=ok,
                detail=f'{tags.get("name", "")} status={tags.get("status")}',
            )
            self.samples.append(sample)
            ev.bus.emit('workload.sample', self.name, sample.model_dump())

    def endpoints(self) -> list[tuple[str | None, str]]:
        port = self.topology.service_port
        return [(self.service, f'the order service, {self.url}/ (TCP port {port})')]

    def observation(self, healthy: bool) -> str:
        if healthy:
            return f'{self.url}/ works normally for their users'
        return f'their users report that {self.url}/ is failing or very slow'
