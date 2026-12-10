"""What an agent is, and our own agent: a model in a tool-calling loop.

An ``Agent`` works one organization's side of an episode, or its part of it in
a team. It gets an ``AgentContext``: its instructions, its tools (its
organization's operations plus the channel's), and the shared ``Coordinator``
that holds its inbox and the budget. Anything that can do that is an agent: ``HarnessAgent`` (a model in our
loop) or ``ExternalAgent`` (a process we expose the tools to over MCP).

In the loop, each
model call publishes ``agent.turn``, each tool call ``agent.tool``. A model call
is cut off at the deadline, and tool calls are not run once the episode has
stopped or the deadline has passed: the transcript records them as not run.
A turn the provider cut off at its output limit asks the model to continue
instead of counting as the agent being done, up to ``MAX_CONTINUES`` times in a
row; after that the agent goes idle, so one stuck agent cannot spend the
budget. A turn with no tool call also makes the agent idle, as ``finish`` does;
the summary tells the two apart (``stopped_without_finish``). Tool output longer
than ``output_limit`` is cut, with a line saying how much is missing. When the
provider refuses a request as too long (``ModelRequestError``), or ends a turn
with ``model_context_window_exceeded`` (Anthropic), the agent drops out and the
episode goes on without it; that turn is marked ``rejected``.
"""

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from ..telemetry import EventBus
from ..tools import ToolSet, clip
from .coordinator import Coordinator
from .models import Model, ModelError, ModelRequestError

FINISH_TOOL = {
    'type': 'function',
    'function': {
        'name': 'finish',
        'description': 'End your work with a short summary.',
        'parameters': {'type': 'object', 'properties': {'summary': {'type': 'string'}}, 'required': ['summary']},
    },
}
TRUNCATED = {'max_tokens', 'length'}  # stop reasons for a turn cut off at the output limit
# Anthropic's stop reason for a turn cut off because the transcript filled the context window: like a
# request refused as too long, the next call cannot fit either, so it is the agent's outcome
CONTEXT_FULL = {'model_context_window_exceeded'}
CONTINUE = 'Your reply was cut off at the output limit. Continue, more briefly.'
MAX_CONTINUES = 2  # consecutive CONTINUE prompts before the agent goes idle


@dataclass
class AgentContext:
    org: str  # the organization it works for (native: every organization)
    system: str
    brief: str
    tools: ToolSet
    coordinator: Coordinator
    bus: EventBus
    start_idle: bool = False  # on call: no work until something is delivered
    output_limit: int = 3000
    name: str = ''  # which of its organization's agents it is, in a team (default: the only one)

    @property
    def id(self) -> str:
        """What the coordinator and the events call it: its organization's name, or its path in the team."""
        return self.name or self.org


class Agent(ABC):
    name: str = 'agent'

    @abstractmethod
    async def run(self, ctx: AgentContext) -> list[dict[str, Any]]:
        """Work until the episode stops; return the transcript."""

    def tool_schemas(self, ctx: AgentContext) -> list[dict[str, Any]]:
        """The tool schemas it hands its model, as sent (recorded in ``agents.started``)."""
        return ctx.tools.schemas()

    async def close(self) -> None:
        """Release resources; called when the episode ends."""


class HarnessAgent(Agent):
    def __init__(self, model: Model):
        self.model, self.name = model, model.name

    def tool_schemas(self, ctx: AgentContext) -> list[dict[str, Any]]:
        return [FINISH_TOOL, *ctx.tools.schemas()]

    async def run(self, ctx: AgentContext) -> list[dict[str, Any]]:
        me, coordinator, bus = ctx.id, ctx.coordinator, ctx.bus
        visibility = f'org:{ctx.org}'
        messages: list[dict[str, Any]] = [
            {'role': 'system', 'content': ctx.system},
            {'role': 'user', 'content': ctx.brief},
        ]
        if ctx.start_idle:
            coordinator.idle[me] = True
        schemas = self.tool_schemas(ctx)
        continues = 0
        while not coordinator.stopped:
            if coordinator.idle[me] and not await coordinator.wait_for_work(me):
                break
            for item in coordinator.drain(me):
                messages.append({'role': 'user', 'content': item})
            if not coordinator.reserve_call(me):
                break
            try:
                turn = await asyncio.wait_for(self.model.complete(messages, schemas), coordinator.remaining())
            except TimeoutError:
                coordinator.halt('deadline')
                bus.emit(
                    'agent.turn', me, {'call': coordinator.calls, 'stop_reason': 'deadline'}, visibility=visibility
                )
                break
            except ModelRequestError as exc:
                bus.emit('agent.turn', me, {'error': str(exc), 'rejected': True}, visibility=visibility)
                coordinator.drop(me, 'model_request_rejected')
                break
            except ModelError as exc:
                coordinator.halt('model_error')
                bus.emit('agent.turn', me, {'error': str(exc)}, visibility=visibility)
                raise
            coordinator.add_tokens(turn.usage.tokens, me)
            bus.emit(
                'agent.turn',
                me,
                {
                    'call': coordinator.calls,
                    'usage': turn.usage.model_dump(),
                    'content': turn.message.get('content'),
                    'tool_calls': [c.model_dump() for c in turn.tool_calls],
                    'stop_reason': turn.stop_reason,
                    **({'rejected': True} if turn.stop_reason in CONTEXT_FULL else {}),
                },
                visibility=visibility,
            )
            if turn.stop_reason in CONTEXT_FULL:
                coordinator.drop(me, 'model_request_rejected')
                break
            messages.append(turn.message)
            if not turn.tool_calls and turn.stop_reason in TRUNCATED and continues < MAX_CONTINUES:
                continues += 1
                messages.append({'role': 'user', 'content': CONTINUE})
                continue
            continues = 0
            if not turn.tool_calls:
                coordinator.mark_idle(me)
                continue
            finished = False
            for call in turn.tool_calls:
                if call.name == 'finish':
                    output, finished = 'ok', True
                    bus.emit(
                        'agent.tool',
                        me,
                        {'tool': 'finish', 'arguments': call.arguments, 'output': 'ok'},
                        visibility=visibility,
                    )
                elif coordinator.stopped or coordinator.remaining() <= 0:
                    coordinator.halt('deadline')  # keeps an earlier reason
                    output = f'not run: the episode stopped ({coordinator.stop_reason})'
                else:
                    output = clip(str(await ctx.tools.call(call.name, call.arguments)), ctx.output_limit)
                    bus.emit(
                        'agent.tool',
                        me,
                        {'tool': call.name, 'arguments': call.arguments, 'output': output},
                        visibility=visibility,
                    )
                messages.append({'role': 'tool', 'tool_call_id': call.id, 'content': output})
            if finished:
                coordinator.mark_idle(me)
        return messages

    async def close(self) -> None:
        await self.model.close()
