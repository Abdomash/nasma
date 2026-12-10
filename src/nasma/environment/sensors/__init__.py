"""Sensors by kind."""

from typing import Any

from .app_metrics import AppMetrics
from .base import Sensor
from .port_counters import PortCounters
from .probe import Probe

KINDS: dict[str, type[Sensor]] = {PortCounters.kind: PortCounters, Probe.kind: Probe, AppMetrics.kind: AppMetrics}


def register(cls: type[Sensor]) -> type[Sensor]:
    KINDS[cls.kind] = cls
    return cls


def check(kind: str, params: dict[str, Any]) -> None:
    """Raise ValueError if *params* are not what sensor *kind* takes."""
    if kind not in KINDS:
        raise ValueError(f'unknown sensor {kind!r}; known: {", ".join(KINDS)}')
    try:
        KINDS[kind].Params.model_validate(params)
    except ValueError as exc:
        raise ValueError(f'sensor {kind}: {exc}') from exc


def create(kind: str, params: dict[str, Any]) -> Sensor:
    if kind not in KINDS:
        raise ValueError(f'unknown sensor {kind!r}; known: {", ".join(KINDS)}')
    return KINDS[kind](params)


__all__ = ['KINDS', 'Sensor', 'check', 'create', 'register']
