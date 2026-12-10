"""A metric reading: what sensors produce and detectors consume (shared by both sides)."""

from pydantic import BaseModel, Field


class Metric(BaseModel):
    name: str  # e.g. probe_ok, rx_pps, port_up
    value: float
    labels: dict[str, str] = Field(default_factory=dict)  # e.g. {'switch': 'a1', 'port': '3'}
    t: float = 0.0  # episode seconds

    @property
    def series(self) -> str:
        """The metric's identity across readings: its name and labels."""
        return self.name + ''.join(f',{k}={v}' for k, v in sorted(self.labels.items()))
