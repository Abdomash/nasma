"""A statistical detector: alert when a series departs from its own recent history.

Keeps a rolling window per series (``window`` readings, default 20) and alerts
when a reading's z-score exceeds ``threshold`` (default 4) for ``for`` readings in
a row, after ``warmup`` readings (default 5). ``direction`` is ``drop`` (default:
traffic falling is the outage symptom), ``rise`` or ``both``. A shift that lasts
``adapt_after`` readings (default 10) becomes the new normal. ``metrics`` limits
which metric names it watches (default: rx_pps, tx_pps).

The spread a z-score divides by is at least 10% of the mean and at least
``floor`` (default 1.0, in the metric's own units), so a flat series does not
alert on noise. For a metric whose normal values are far below 1, such as
``probe_latency_s``, lower ``floor`` (to 0.001, say): at 1.0 a rise from 2 ms to
3 s scores z = 3 and raises nothing. ``nasma plan`` rejects unknown parameters.
"""

import math
from collections import defaultdict, deque
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ...telemetry.series import Metric
from .base import Alert, Detector


class Params(BaseModel):
    model_config = ConfigDict(extra='forbid', populate_by_name=True)
    window: int = Field(default=20, ge=2)
    threshold: float = Field(default=4, gt=0)
    warmup: int = Field(default=5, ge=1)
    for_: int = Field(default=2, ge=1, alias='for')
    metrics: list[str] = Field(default_factory=lambda: ['rx_pps', 'tx_pps'], min_length=1)
    direction: Literal['drop', 'rise', 'both'] = 'drop'
    adapt_after: int = Field(default=10, ge=1)
    floor: float = Field(default=1.0, gt=0, description="smallest spread, in the metric's units")


class ZScore(Detector):
    kind = 'zscore'

    def __init__(self, params: dict[str, Any]):
        super().__init__(params)
        p = Params.model_validate(params)
        self.window, self.threshold, self.warmup, self.needed = p.window, p.threshold, p.warmup, p.for_
        self.watch, self.direction, self.adapt_after, self.floor = set(p.metrics), p.direction, p.adapt_after, p.floor
        self.history: dict[str, deque[float]] = defaultdict(lambda: deque(maxlen=self.window))
        self.streak: dict[str, int] = defaultdict(int)

    def quiet(self) -> bool:
        return not any(self.streak.values())

    def observe(self, metrics: list[Metric]) -> Alert | None:
        breaches = []
        for m in metrics:
            if m.name not in self.watch:
                continue
            past = self.history[m.series]
            if len(past) >= self.warmup:
                mean = sum(past) / len(past)
                std = math.sqrt(sum((x - mean) ** 2 for x in past) / len(past))
                z = (m.value - mean) / max(std, 0.1 * abs(mean), self.floor)
                if self.direction == 'drop':
                    anomalous = z < -self.threshold
                elif self.direction == 'rise':
                    anomalous = z > self.threshold
                else:
                    anomalous = abs(z) > self.threshold
                if anomalous:
                    self.streak[m.series] += 1
                    if self.needed <= self.streak[m.series] < self.adapt_after:
                        breaches.append(
                            {'series': m.series, 'value': m.value, 'mean': round(mean, 3), 'z': round(z, 2)}
                        )
                    if self.streak[m.series] < self.adapt_after:
                        continue  # anomalous readings do not update the baseline until they last
                    past.clear()  # a lasting shift: the new level becomes normal
                self.streak[m.series] = 0
            past.append(m.value)
        if not breaches:
            return None
        worst = max(breaches, key=lambda b: abs(b['z']))
        more = f'; {len(breaches) - 1} more series anomalous' if len(breaches) > 1 else ''
        return Alert(
            text=f'{worst["series"]} is {_show(worst["value"])}, usually {_show(worst["mean"])} (z={worst["z"]}){more}',
            evidence=breaches[:10],
            about=list(dict.fromkeys([worst['series'], *(b['series'] for b in breaches)])),
        )


def _show(value: float) -> str:
    """A reading as text: one decimal, or three significant digits below 1 (seconds of latency)."""
    return f'{value:.1f}' if abs(value) >= 1 or value == 0 else f'{value:.3g}'
