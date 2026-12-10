"""Where AgenNet's bus is, kept out of the repository (``settings.local.yaml``, section ``agennet:``)::

agennet:
  kafka: <host>:<port>            # the bus
  events_topic: nasma.events      # where our events go (the topic must exist)
  anomaly_topic: anomaly.transport  # where its alerts come from
  publish_evaluator_events: false # true also publishes ground truth and snapshots
"""

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field


class Settings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kafka: str = Field(description='bootstrap address of the bus')
    events_topic: str = 'nasma.events'
    anomaly_topic: str = 'anomaly.transport'
    publish_evaluator_events: bool = Field(
        default=False, description='also publish evaluator-only events (ground truth, snapshots) to the bus'
    )

    @classmethod
    def load(cls, path: str | None = None, overrides: dict[str, Any] | None = None) -> 'Settings':
        file = Path(path or 'settings.local.yaml')
        raw: dict[str, Any] = {}
        if file.exists():
            raw = dict((yaml.safe_load(file.read_text()) or {}).get('agennet') or {})
        raw.update(overrides or {})
        if 'kafka' not in raw:
            raise ValueError(f'AgenNet settings need kafka (in {file} under agennet:)')
        return cls.model_validate(raw)
