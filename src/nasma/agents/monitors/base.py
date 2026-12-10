"""What a detector is: readings in, alerts out. Rule-based or learned, it never sees ground truth."""

from abc import ABC, abstractmethod
from typing import Any, ClassVar

from pydantic import BaseModel, Field

from ...telemetry.series import Metric


class Alert(BaseModel):
    text: str
    severity: str = 'major'
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    about: list[str] = Field(default_factory=list)  # every series behind it, the one its text names first


class Detector(ABC):
    kind: ClassVar[str]

    def __init__(self, params: dict[str, Any]):
        self.params = params

    @abstractmethod
    def observe(self, metrics: list[Metric]) -> Alert | None:
        """Called with each sensor reading; return an alert to raise one."""

    def quiet(self) -> bool:
        """Nothing it watches looks wrong, nor is on its way to an alert. A detector that cannot say: False."""
        return False
