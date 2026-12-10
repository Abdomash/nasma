"""Monitors in an episode: sensors read under an organization's authority, detectors raise alerts.

Monitors start once the baseline holds, before any fault, so detectors learn
what normal looks like and alerts before the injection count as false alarms.
Each reading is a ``sensor.metric`` event and each alert an ``alert`` event
(visible to the organization notified); the alert trigger delivers alerts to agents.
"""

import asyncio
import contextlib
from dataclasses import dataclass, field
from typing import Any

from ..agents import monitors as detectors
from ..agents.monitors.base import Alert
from ..environment import sensors as sensor_registry
from ..environment.access import Gateway
from ..environment.faults import substitute
from ..telemetry import EventBus
from ..telemetry.series import Metric
from .config import MonitorSpec


def requirements(monitors: list[MonitorSpec]) -> set[str]:
    needed: set[str] = set()
    for m in monitors:
        for s in m.sensors:
            cls = sensor_registry.KINDS.get(s.kind)
            if cls is None:
                continue
            ops = set(cls.operations)
            if s.kind == 'probe':
                ops = {'probe.http'} if (s.model_extra or {}).get('url') else {'probe.ping'}
            needed |= ops
    return needed


@dataclass
class Health:
    """Each sensor's latest reading: when it was taken, and whether the detector found it normal."""

    sensors: int = 0
    readings: dict[int, tuple[float, bool]] = field(default_factory=dict)

    def normal_since(self, t: float) -> bool:
        """Every sensor has read since *t* and its latest reading looked normal: a dashboard current and green."""
        return len(self.readings) == self.sensors and all(at >= t and ok for at, ok in self.readings.values())


async def run(
    spec: MonitorSpec,
    gateway: Gateway,
    bus: EventBus,
    stop: asyncio.Event,
    names: dict[str, str],
    pace: float = 1.0,
    health: Health | None = None,
) -> None:
    """One monitor until *stop*: a reading per sensor when it is due, and an alert when the detector fires."""
    health = health or Health()
    view = gateway.org_view(spec.org, kind='monitor', name=f'monitor:{spec.org}')
    detector = detectors.create(spec.detector)
    sensors = [sensor_registry.create(s.kind, substitute(dict(s.model_extra or {}), names)) for s in spec.sensors]
    notify = spec.notify or spec.org
    due = [0.0] * len(sensors)
    health.sensors = len(sensors)
    last_alert = -1e9
    source = f'monitor:{spec.org}'
    while not stop.is_set():
        now = bus.now()
        for i, sensor in enumerate(sensors):
            if now < due[i]:
                continue
            due[i] = now + sensor.every * pace
            at = bus.now()
            try:
                metrics = await sensor.read(view, at)
            except Exception as exc:  # a broken sensor must not end the episode
                health.readings[i] = (at, False)
                bus.emit(
                    'sensor.metric', source, {'sensor': sensor.kind, 'error': repr(exc)}, visibility=f'org:{spec.org}'
                )
                continue
            bus.emit(
                'sensor.metric',
                source,
                {'sensor': sensor.kind, 'metrics': [m.model_dump() for m in metrics]},
                visibility=f'org:{spec.org}',
            )
            alert = detector.observe(metrics)
            health.readings[i] = (at, bool(metrics) and alert is None and detector.quiet())
            if alert and bus.now() - last_alert >= spec.cooldown_s * pace:
                last_alert = bus.now()
                bus.emit(
                    'alert',
                    source,
                    {
                        'org': notify,
                        'monitor': spec.org,
                        'detector': detector.kind,
                        'text': alert.text,
                        'severity': alert.severity,
                        'evidence': alert.evidence,
                        **_about(alert, metrics),
                    },
                    visibility=f'org:{notify}',
                )
        wait = max(0.05, min(due) - bus.now()) if due else 1.0
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), wait)


def _about(alert: Alert, metrics: list[Metric]) -> dict[str, Any]:
    """The nodes an alert is about: the switch or host of each reading behind it, the one its text names first."""
    labels = {m.series: m.labels for m in metrics}
    behind = alert.about or [e.get('series') for e in alert.evidence]  # a detector that does not say: its evidence
    nodes = [labels.get(s, {}).get('switch') or labels.get(s, {}).get('host') for s in behind if s]
    nodes = list(dict.fromkeys(n for n in nodes if n))
    return {'node': nodes[0], 'nodes': nodes} if nodes else {}
