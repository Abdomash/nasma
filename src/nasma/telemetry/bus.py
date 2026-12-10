"""In-process publish/subscribe for one episode.

Everything that happens in an episode is published here: the runner, the
gateway, workloads, agents, channels and monitors. Sinks (files, Kafka) and
subscribers (monitors, the alert trigger) consume it. Publishing never blocks:
each subscriber has its own unbounded queue.
"""

import asyncio
import time
from collections.abc import Callable
from typing import Any, Protocol

from .events import Event, Visibility, make


class Sink(Protocol):
    """Where events go: a file, a broker. ``write`` must not block for long."""

    def write(self, event: Event) -> None: ...
    def close(self) -> None: ...


class EventBus:
    def __init__(self, episode: str = '', *, clock: Callable[[], float] = time.monotonic):
        self.episode = episode
        self.clock = clock
        self.started = clock()
        self.sinks: list[Sink] = []
        self.history: list[Event] = []
        self._queues: list[tuple[Callable[[Event], bool], asyncio.Queue[Event | None]]] = []

    def now(self) -> float:
        """Seconds since the episode started."""
        return self.clock() - self.started

    def add_sink(self, sink: Sink) -> None:
        self.sinks.append(sink)

    def emit(
        self,
        kind: str,
        source: str,
        data: dict[str, Any] | None = None,
        *,
        subject: str | None = None,
        visibility: Visibility = 'evaluator',
    ) -> Event:
        event = make(kind, source, data, subject=subject, visibility=visibility, episode=self.episode, t=self.now())
        self.publish(event)
        return event

    def publish(self, event: Event) -> None:
        self.history.append(event)
        for sink in self.sinks:
            sink.write(event)
        for accept, queue in self._queues:
            if accept(event):
                queue.put_nowait(event)

    def queue(self, accept: Callable[[Event], bool]) -> asyncio.Queue[Event | None]:
        """A queue receiving events that *accept* returns True for, until ``unsubscribe``."""
        queue: asyncio.Queue[Event | None] = asyncio.Queue()
        self._queues.append((accept, queue))
        return queue

    def unsubscribe(self, queue: asyncio.Queue[Event | None]) -> None:
        self._queues = [(a, q) for a, q in self._queues if q is not queue]

    def of(self, kind: str) -> list[Event]:
        return [e for e in self.history if e.kind == kind]

    def close(self) -> None:
        for _, queue in self._queues:
            queue.put_nowait(None)
        for sink in self.sinks:
            sink.close()
