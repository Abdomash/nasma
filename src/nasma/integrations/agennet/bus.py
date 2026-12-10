"""AgenNet's bus (Kafka): our events out, its anomaly alerts in.

- ``KafkaSink`` publishes the episode's events (already CloudEvents) to
  ``events_topic``, keyed by episode, from a thread of its own so a slow broker
  never stalls an episode. Evaluator-only events (ground truth, snapshots) stay
  off the bus unless ``publish_evaluator_events`` is set: the bus is shared with
  another agent system whose alerts reach our agents. The topic must exist.
- ``anomaly_alerts`` reads its anomaly messages and publishes each newly opened
  incident as an ``alert`` for the organization of its domain, so an ``alert``
  trigger wakes our agents on their detectors.

Both need the ``agennet`` extra (aiokafka) and ``kafka`` in the settings.
"""

import asyncio
import contextlib
import json
import logging
import queue
import threading
from typing import Any

from ...telemetry import EventBus
from ...telemetry.events import Event

log = logging.getLogger(__name__)


class KafkaSink:
    def __init__(self, bootstrap: str, topic: str, *, evaluator_events: bool = False):
        self.bootstrap, self.topic, self.evaluator_events = bootstrap, topic, evaluator_events
        self.queue: queue.Queue[Event | None] = queue.Queue()
        self.error: str | None = None  # why events stopped reaching the broker
        self.dropped = 0
        self.thread = threading.Thread(target=self._run, name='nasma-kafka', daemon=True)
        self.thread.start()

    def write(self, event: Event) -> None:
        if not (self.evaluator_events or event.visibility != 'evaluator'):
            return
        if self.error is not None:
            self.dropped += 1
        else:
            self.queue.put(event)

    def close(self) -> None:
        self.queue.put(None)
        self.thread.join(timeout=15)
        unsent = self.dropped + sum(1 for event in list(self.queue.queue) if event is not None)
        if self.error is not None or unsent > 0:
            log.warning('agennet: %d events did not reach %s (%s)', unsent, self.topic, self.error or 'broker too slow')

    def _run(self) -> None:
        try:
            asyncio.run(self._publish())
        except Exception as exc:
            self.error = f'{type(exc).__name__}: {exc}'
            log.warning('agennet: events no longer reach Kafka: %s', self.error)

    async def _publish(self) -> None:
        from aiokafka import AIOKafkaProducer

        producer = AIOKafkaProducer(bootstrap_servers=self.bootstrap)
        await producer.start()
        try:
            while (event := await asyncio.to_thread(self.queue.get)) is not None:
                await producer.send(
                    self.topic, key=event.episode.encode(), value=event.model_dump_json(exclude_none=True).encode()
                )
        finally:
            await producer.stop()


async def anomaly_alerts(bootstrap: str, topic: str, bus: EventBus, stop: asyncio.Event, orgs: set[str]) -> None:
    from aiokafka import AIOKafkaConsumer

    consumer = AIOKafkaConsumer(
        topic, bootstrap_servers=bootstrap, auto_offset_reset='latest', enable_auto_commit=False
    )
    await consumer.start()
    seen: set[str] = set()
    try:
        while not stop.is_set():
            batch = await consumer.getmany(timeout_ms=500)
            for messages in batch.values():
                for message in messages:
                    if message.value is None:
                        continue
                    try:
                        alert = to_alert(message.value, orgs, seen)
                    except (ValueError, TypeError, AttributeError):  # not a contract message: another system's
                        continue
                    if alert is not None:
                        bus.emit('alert', alert.pop('source'), alert, visibility=f'org:{alert["org"]}')
    finally:
        with contextlib.suppress(Exception):
            await consumer.stop()


def to_alert(raw: bytes | str | dict[str, Any], orgs: set[str], seen: set[str]) -> dict[str, Any] | None:
    """An opened incident as an alert for the organization of its domain (None to skip)."""
    event = raw if isinstance(raw, dict) else json.loads(raw)
    if not isinstance(event, dict) or event.get('type') != 'agennet.anomaly.event':
        return None
    data = event.get('data') or {}
    if not isinstance(data, dict):
        return None
    incident, domain = str(data.get('incident_id', '')), str(data.get('domain', ''))
    if data.get('phase') == 'closed' or incident in seen or domain not in orgs:
        return None
    seen.add(incident)
    affected = data['affected'] if isinstance(data.get('affected'), list) else []
    where = ', '.join(str(a.get('mo', '')) if isinstance(a, dict) else str(a) for a in affected[:3])
    hint = data.get('class_hint') or []
    hints = ', '.join(str(h) for h in hint) if isinstance(hint, list) else str(hint)
    text = (
        f'incident {incident} at {data.get("site")}: {data.get("affected_count", len(affected))} elements anomalous'
        + (f' ({where})' if where else '')
        + (f'; possible: {hints}' if hints else '')
    )
    return {
        'source': f'agennet:{data.get("agent", "tier2")}',
        'org': domain,
        'monitor': 'agennet-tier2',
        'detector': 'tier2',
        'text': text,
        'severity': 'major',
        'evidence': affected[:10],
    }
