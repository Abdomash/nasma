"""Port state and traffic rates on an organization's switches (what SNMP or OpenFlow stats would give).

Metrics per port: ``port_up`` (1 or 0), ``rx_pps`` and ``tx_pps`` (packets per
second since the previous reading), and ``drop_ps`` (drops per second).
"""

from typing import Any

from pydantic import Field

from ...telemetry.series import Metric
from ..access import OrgView
from .base import Sensor, Strict


class PortCountersParams(Strict):
    switches: list[str] | None = Field(default=None, description="default: all of the organization's")


class PortCounters(Sensor[PortCountersParams]):
    kind = 'port_counters'
    operations = frozenset({'switch.ports'})
    Params = PortCountersParams

    def __init__(self, params: dict[str, Any]):
        super().__init__(params)
        self.switches = self.params.switches
        self.previous: dict[tuple[str, int], tuple[float, dict[str, Any]]] = {}

    async def read(self, view: OrgView, t: float) -> list[Metric]:
        switches = self.switches or [n for n in view.nodes() if n in view.topology.switches]
        out = []
        for switch in switches:
            result = await view.call('switch.ports', {'switch': switch})
            if not result.ok:
                continue
            for row in result.data.get('ports', []):
                labels = {'switch': switch, 'port': str(row['port'])}
                up = row.get('admin') == 'up' and row.get('link', 'up') == 'up'
                out.append(Metric(name='port_up', value=1.0 if up else 0.0, labels=labels, t=t))
                key = (switch, row['port'])
                if key in self.previous:
                    before_t, before = self.previous[key]
                    dt = max(t - before_t, 1e-6)
                    for name, field in (('rx_pps', 'rx_packets'), ('tx_pps', 'tx_packets'), ('drop_ps', 'dropped')):
                        delta = max(0, int(row.get(field) or 0) - int(before.get(field) or 0))
                        out.append(Metric(name=name, value=delta / dt, labels=labels, t=t))
                self.previous[key] = (t, row)
        return out
