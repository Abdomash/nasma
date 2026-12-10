"""Tools as agents see them: a JSON schema and an async function.

This is the only thing the environment and the channels hand to agents, so it
lives below both. Schemas use the OpenAI function-calling shape, which every
model adapter translates from.
"""

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

Handler = Callable[[dict[str, Any]], Awaitable[str]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Handler

    def schema(self) -> dict[str, Any]:
        return {
            'type': 'function',
            'function': {'name': self.name, 'description': self.description, 'parameters': self.parameters},
        }


class ToolSet:
    """An agent's tools, by name. Later tools with the same name replace earlier ones."""

    def __init__(self, tools: Iterable[Tool] = ()):
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            self._tools[tool.name] = tool

    def __add__(self, other: 'ToolSet') -> 'ToolSet':
        return ToolSet([*self._tools.values(), *other._tools.values()])

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)

    @property
    def names(self) -> list[str]:
        return list(self._tools)

    def schemas(self) -> list[dict[str, Any]]:
        return [t.schema() for t in self._tools.values()]

    async def call(self, name: str, arguments: dict[str, Any]) -> str:
        tool = self._tools.get(name)
        if tool is None:
            return f'Error: unknown tool {name!r}; available: {", ".join(self._tools)}'
        return await tool.handler(arguments)


def object_schema(properties: dict[str, Any], required: Iterable[str] = ()) -> dict[str, Any]:
    return {'type': 'object', 'properties': properties, 'required': list(required)}


def clip(text: str, limit: int) -> str:
    """*text* cut to *limit* characters, with a line saying how much was cut: a partial table is not the whole."""
    if len(text) <= limit:
        return text
    return f'{text[:limit]}\n[output cut: {len(text) - limit} of {len(text)} characters not shown]'
