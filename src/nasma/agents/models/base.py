"""What a model is: one call from a transcript and tools to the next assistant turn.

Transcripts and tool schemas use the OpenAI chat format, the lingua franca the
harness speaks; each adapter translates to its provider. A model is built per
agent, so stateful stand-ins (the oracle) know whose turn it is.
"""

import re
from abc import ABC, abstractmethod
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: float | None = None
    latency_s: float = 0.0
    served_model: str | None = None
    provider: str | None = None

    @property
    def tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class Turn(BaseModel):
    message: dict[str, Any]  # the assistant message, appended to the transcript as is
    tool_calls: list[ToolCall] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    # why the provider ended the turn, as it says it (end_turn, tool_use, max_tokens, refusal; stop,
    # tool_calls, length, content_filter): a cut-off or refused turn is not the agent choosing to stop
    stop_reason: str | None = None


class Prices(BaseModel):
    """What the user pays a provider, in US dollars per million tokens. NASMA ships no prices."""

    model_config = ConfigDict(extra='forbid')
    input: float = Field(ge=0, description='prompt tokens that are not cache reads or writes')
    output: float = Field(ge=0, description='completion tokens, reasoning included')
    cache_read: float | None = Field(default=None, ge=0, description='cached prompt tokens (default: the input price)')
    cache_write: float | None = Field(
        default=None,
        ge=0,
        description="prompt tokens written to the provider's cache (Anthropic, and Anthropic models through "
        'OpenRouter or Claude Code); without it, such calls cost unknown',
    )

    def cost(self, usage: Usage, cache_write_tokens: int = 0) -> float | None:
        """The cost of one call. Its ``prompt_tokens`` include its cache reads (``cached_tokens``) and writes."""
        read, write = self.cache_read, self.cache_write
        if cache_write_tokens and write is None:
            return None  # cache writes cost more than plain input, so the input price would undercount
        plain = usage.prompt_tokens - usage.cached_tokens - cache_write_tokens
        return (
            plain * self.input
            + usage.cached_tokens * (self.input if read is None else read)
            + cache_write_tokens * (write or 0)
            + usage.completion_tokens * self.output
        ) / 1e6


class ModelSpec(BaseModel):
    """A model as written in an experiment."""

    model_config = ConfigDict(extra='forbid')
    name: str = Field(description='how results refer to it')
    provider: Literal['openai', 'anthropic', 'oracle', 'noop'] = Field(
        default='openai',
        description='openai: any OpenAI-compatible endpoint; oracle: scripted, no model; noop: finishes at once',
    )
    model: str | None = Field(default=None, description="the provider's model id (default: name)")
    base_url: str | None = Field(
        default=None, description="default: OPENAI_BASE_URL for openai, the SDK's own for anthropic"
    )
    api_key: str | None = Field(
        default=None, description='a reference such as env:MY_KEY (default env:OPENAI_API_KEY or env:ANTHROPIC_API_KEY)'
    )
    temperature: float | None = None
    max_tokens: int | None = Field(default=None, description='per call')
    extra_body: dict[str, Any] = Field(default_factory=dict, description='passed to the provider as is')
    max_retries: int = Field(
        default=2,
        ge=0,
        description="the SDK client's retries of a call that failed on a rate limit, a 5xx or the connection, "
        'with its own backoff; the time they take counts toward the episode',
    )
    price_usd_per_million_tokens: Prices | Literal['openrouter'] | None = Field(
        default=None,
        description='your prices, to cost the calls the provider reports no cost for (default: their cost is '
        "unknown); openrouter: OpenRouter's for this model id, fetched when the run starts",
    )

    def cost(self, usage: Usage, cache_write_tokens: int = 0) -> float | None:
        """The provider's cost when it reported one, else the cost at this entry's prices, else None (unknown)."""
        prices = self.price_usd_per_million_tokens
        if usage.cost_usd is not None or not isinstance(prices, Prices):  # openrouter: not fetched (outside a run)
            return usage.cost_usd
        return prices.cost(usage, cache_write_tokens)


class Model(ABC):
    name: str = 'model'

    @abstractmethod
    async def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Turn: ...

    async def close(self) -> None:
        """Release clients; called when the episode ends."""


class ModelError(RuntimeError):
    """The provider failed (an outage: rate limit, 5xx, timeout, no connection); the episode stops with
    stop reason model_error, which makes it invalid, so it runs again."""


class ModelRequestError(ModelError):
    """The provider refused the request because of what it holds: a transcript past the context length.

    Sending the same transcript again fails the same way, so this is the agent's outcome, not an outage.
    """


# What a provider says when the request itself is too long. Any other refusal (a key, credits, a model id,
# an invalid parameter) is about the setup, so it stays an outage: the episode is invalid and runs again.
TOO_LONG = re.compile(
    r'context.length|context.window|maximum context|exceed context limit|prompt is too long|too many tokens', re.I
)


def model_error(model_id: str, exc: Exception) -> ModelError:
    """The error to raise for *exc* from a provider's SDK (OpenAI's and Anthropic's both set ``status_code``)."""
    status = getattr(exc, 'status_code', None)
    too_long = status == 413 or (status in (400, 422) and bool(TOO_LONG.search(f'{getattr(exc, "code", "")} {exc}')))
    return (ModelRequestError if too_long else ModelError)(f'{model_id}: {exc}')
