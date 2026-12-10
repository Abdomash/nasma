"""What a sensor is: a reading of the network that one organization could take itself.

A sensor reads through a monitor's ``OrgView``: scoped to the organization's
nodes and read-only. It never sees the evaluator's workload samples or fault
labels, so detectors can only use signals an operator really has.
"""

from abc import ABC, abstractmethod
from typing import Any, ClassVar, cast

from pydantic import BaseModel, ConfigDict, Field

from ...telemetry.series import Metric
from ..access import OrgView


class SensorParams(BaseModel):
    """What every sensor takes. A sensor kind lists its own parameters in a subclass that forbids others."""

    model_config = ConfigDict(extra='allow')
    every_s: float = Field(default=2.0, gt=0, description='seconds between readings')


class Strict(SensorParams):
    model_config = ConfigDict(extra='forbid')


class Sensor[P: SensorParams](ABC):
    kind: ClassVar[str]
    operations: ClassVar[frozenset[str]] = frozenset()  # what it reads, checked against the backend
    Params: ClassVar[type[SensorParams]] = SensorParams

    def __init__(self, params: dict[str, Any]):
        self.params = cast(P, self.Params.model_validate(params))
        self.every = self.params.every_s

    @abstractmethod
    async def read(self, view: OrgView, t: float) -> list[Metric]:
        """One reading at episode time *t*."""
