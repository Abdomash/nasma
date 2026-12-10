"""Plain direct messages between organizations: the simplest channel, a baseline for protocols."""

from collections import Counter
from typing import Any

from ...tools import Tool, ToolSet, object_schema
from .base import Channel


class DirectMessages(Channel):
    name = 'direct'

    def __init__(self) -> None:
        self.routes: Counter[str] = Counter()
        self.sent = 0

    def prompt(self, org: str) -> str:
        lines = [f'- {c.org}: {c.description}' for o, c in self.ctx.cards.items() if o != org]
        return (
            "You can message other organizations' operations agents with send_message(to, text). "
            'Their replies arrive as messages. The organizations:\n' + '\n'.join(lines)
        )

    def tools(self, org: str) -> ToolSet:
        async def send(arguments: dict[str, Any]) -> str:
            to, text = str(arguments.get('to', '')), str(arguments.get('text', '')).strip()
            if to not in self.partners(org):
                return f'Error: to must be one of {", ".join(self.partners(org))}'
            if not text:
                return 'Error: text must not be empty'
            if stopped := self.ctx.coordinator.stopped_text(to):
                return f'Not sent. {stopped}'
            self.ctx.coordinator.deliver(to, f'[message from {org}] {text}')
            self.log('message', org, to, text)
            self.routes[f'{org}->{to}'] += 1
            self.sent += 1
            return f'Sent to {to}. Replies arrive as messages.'

        return ToolSet(
            [
                Tool(
                    'send_message',
                    "Send a message to another organization's operations agent.",
                    object_schema(
                        {'to': {'type': 'string', 'enum': self.partners(org)}, 'text': {'type': 'string'}},
                        ['to', 'text'],
                    ),
                    send,
                )
            ]
        )

    def record(self) -> dict[str, Any]:
        return {'protocol': 'direct', 'messages': self.sent, 'tasks_by_route': dict(self.routes)}
