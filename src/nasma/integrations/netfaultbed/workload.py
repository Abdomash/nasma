"""The testbed's own path probes as a workload.

Each sample reads the selected paths from the testbed. It succeeds when every
fresh one answered and its loss stays under ``max_loss_pct``. It measures the
network without starting anything on it, next to (or instead of) NASMA's own
workloads.

Parameters: ``paths`` (a list of ``{src, dst}`` prefixes of the testbed's path
names, default: all), ``max_loss_pct`` (5), ``max_age_s`` (6), ``interval_s`` (2).
"""

from typing import Any

from ...environment.access import EvaluatorView
from ...environment.topology import Topology
from ...environment.workloads.base import Sample, Workload


class NetFaultBedPaths(Workload):
    kind = 'netfaultbed_paths'
    requires = frozenset({'netfaultbed:paths'})

    def __init__(self, name: str, params: dict[str, Any], topology: Topology):
        super().__init__(name, params, topology)
        self.selected = params.get('paths') or []
        self.max_loss = float(params.get('max_loss_pct', 5))
        self.max_age = float(params.get('max_age_s', 6))

    async def setup(self, ev: EvaluatorView) -> None:
        if not hasattr(ev.backend, 'orchestrator'):
            raise RuntimeError('setup: netfaultbed_paths needs the netfaultbed backend')

    def _chosen(self, row: dict[str, Any]) -> bool:
        if not self.selected:
            return True
        return any(
            str(row.get('src', '')).startswith(p.get('src', ''))
            and str(row.get('dst', '')).startswith(p.get('dst', ''))
            for p in self.selected
        )

    async def probe(self, ev: EvaluatorView) -> Sample:
        started = ev.bus.now()
        try:
            rows = await ev.backend.orchestrator.paths()  # type: ignore[attr-defined]
        except Exception as exc:
            return Sample(
                workload=self.name, started_at=started, completed_at=ev.bus.now(), success=False, detail=f'error: {exc}'
            )
        fresh = [
            r for r in rows if self._chosen(r) and r.get('age_s') is not None and float(r['age_s']) <= self.max_age
        ]
        bad = [r for r in fresh if r.get('rtt_ms') is None or float(r.get('loss_pct') or 0) > self.max_loss]
        ok = bool(fresh) and not bad
        detail = f'{len(fresh)} paths, {len(bad)} failing' + (f': {bad[0]["src"]}->{bad[0]["dst"]}' if bad else '')
        return Sample(workload=self.name, started_at=started, completed_at=ev.bus.now(), success=ok, detail=detail)

    def endpoints(self) -> list[tuple[str | None, str]]:
        """Which paths are measured, never which fail."""
        if not self.selected:
            return [(None, "every path between the testbed's pod hosts, probed every second")]
        chosen = ', '.join(f'{p.get("src", "") or "any"} to {p.get("dst", "") or "any"}' for p in self.selected)
        return [(None, f"the testbed's paths from {chosen} (by host name prefix), probed every second")]

    def observation(self, healthy: bool) -> str:
        return 'their paths work normally' if healthy else 'traffic between their sites is lost or very slow'
