"""What a channel is: how organizations' agents reach each other.

A channel starts before the agents and stops after them. It tells each agent
how to use it (``prompt``), gives it tools (``tools``), delivers incoming
messages into the coordinator's inbox, and publishes every message that crosses
an organization boundary as a ``channel.message`` event (for disclosure and
partner-targeting metrics). ``record`` returns protocol-level details at the end.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from ...telemetry import EventBus
from ...tools import ToolSet
from ..coordinator import Coordinator


@dataclass
class OrgCard:
    """What other organizations are told about one organization."""

    org: str
    description: str
    skill_id: str = 'operations'
    skill_name: str = 'Operations'
    skill_description: str = ''


@dataclass
class ChannelContext:
    orgs: list[str]
    coordinator: Coordinator
    bus: EventBus
    cards: dict[str, OrgCard] = field(default_factory=dict)


class Channel(ABC):
    name: str = 'channel'

    async def start(self, ctx: ChannelContext) -> None:
        self.ctx = ctx

    async def stop(self) -> None:
        pass

    @abstractmethod
    def prompt(self, org: str) -> str: ...

    def tools(self, org: str) -> ToolSet:
        return ToolSet()

    def record(self) -> dict[str, Any]:
        return {'protocol': self.name}

    def partners(self, org: str) -> list[str]:
        return [o for o in self.ctx.orgs if o != org]

    def log(self, kind: str, sender: str, recipient: str, text: str, **extra: Any) -> None:
        self.ctx.bus.emit(
            'channel.message',
            sender,
            {'channel': self.name, 'kind': kind, 'sender': sender, 'recipient': recipient, 'text': text, **extra},
        )
