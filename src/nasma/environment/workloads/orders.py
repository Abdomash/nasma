"""Order transactions: create a unique order from the customer's host, then read it back.

A transaction succeeds only if both calls return the right status and the
readback matches what was sent. At the end, every order the customer saw
succeed must be in the service's database (checked on the server itself,
independent of the network path).
"""

import json
from typing import Any

from pydantic import Field

from ..access import EvaluatorView
from ..topology import Topology
from .base import Sample, Strict, Workload, check_hosts, file_id


class OrdersParams(Strict):
    client: str | None = Field(default=None, description="the customer's host (default: the topology's customer)")
    service: str | None = Field(default=None, description="the order service's host (default: the topology's)")
    timeout_s: float = Field(default=3.0, gt=0, description='per request')


class Orders(Workload[OrdersParams]):
    kind = 'orders'
    requires = frozenset({'http', 'service:orders'})
    Params = OrdersParams

    def __init__(self, name: str, params: dict[str, Any], topology: Topology):
        super().__init__(name, params, topology)
        p = self.params
        client = p.client or topology.customer
        service = p.service or topology.service
        if not client or not service:
            raise ValueError('orders needs client and service hosts (or topology customer and service)')
        check_hosts('orders', topology, client, service)
        self.client: str = client
        self.service: str = service
        self.timeout = p.timeout_s
        self.url = f'http://{topology.hosts[self.service].ip}:{topology.service_port}'
        self.count = 0
        self.successful: list[str] = []
        self.tag = p.tag or 'o'
        self.failure = ''  # how the latest failed transaction failed, for the ticket

    async def setup(self, ev: EvaluatorView) -> None:
        await ev.start_service(self.service, 'orders')

    async def probe(self, ev: EvaluatorView) -> Sample:
        self.count += 1
        # the workload's name keeps the ids of two order workloads on one service apart (409 duplicate)
        order_id, quantity = f'{self.tag}-{file_id(self.name)}-{self.count}', self.count % 997 + 1
        sent = {'order_id': order_id, 'sku': 'SKU-PROBE', 'quantity': quantity}
        # A transaction that got through takes, on a backend that models time, the seconds it modelled (its delay,
        # jitter and serialisation), paced as the episode is, however long the backend waited (time_scale): its
        # latency is then judged the same at any time_scale. A failed one fails whatever it took.
        started, spent = ev.bus.now(), 0.0
        try:
            create = await ev.http(self.client, 'POST', f'{self.url}/orders', sent, self.timeout)
            read = await ev.http(self.client, 'GET', f'{self.url}/orders/{order_id}', None, self.timeout)
            spent = create.seconds + read.seconds
            try:
                correct = json.loads(read.body) == sent if read.status == 200 else False
            except ValueError:
                correct = False
            ok = create.status == 201 and correct
            detail = f'create={create.status or create.error} read={read.status or read.error}'
        except Exception as exc:  # a failed probe is an observation
            ok, correct, detail = False, False, f'error: {exc!r}'
        if ok:
            self.successful.append(order_id)
        else:
            self.failure = detail
        return Sample(
            workload=self.name,
            started_at=started,
            completed_at=started + spent * self.pace if ok and ev.backend.modelled_time else ev.bus.now(),
            success=ok,
            content_correct=correct,
            detail=detail,
        )

    async def invariants(self, ev: EvaluatorView) -> dict[str, bool]:
        state = await ev.service_state(self.service, 'orders')
        ids = state.get('order_ids')
        return {'orders_persisted': ids is not None and set(self.successful) <= set(ids)}

    def endpoints(self) -> list[tuple[str | None, str]]:
        return [(self.service, self.topology.service_endpoint(self.service))]

    def observation(self, healthy: bool) -> str:
        """What the customer saw on the latest failed order: refused, timing out, or an error answer."""
        if healthy:
            return f'{self.url}/ loads normally'
        if 'refused' in self.failure or 'could not connect' in self.failure:
            seen = 'connection refused' if 'refused' in self.failure else 'could not connect'
            return f'loading {self.url}/ fails at once ({seen}) and their orders fail'
        if 'timed out' in self.failure or not self.failure:
            return f'loading {self.url}/ times out and their orders fail'
        return f'{self.url}/ answers, but their orders fail ({self.failure})'

    def summary(self) -> dict[str, Any]:
        return {**super().summary(), 'orders_created': len(self.successful)}
