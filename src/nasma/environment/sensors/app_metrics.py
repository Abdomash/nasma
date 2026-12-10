"""Request and error rates of an application the organization runs on its own host.

Reads the app's metrics endpoint (running totals as JSON, e.g. the social app's
``/metrics``) from the host itself, so the reading never crosses the network
and needs no access beyond the organization's own host. The gateway refuses a
host the organization does not operate.

Metrics: ``<total>_ps`` for every numeric total the endpoint reports, per second
since the previous reading (the social app's ``requests_ps`` and ``errors_ps``,
the order service's ``orders_ps``), and ``app_up`` (1 if the endpoint answered).
``requests_ps`` and ``errors_ps`` read 0 when the app reports no such total.
"""

import json
from typing import Any

from pydantic import Field

from ...telemetry.series import Metric
from ..access import OrgView
from .base import Sensor, Strict


class AppMetricsParams(Strict):
    host: str = Field(description="one of the organization's own hosts, where the app runs")
    url: str = Field(default='http://127.0.0.1:8080/metrics', description='the metrics endpoint, read on the host')


class AppMetrics(Sensor[AppMetricsParams]):
    kind = 'app_metrics'
    operations = frozenset({'probe.http'})
    Params = AppMetricsParams

    def __init__(self, params: dict[str, Any]):
        super().__init__(params)
        self.host, self.url = self.params.host, self.params.url
        self.previous: tuple[float, dict[str, float]] | None = None

    async def read(self, view: OrgView, t: float) -> list[Metric]:
        labels = {'host': self.host}
        result = await view.call('probe.http', {'host': self.host, 'url': self.url})
        totals = parse(result.output) if result.ok and result.data.get('status') == 200 else None
        out = [Metric(name='app_up', value=1.0 if totals is not None else 0.0, labels=labels, t=t)]
        if totals is None:
            return out
        if self.previous is not None:
            before_t, before = self.previous
            dt = max(t - before_t, 1e-6)
            for field in dict.fromkeys(['requests', 'errors', *totals]):
                delta = max(0.0, totals.get(field, 0.0) - before.get(field, 0.0))
                out.append(Metric(name=f'{field}_ps', value=delta / dt, labels=labels, t=t))
        self.previous = (t, totals)
        return out


def parse(output: str) -> dict[str, float] | None:
    """The JSON totals in a ``probe.http`` result (its body follows the status line)."""
    _, _, body = output.partition('\n')
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    return {k: float(v) for k, v in data.items() if isinstance(v, int | float) and not isinstance(v, bool)}
