"""Any OpenAI-compatible chat completions endpoint: OpenAI, OpenRouter, vLLM, Ollama, LM Studio, ...

The endpoint comes from the spec's ``base_url`` or ``OPENAI_BASE_URL``; the key
from the spec's reference or ``OPENAI_API_KEY``. On OpenRouter the response
carries the cost and the upstream provider, and both are recorded.

The assistant message goes back into the transcript with only the tool calls
that were parsed, their arguments as valid JSON and each with an id, so every
call in it gets a tool result and a strict server accepts the next request.
"""

import json
import time
from typing import Any

from .base import Model, ModelError, ModelSpec, ToolCall, Turn, Usage, model_error


class OpenAICompatible(Model):
    def __init__(self, spec: ModelSpec, *, api_key: str | None, base_url: str | None, seed: int | None = None):
        from openai import AsyncOpenAI

        self.spec, self.name, self.seed = spec, spec.name, seed
        self.model_id = spec.model or spec.name
        self.client = AsyncOpenAI(
            api_key=api_key or 'unset', base_url=base_url, timeout=180, max_retries=spec.max_retries
        )
        self.openrouter = 'openrouter.ai' in (base_url or '')

    async def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Turn:
        kwargs: dict[str, Any] = {'model': self.model_id, 'messages': messages}
        if tools:
            kwargs['tools'] = tools
        if self.spec.temperature is not None:
            kwargs['temperature'] = self.spec.temperature
        if self.spec.max_tokens is not None:
            kwargs['max_tokens'] = self.spec.max_tokens
        if self.seed is not None:
            kwargs['seed'] = self.seed  # best effort: providers may ignore it
        extra = dict(self.spec.extra_body)
        if self.openrouter:
            extra.setdefault('usage', {'include': True})
        if extra:
            kwargs['extra_body'] = extra
        started = time.monotonic()
        try:
            response = await self.client.chat.completions.create(**kwargs)
        except Exception as exc:
            raise model_error(self.model_id, exc) from exc
        if not response.choices:
            raise ModelError(f'{self.model_id}: empty response')
        choice = response.choices[0]
        message = choice.message
        calls = []
        for i, c in enumerate(message.tool_calls or []):
            function = getattr(c, 'function', None)
            if function is None or not function.name:
                continue  # nothing to run, so it leaves the transcript too
            try:
                arguments = json.loads(function.arguments or '{}')
            except json.JSONDecodeError:
                arguments = {'_unparsed': function.arguments}
            calls.append(
                ToolCall(
                    id=c.id or f'call_{len(messages)}_{i}',  # some local servers send none
                    name=function.name,
                    arguments=arguments if isinstance(arguments, dict) else {},
                )
            )
        sent = message.model_dump(exclude_none=True)
        sent.pop('tool_calls', None)
        if not calls:
            sent.setdefault('content', '')  # never a bare assistant message, which strict servers refuse
        else:
            sent['tool_calls'] = [
                {'id': c.id, 'type': 'function', 'function': {'name': c.name, 'arguments': json.dumps(c.arguments)}}
                for c in calls
            ]
        raw = response.usage.model_dump() if response.usage else {}
        extra_fields = response.model_extra or {}
        usage = Usage(
            prompt_tokens=raw.get('prompt_tokens') or 0,
            completion_tokens=raw.get('completion_tokens') or 0,
            reasoning_tokens=(raw.get('completion_tokens_details') or {}).get('reasoning_tokens') or 0,
            cached_tokens=(raw.get('prompt_tokens_details') or {}).get('cached_tokens') or 0,
            cost_usd=raw.get('cost'),
            latency_s=time.monotonic() - started,
            served_model=response.model,
            provider=extra_fields.get('provider'),
        )
        details = raw.get('prompt_tokens_details') or {}
        if raw.get('prompt_tokens') is not None and raw.get('completion_tokens') is not None:  # else unknown
            # OpenRouter reports a cost, OpenAI itself does not
            usage.cost_usd = self.spec.cost(usage, cache_write_tokens=details.get('cache_write_tokens') or 0)
        return Turn(
            message=sent,
            tool_calls=calls,
            usage=usage,
            stop_reason=choice.finish_reason,
        )

    async def close(self) -> None:
        await self.client.close()
