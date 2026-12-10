"""What every trigger shares: the Pager it hands work over with, and the Trigger base."""

import asyncio
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Iterable
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict

from ...agents.coordinator import Coordinator
from ...environment.topology import NATIVE, Topology
from ...telemetry import Event, EventBus


class TriggerParams(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Events:
    """Events of some kinds since the agents went on call: those already published, then new ones."""

    def __init__(self, pager: 'Pager', kinds: tuple[str, ...]):
        self.pager = pager
        self.queue = pager.bus.queue(lambda e: e.kind in kinds)
        self.pending = deque(e for e in pager.bus.history if e.kind in kinds and e.t >= pager.since)
        self.seen = {e.id for e in self.pending}

    async def next(self, timeout: float | None = None) -> Event | None:
        """The next event; None once the episode stops or *timeout* seconds pass."""
        if self.pending:
            return self.pending.popleft()
        loop = asyncio.get_running_loop()
        until = None if timeout is None else loop.time() + timeout
        while not self.pager.stopped:
            wait = 0.25 if until is None else min(0.25, until - loop.time())
            if wait <= 0:
                return None
            try:
                event = await asyncio.wait_for(self.queue.get(), wait)
            except TimeoutError:
                continue
            if event is not None and event.id not in self.seen:
                return event
        return None

    def close(self) -> None:
        self.pager.bus.unsubscribe(self.queue)


class Pager:
    """How triggers hand work to the agents. Every trigger reads the bus and pages through here."""

    def __init__(
        self,
        bus: EventBus,
        coordinator: Coordinator,
        topology: Topology,
        agents: list[str],
        *,
        pace: float = 1.0,
        faults: int = 0,
        breaks: int = 1,
        operators: dict[str, str] | None = None,
    ):
        # *agents*: the one that answers for each organization (its own, or the native one for all)
        self.bus, self.coordinator, self.topology, self.agents, self.pace = bus, coordinator, topology, agents, pace
        self.faults = faults  # how many faults the episode injects
        self.breaks = breaks  # how many workload.broken events it emits: none when it waits for no break
        self.due = 0  # timed faults still to land: an alert rule keeps listening for them
        self.landed = 0.0  # when the last of them landed: an alert rule's quiet window counts from there
        self.operators = operators or {}  # in a team: each node -> the agent that operates it
        self.since = bus.now()

    @property
    def stopped(self) -> bool:
        return self.coordinator.stopped

    def agent_for(self, org: str) -> str:
        """The agent that does *org*'s work: the native agent when there is one."""
        return NATIVE if NATIVE in self.agents else org

    def agents_about(self, org: str, nodes: Iterable[str]) -> list[str]:
        """Who takes *org*'s work about *nodes*: the agents of its team that operate them, else its own agent."""
        mine = [a for n in nodes if (a := self.operators.get(n, '')).split('/')[0] == org]
        return [self.agent_for(org)] if NATIVE in self.agents or not mine else list(dict.fromkeys(mine))

    def page(self, kind: str, org: str, text: str, to: str | None = None, **data: Any) -> bool:
        """Hand *text* to *org*'s agent, or to *to* in its team, and record it as a ``trigger`` event.

        False if nobody can take it.
        """
        if self.agent_for(org) not in self.agents or self.stopped:
            return False
        to = to or self.agent_for(org)
        self.coordinator.deliver(to, text)
        self.bus.emit('trigger', 'runner', {'kind': kind, 'org': org, 'to': to, 'text': text, **data})
        return True

    def events(self, *kinds: str) -> Events:
        return Events(self, kinds)

    async def sleep(self, seconds: float) -> bool:
        """Wait *seconds* (scaled by the experiment's pace); False if the episode stopped first."""
        loop = asyncio.get_running_loop()
        until = loop.time() + seconds * self.pace
        while not self.stopped:
            left = until - loop.time()
            if left <= 0:
                return True
            await asyncio.sleep(min(0.25, left))
        return False


class Hold:
    """A trigger's holds on the episode: while any is held, idle agents stay on call."""

    def __init__(self, coordinator: Coordinator):
        self.coordinator, self.count = coordinator, 0

    def acquire(self) -> None:
        self.count += 1
        self.coordinator.hold()

    def release(self) -> None:
        if self.count:
            self.count -= 1
            self.coordinator.release()

    def release_all(self) -> None:
        while self.count:
            self.release()


class Trigger(ABC):
    """Something that hands work to agents during an episode.

    It is created with its parameters before the agents go on call, tells each
    agent what to expect, and runs alongside the episode. The episode stays open
    until every trigger's ``run`` has returned and every agent is idle.
    """

    kind: ClassVar[str]
    Params: ClassVar[type[TriggerParams]] = TriggerParams

    def __init__(self, params: dict[str, Any], pager: Pager):
        self.params = self.Params.model_validate(params)
        self.pager = pager
        self.hold = Hold(pager.coordinator)  # held from start() until run returns, unless run lets go sooner

    @classmethod
    def check(cls, params: dict[str, Any], topology: Topology) -> None:
        """Raise ValueError if *params* do not work on *topology*."""
        cls.Params.model_validate(params)

    @abstractmethod
    def expect(self, agent: str) -> str | None:
        """One sentence for *agent*'s brief about what may arrive from this trigger, or None."""

    @abstractmethod
    async def run(self, pager: Pager) -> None:
        """Hand work over; return when nothing more will come."""

    def settled(self) -> bool:
        """Nothing it was meant to wait for is still to come, and no page is still to go out.

        Once the incident is over the episode may end without waiting for the trigger to return.
        A trigger that cannot say: False.
        """
        return False
