"""A do-nothing baseline: the floor that results are read against, as the oracle is their ceiling.

It finishes on its first turn without reading or changing anything. A false alarm it scores
perfectly on shows what restraint alone earns, and a fault scenario it recovers recovers without
any agent, so it measures nothing about agents.
"""

import json
from typing import Any

from .base import Model, ToolCall, Turn, Usage


class NoOp(Model):
    name = 'noop'

    async def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Turn:
        call = ToolCall(id='call_noop_finish', name='finish', arguments={'summary': 'No action taken.'})
        message = {
            'role': 'assistant',
            'content': None,
            'tool_calls': [
                {
                    'id': call.id,
                    'type': 'function',
                    'function': {'name': call.name, 'arguments': json.dumps(call.arguments)},
                }
            ],
        }
        return Turn(message=message, tool_calls=[call], usage=Usage(cost_usd=0.0))
