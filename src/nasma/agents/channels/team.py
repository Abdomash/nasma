"""Messages inside an organization's team: between an agent and its manager.

An agent reaches the agent above it as ``manager`` and the agents directly under it by
name, with one tool, ``message_team``. A message lands in the other's inbox and is
published as ``team.message``, visible to the organization. It is not a
``channel.message``: nothing here crosses an organization boundary, so the metrics on
what organizations tell each other do not count it.
"""

from dataclasses import dataclass, field
from typing import Any

from ...tools import Tool, ToolSet, object_schema
from .base import Channel

ACCESS = {
    'read': 'You can read their nodes but not change them. When one needs a change, tell the agent that operates it',
    'write': 'You can read and change their nodes yourself, or hand the work to the agent that operates them',
    'none': 'You cannot inspect or change their nodes yourself. To learn about one or have it changed, '
    'ask the agent that operates it',
}


@dataclass(frozen=True)
class Place:
    """Where one agent sits in its team."""

    org: str
    manager: str | None = None  # the agent above it
    team: dict[str, str] = field(default_factory=dict)  # each agent directly under it: its name -> its id
    operates: dict[str, str] = field(default_factory=dict)  # by name: the nodes that agent and its own team operate
    access: str = 'none'  # what it may do on those nodes: none, read or write


class TeamMessages(Channel):
    name = 'team'

    def __init__(self, places: dict[str, Place]):
        self.places = places

    def _reach(self, agent: str) -> list[str]:
        """Whom *agent* can write to: its manager, and the agents directly under it."""
        place = self.places.get(agent)
        return [] if place is None else [*(['manager'] if place.manager else []), *place.team]

    def prompt(self, org: str) -> str:
        place = self.places.get(org)
        if place is None or not self._reach(org):
            return ''
        lines = []
        if place.team:
            lines.append(f"You manage these agents of {place.org}'s operations team:")
            lines += [f'- {name}: {place.operates.get(name) or "no nodes"}' for name in place.team]
            lines.append(f'{ACCESS[place.access]}, with message_team(to, text), and include your evidence.')
        if place.manager:
            lines.append(
                f'Your manager is {place.manager}. Tell it what you found and what you changed, and when a '
                'problem lies outside your nodes, with message_team(to="manager", text).'
            )
        lines.append(
            'Messages from your team arrive in your inbox. Answer one only when it asks for something: '
            'a thank-you or a confirmation needs no reply.'
        )
        return '\n'.join(lines)

    def expect(self, agent: str) -> list[str]:
        """Sentences for *agent*'s brief: who in its team may write to it."""
        place = self.places.get(agent)
        if place is None:
            return []
        return [
            *(['Your manager may message you.'] if place.manager else []),
            *(['The agents in your team may message you.'] if place.team else []),
        ]

    def tools(self, org: str) -> ToolSet:
        place, to = self.places.get(org), self._reach(org)
        if place is None or not to:
            return ToolSet()

        async def send(arguments: dict[str, Any]) -> str:
            who, text = str(arguments.get('to', '')), str(arguments.get('text', '')).strip()
            if who not in to:
                return f'Error: to must be one of {", ".join(to)}'
            if not text:
                return 'Error: text must not be empty'
            up = who == 'manager'
            recipient = place.manager if up else place.team[who]
            assert recipient is not None
            if stopped := self.ctx.coordinator.stopped_text(recipient):
                return f'Not sent. {stopped}'
            sender = org.rsplit('/', 1)[-1] if up else 'manager'  # as the recipient addresses the sender
            self.ctx.coordinator.deliver(recipient, f'[team message from {sender}] {text}')
            self.ctx.bus.emit(
                'team.message',
                org,
                {'sender': org, 'recipient': recipient, 'direction': 'up' if up else 'down', 'text': text},
                visibility=f'org:{place.org}',
            )
            return f'Sent to {who}. Replies arrive as messages.'

        return ToolSet(
            [
                Tool(
                    'message_team',
                    "Send a message to your manager or to an agent under you, in your organization's operations team.",
                    object_schema({'to': {'type': 'string', 'enum': to}, 'text': {'type': 'string'}}, ['to', 'text']),
                    send,
                )
            ]
        )
