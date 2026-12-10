"""Anthropic's Messages API, for models used directly rather than through an OpenAI-compatible gateway.

Translates the harness's OpenAI-format transcript: the system message becomes
``system``, assistant tool calls become ``tool_use`` blocks, and tool results
become ``tool_result`` blocks in user turns (consecutive ones merged). An
assistant turn keeps Anthropic's own blocks beside it (``anthropic_content``), so
thinking blocks go back as the API expects on a turn that called tools.

The API reports no cost, so ``cost_usd`` comes from the model entry's
``price_usd_per_million_tokens`` when given, and stays unknown otherwise.
"""

import json
import time
from typing import Any

from .base import Model, ModelSpec, ToolCall, Turn, Usage, model_error


def to_anthropic(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    system = '\n\n'.join(str(m.get('content') or '') for m in messages if m.get('role') == 'system')
    out: list[dict[str, Any]] = []

    def add(role: str, blocks: list[dict[str, Any]]) -> None:
        if out and out[-1]['role'] == role:
            out[-1]['content'].extend(blocks)
        else:
            out.append({'role': role, 'content': blocks})

    for m in messages:
        role = m.get('role')
        if role == 'user':
            add('user', [{'type': 'text', 'text': str(m.get('content') or '')}])
        elif role == 'assistant' and _ends_in_answer(m.get('anthropic_content')):
            add('assistant', list(m['anthropic_content']))
        elif role == 'assistant':
            blocks: list[dict[str, Any]] = []
            if m.get('content'):
                blocks.append({'type': 'text', 'text': str(m['content'])})
            for call in m.get('tool_calls') or []:
                function = call.get('function') or {}
                try:
                    arguments = json.loads(function.get('arguments') or '{}')
                except json.JSONDecodeError:
                    arguments = {}
                blocks.append(
                    {'type': 'tool_use', 'id': call['id'], 'name': function.get('name', ''), 'input': arguments}
                )
            add('assistant', blocks or [{'type': 'text', 'text': '(no content)'}])
        elif role == 'tool':
            add(
                'user',
                [
                    {
                        'type': 'tool_result',
                        'tool_use_id': m.get('tool_call_id', ''),
                        'content': str(m.get('content') or ''),
                    }
                ],
            )
    return system, out


def _ends_in_answer(blocks: list[dict[str, Any]] | None) -> bool:
    """Anthropic's own blocks can go back as they came, unless the turn was cut off while still thinking."""
    return bool(blocks) and blocks[-1].get('type') not in ('thinking', 'redacted_thinking')


def to_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            'name': t['function']['name'],
            'description': t['function'].get('description', ''),
            'input_schema': t['function'].get('parameters') or {'type': 'object', 'properties': {}},
        }
        for t in tools
    ]


class AnthropicModel(Model):
    def __init__(self, spec: ModelSpec, *, api_key: str | None, base_url: str | None):
        from anthropic import AsyncAnthropic

        self.spec, self.name = spec, spec.name
        self.model_id = spec.model or spec.name
        self.client = AsyncAnthropic(api_key=api_key, base_url=base_url, timeout=180, max_retries=spec.max_retries)

    async def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Turn:
        system, converted = to_anthropic(messages)
        kwargs: dict[str, Any] = {
            'model': self.model_id,
            'max_tokens': self.spec.max_tokens or 4096,  # well inside the 180 s timeout; thinking shares it
            'messages': converted,
            'tools': to_tools(tools),
        }
        if system:
            kwargs['system'] = system
        if self.spec.temperature is not None:
            kwargs['temperature'] = self.spec.temperature
        if self.spec.extra_body:
            kwargs['extra_body'] = self.spec.extra_body
        started = time.monotonic()
        try:
            response = await self.client.messages.create(**kwargs)
        except Exception as exc:
            raise model_error(self.model_id, exc) from exc
        text = ''.join(b.text for b in response.content if b.type == 'text')
        calls = [
            ToolCall(id=b.id, name=b.name, arguments=dict(b.input) if isinstance(b.input, dict) else {})
            for b in response.content
            if b.type == 'tool_use'
        ]
        message: dict[str, Any] = {
            'role': 'assistant',
            'content': text or None,
            'anthropic_content': [b.model_dump(exclude_none=True) for b in response.content],
        }
        if calls:
            message['tool_calls'] = [
                {'id': c.id, 'type': 'function', 'function': {'name': c.name, 'arguments': json.dumps(c.arguments)}}
                for c in calls
            ]
        u = response.usage
        cache_read = getattr(u, 'cache_read_input_tokens', 0) or 0
        cache_write = getattr(u, 'cache_creation_input_tokens', 0) or 0
        usage = Usage(
            prompt_tokens=(u.input_tokens or 0) + cache_read + cache_write,  # input_tokens excludes both
            completion_tokens=u.output_tokens or 0,
            cached_tokens=cache_read,
            latency_s=time.monotonic() - started,
            served_model=response.model,
            provider='anthropic',
        )
        usage.cost_usd = self.spec.cost(usage, cache_write_tokens=cache_write)
        return Turn(message=message, tool_calls=calls, usage=usage, stop_reason=response.stop_reason)

    async def close(self) -> None:
        await self.client.close()
