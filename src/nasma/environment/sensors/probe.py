"""Active probes from one of the organization's own hosts, as its monitoring would run them.

Metrics: ``probe_ok`` (1 or 0) and ``probe_latency_s``, and for a ping ``probe_loss_pct``
(the share of its ``count`` echoes that got no reply).
"""

import re

from pydantic import Field, model_validator

from ...telemetry.series import Metric
from ..access import OrgView
from .base import Sensor, Strict


class ProbeParams(Strict):
    host: str | None = Field(default=None, description="where it probes from (default: the organization's first host)")
    url: str | None = Field(default=None, description='an HTTP probe')
    destination: str | None = Field(default=None, description='a ping')
    count: int = Field(default=1, ge=1, le=10, description='a ping: echoes per reading (more of them measure loss)')

    @model_validator(mode='after')
    def _target(self) -> 'ProbeParams':
        if not self.url and not self.destination:
            raise ValueError('a probe sensor needs url or destination')
        if self.url and 'count' in self.model_fields_set:
            raise ValueError('count is for a ping (destination); an HTTP probe sends one request')
        return self


class Probe(Sensor[ProbeParams]):
    kind = 'probe'
    operations = frozenset({'probe.http', 'probe.ping'})
    Params = ProbeParams

    async def read(self, view: OrgView, t: float) -> list[Metric]:
        hosts = [n for n in view.nodes() if n in view.topology.hosts]
        host = self.params.host or (hosts[0] if hosts else None)
        if host is None:
            return []
        target = self.params.url or self.params.destination
        labels = {'host': host, 'target': str(target)}
        loss: float | None = None
        if self.params.url:
            result = await view.call('probe.http', {'host': host, 'url': self.params.url})
            status = result.data.get('status')
            ok = isinstance(status, int) and status < 500
            latency = result.data.get('seconds')
        else:
            result = await view.call('probe.ping', {'host': host, 'destination': target, 'count': self.params.count})
            ok = bool(result.data.get('received'))
            if sent := result.data.get('sent'):
                loss = 100 * (sent - result.data.get('received', 0)) / sent
            m = re.search(r'(?:rtt|round-trip)[^=]*= [\d.]+/([\d.]+)', result.output) or re.search(
                r'avg = ([\d.]+)', result.output
            )
            latency = float(m.group(1)) / 1000 if m else None
        out = [Metric(name='probe_ok', value=1.0 if ok else 0.0, labels=labels, t=t)]
        if latency is not None:
            out.append(Metric(name='probe_latency_s', value=float(latency), labels=labels, t=t))
        if loss is not None:
            out.append(Metric(name='probe_loss_pct', value=loss, labels=labels, t=t))
        return out
