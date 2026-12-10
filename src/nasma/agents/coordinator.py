"""Episode scheduling for concurrent organization agents.

Pure asyncio. The agents stop when every agent is idle with an empty inbox,
when the model-call or token budget is spent, or at the deadline. The budget is
shared by every agent, or (``per_agent``) each agent has its own: an agent that
has spent its own drops out alone, and the episode goes on without it. The token
budget is checked before each call, so the call in flight when it runs out
completes, and can take the total past it; no further call starts. Every wait is
bounded by the deadline, so a stalled peer never blocks the episode.
"""

import asyncio
import math
import time
from collections import Counter
from collections.abc import Callable
from typing import Any


class Coordinator:
    def __init__(
        self,
        orgs: list[str],
        *,
        max_calls: int,
        deadline_at: float = math.inf,
        max_tokens: int | None = None,
        per_agent: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.max_calls, self.deadline_at, self.clock = max_calls, deadline_at, clock
        self.max_tokens, self.per_agent = max_tokens, per_agent
        self.calls = 0  # every agent's, in either mode
        self.tokens = 0
        self.calls_by: Counter[str] = Counter()
        self.tokens_by: Counter[str] = Counter()
        self.dropped: dict[str, str] = {}  # agents out before the episode ended, and why
        self.on_drop: list[Callable[[str], None]] = []  # channels: answer what is waiting for a dropped agent
        self.inbox: dict[str, list[Any]] = {org: [] for org in orgs}
        self.idle = {org: False for org in orgs}
        self.stop_reason: str | None = None
        self.holds = 0  # running triggers: idle agents stay on call while any may still hand over work
        self._changed = asyncio.Event()

    @property
    def stopped(self) -> bool:
        return self.stop_reason is not None

    def remaining(self) -> float:
        return max(0.0, self.deadline_at - self.clock())

    def halt(self, reason: str) -> None:
        if self.stop_reason is None:
            self.stop_reason = reason
        self._changed.set()

    def _spent(self, calls: int, tokens: int) -> str | None:
        if calls >= self.max_calls:
            return 'call_budget_exhausted'
        if self.max_tokens is not None and tokens >= self.max_tokens:
            return 'token_budget_exhausted'
        return None

    def reserve_call(self, agent: str | None = None) -> bool:
        """Take one model call for *agent*; False when it may make no more (the episode, or it alone, stops)."""
        if self.stopped or agent in self.dropped:
            return False
        if self.clock() >= self.deadline_at:
            self.halt('deadline')
            return False
        if self.per_agent and agent is not None:
            if reason := self._spent(self.calls_by[agent], self.tokens_by[agent]):
                self.drop(agent, reason)
                return False
        elif reason := self._spent(self.calls, self.tokens):
            self.halt(reason)
            return False
        self.calls += 1
        if agent is not None:
            self.calls_by[agent] += 1
        return True

    def add_tokens(self, count: int, agent: str | None = None) -> None:
        self.tokens += count
        if agent is not None:
            self.tokens_by[agent] += count

    def drop(self, agent: str, reason: str) -> None:
        """*agent* can do no more (its budget is spent, or its provider refuses its requests): the others go on.

        What is delivered to it later stays unread, and the channels tell whoever waits on it that it has
        stopped. When the drop leaves the episode quiet (every agent dropped, or every other one idle with
        nothing to read and no trigger holding it open), the episode stops for *reason*; if it goes on and
        ends otherwise, ``dropped`` still records it.
        """
        self.dropped[agent] = reason
        self.idle[agent] = True
        for tell in self.on_drop:
            tell(agent)
        if all(a in self.dropped for a in self.idle) or (not self.holds and self.quiet()):
            self.halt(reason)
        self._changed.set()

    def stopped_text(self, agent: str) -> str | None:
        """What a sender is told instead of a delivery, once *agent* has dropped out."""
        return f'The {agent} agent has stopped and will not read this.' if agent in self.dropped else None

    def deliver(self, recipient: str, item: Any) -> None:
        """Queue *item* for *recipient* and wake it if it had finished."""
        self.inbox[recipient].append(item)
        if recipient not in self.dropped:
            self.idle[recipient] = False
        self._changed.set()

    def drain(self, org: str) -> list[Any]:
        items, self.inbox[org] = self.inbox[org], []
        return items

    def mark_idle(self, org: str) -> None:
        self.idle[org] = True
        self._check_done()
        self._changed.set()

    def _check_done(self) -> None:
        if self.holds:
            return
        if self.quiet():
            self.halt('all_agents_finished')

    def quiet(self) -> bool:
        """Every agent is idle and no inbox holds work (for an agent that dropped out, none it will read)."""
        return all(self.idle.values()) and not any(v for a, v in self.inbox.items() if a not in self.dropped)

    def hold(self) -> None:
        """Keep the episode open while idle (a trigger may still hand over work)."""
        self.holds += 1

    def release(self) -> None:
        """Drop one hold; end the episode now if none is left and every agent is idle."""
        self.holds = max(0, self.holds - 1)
        self._check_done()
        self._changed.set()

    async def wait_for_work(self, org: str) -> bool:
        """Block an idle agent until it has work (True) or the episode stops (False)."""
        while not self.stopped:
            if not self.idle[org] or self.inbox[org]:
                self.idle[org] = False
                return True
            self._check_done()
            if self.stopped:
                break
            remaining = self.deadline_at - self.clock()
            if remaining <= 0:
                self.halt('deadline')
                break
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), remaining)
            except TimeoutError:
                pass
        return False
