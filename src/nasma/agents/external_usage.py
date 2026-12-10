"""What an external agent's CLI says it spent, read from its output as it runs.

Two documented output formats are read, one JSON object per line:

- Claude Code, ``--output-format stream-json --verbose``: each ``assistant`` message carries
  the model and the usage of the model request it came from, and the final ``result`` holds the
  totals (``num_turns``, ``usage``, ``modelUsage``, ``total_cost_usd``). ``--output-format json``
  prints only the ``result`` (as one array of messages with ``--verbose``). A process stopped
  before its ``result`` keeps the usage of the messages it streamed, but no cost, and their
  output tokens are low: Claude Code records a response's usage as the response starts.
  Messages from ``<synthetic>`` (an error Claude Code reports itself, such as a missing login)
  are no model request.
- Codex, ``exec --json``: ``turn.completed`` carries the thread's usage so far, so the last one
  holds the total. An interrupted turn prints none, but its session file (``rollout-*.jsonl``
  under ``$CODEX_HOME/sessions``, not written with ``--ephemeral``) holds a ``token_count`` event
  after each model response, with the thread's total so far: ``rollout_total`` reads the last
  one. Codex reports neither its model nor how many model requests a turn made.

The meter also notes the error a CLI reports from its provider (``error``: a Claude ``result``
marked ``is_error``, a ``<synthetic>`` message that starts ``API Error``, a Codex ``turn.failed``
or ``error``) and counts the built-in tools it used (``builtin_tool_calls``: a Claude ``tool_use``
that is not one of NASMA's ``mcp__nasma__`` tools, a Codex item that runs a command, edits a file,
searches the web or calls another MCP server).

A resumed session (``claude --continue``, ``codex exec resume``) reports the whole
conversation's total, so adding up its launches counts the earlier ones again.

Any other output reports nothing, and the launch is unmetered.
"""

import codecs
import contextlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models.base import Usage

SYNTHETIC = '<synthetic>'  # Claude Code's name for a message it made itself, not a model
OURS = 'mcp__nasma__'  # Claude Code's name for a tool of NASMA's MCP server (named nasma in mcp.json)
CODEX_OWN = {'agent_message', 'reasoning', 'todo_list', 'error', 'mcp_tool_call'}  # Codex items that use no tool
LIMITS = {'error_max_turns', 'error_max_budget_usd', 'error_max_structured_output_retries'}  # limits, not failures


@dataclass
class Spent:
    usage: Usage
    model_calls: int | None  # None: the CLI does not say how many model requests it made
    cache_write_tokens: int = 0  # prompt tokens written to the provider's cache (in usage.prompt_tokens)


@dataclass
class Meter:
    """Reads a CLI's output as it is written (``feed``) and says what it has spent so far (``spent``)."""

    _decoder: Any = field(default_factory=lambda: codecs.getincrementaldecoder('utf-8')(errors='replace'))
    _partial: str = ''
    _result: dict[str, Any] | None = None
    _messages: dict[str, dict[str, Any]] = field(default_factory=dict)  # Claude: each model response, by id
    _codex: dict[str, Any] | None = None  # Codex: the thread's usage at its last completed turn
    cli: str | None = None  # the CLI whose output this is: claude or codex, once it says
    error: str | None = None  # the last error the CLI reported from its provider
    _retried: bool = False  # the error is a Codex error event, which a completed turn may follow
    _builtin: set[str] = field(default_factory=set)  # the built-in tool calls seen, by id

    @property
    def builtin_tool_calls(self) -> int:
        return len(self._builtin)

    def feed(self, data: bytes, final: bool = False) -> None:
        lines = (self._partial + self._decoder.decode(data, final)).split('\n')
        self._partial = '' if final else lines.pop()
        for line in lines:
            self._read(line.strip())

    def _read(self, line: str) -> None:
        if not line.startswith(('{', '[')):
            return
        try:
            found = json.loads(line)
        except ValueError:
            return
        for event in found if isinstance(found, list) else [found]:
            if isinstance(event, dict):
                self._event(event)

    def _event(self, event: dict[str, Any]) -> None:
        kind, usage = event.get('type'), event.get('usage')
        message = event.get('message')
        if kind in ('system', 'assistant', 'user', 'result'):
            self.cli = self.cli or 'claude'
        elif isinstance(kind, str) and kind.startswith(('thread.', 'turn.', 'item.')):
            self.cli = self.cli or 'codex'
        if kind == 'result':
            if isinstance(usage, dict) or 'total_cost_usd' in event:
                self._result = event
            if event.get('is_error') is True and event.get('subtype') not in LIMITS:
                self.error = str(event.get('result') or event.get('subtype') or 'error')
        elif kind == 'assistant' and isinstance(message, dict):
            self._claude_tools(message)
            if message.get('model') == SYNTHETIC:
                if (text := _text(message)).startswith('API Error'):
                    self.error = text
            elif isinstance(message.get('usage'), dict):
                # one response may stream as several messages (one per content block), with the same id and usage
                self._messages[str(message.get('id') or len(self._messages))] = message
        elif kind == 'turn.completed' and isinstance(usage, dict):
            self._codex = usage
            if self._retried:  # an error event before a turn that completed was a retry that worked
                self.error, self._retried = None, False
        elif kind in ('turn.failed', 'error'):
            found = event.get('error')
            self.error = str((found.get('message') if isinstance(found, dict) else found) or event.get('message'))
            self._retried = kind == 'error'
        elif kind in ('item.started', 'item.completed') and isinstance(item := event.get('item'), dict):
            kind = item.get('type')
            if kind not in CODEX_OWN or (kind == 'mcp_tool_call' and item.get('server') != 'nasma'):
                self._builtin.add(str(item.get('id') or len(self._builtin)))

    def _claude_tools(self, message: dict[str, Any]) -> None:
        for block in message.get('content') or []:
            used = isinstance(block, dict) and block.get('type') in ('tool_use', 'server_tool_use')
            if used and not str(block.get('name', '')).startswith(OURS):
                self._builtin.add(str(block.get('id') or len(self._builtin)))

    def codex_total(self, total: dict[str, Any]) -> None:
        """A Codex thread total read elsewhere (``rollout_total``): kept when it counts more than the output's."""
        if self._codex is None or _int(total.get('input_tokens')) > _int(self._codex.get('input_tokens')):
            self._codex = total
            self.cli = self.cli or 'codex'

    def spent(self) -> Spent | None:
        """Everything reported so far, or None when the output holds no usage."""
        if self._result is not None:
            return _claude_result(self._result, self._messages)
        if self._messages:
            return _claude_messages(self._messages)
        if self._codex is not None:
            return _codex(self._codex)
        return None


def _int(value: Any) -> int:
    return value if isinstance(value, int) else 0


def _text(message: dict[str, Any]) -> str:
    content = message.get('content')
    if isinstance(content, str):
        return content
    return ''.join(str(b.get('text', '')) for b in content or [] if isinstance(b, dict) and b.get('type') == 'text')


def _claude_tokens(usage: dict[str, Any]) -> tuple[int, int, int, int]:
    """Prompt tokens (cache reads and writes included), cached tokens, completion tokens and cache writes."""
    cached = _int(usage.get('cache_read_input_tokens', usage.get('cacheReadInputTokens')))
    written = _int(usage.get('cache_creation_input_tokens', usage.get('cacheCreationInputTokens')))
    prompt = _int(usage.get('input_tokens', usage.get('inputTokens'))) + cached + written
    return prompt, cached, _int(usage.get('output_tokens', usage.get('outputTokens'))), written


def _claude_messages(messages: dict[str, dict[str, Any]]) -> Spent:
    prompt = cached = completion = written = 0
    by_model: dict[str, int] = {}
    for message in messages.values():
        p, c, o, w = _claude_tokens(message['usage'])
        prompt, cached, completion, written = prompt + p, cached + c, completion + o, written + w
        if model := message.get('model'):
            by_model[model] = by_model.get(model, 0) + p + o
    usage = Usage(prompt_tokens=prompt, cached_tokens=cached, completion_tokens=completion)
    usage.served_model = max(by_model, key=by_model.__getitem__) if by_model else None
    return Spent(usage, model_calls=len(messages), cache_write_tokens=written)


def _claude_result(result: dict[str, Any], messages: dict[str, dict[str, Any]]) -> Spent:
    # modelUsage counts every model the CLI used (its small helper model too); usage only the main one
    found = result.get('modelUsage')
    per_model: dict[str, Any] = (
        {m: u for m, u in found.items() if isinstance(u, dict) and m != SYNTHETIC} if isinstance(found, dict) else {}
    )
    parts = list(per_model.values()) or [result.get('usage') or {}]
    totals = [_claude_tokens(u) for u in parts]
    usage = Usage(
        prompt_tokens=sum(t[0] for t in totals),
        cached_tokens=sum(t[1] for t in totals),
        completion_tokens=sum(t[2] for t in totals),
        reasoning_tokens=sum(_int(u.get('thinkingTokens')) for u in parts),  # part of the output tokens
        cost_usd=cost if isinstance(cost := result.get('total_cost_usd'), int | float) else None,
        latency_s=_int(result.get('duration_api_ms')) / 1000,
    )
    if per_model:
        usage.served_model = max(per_model, key=lambda m: sum(_claude_tokens(per_model[m])[:3:2]))
    else:
        usage.served_model = _claude_messages(messages).usage.served_model if messages else None
    turns = result.get('num_turns')
    calls = max(turns if isinstance(turns, int) else 0, len(messages)) or None
    return Spent(usage, model_calls=calls, cache_write_tokens=sum(t[3] for t in totals))


def rollout_total(paths: list[Path]) -> dict[str, Any] | None:
    """The thread total of the last ``token_count`` event in Codex session files, or None."""
    total = None
    for path in paths:
        with contextlib.suppress(OSError):
            for line in path.read_text(errors='replace').splitlines():
                if '"token_count"' not in line:
                    continue
                with contextlib.suppress(ValueError):
                    payload = json.loads(line).get('payload') or {}
                    found = (payload.get('info') or {}).get('total_token_usage')
                    if payload.get('type') == 'token_count' and isinstance(found, dict):
                        total = found
    return total


def _codex(total: dict[str, Any]) -> Spent:
    usage = Usage(
        prompt_tokens=_int(total.get('input_tokens')),  # cached input is part of it
        cached_tokens=_int(total.get('cached_input_tokens')),
        completion_tokens=_int(total.get('output_tokens')),
        reasoning_tokens=_int(total.get('reasoning_output_tokens')),
    )
    return Spent(usage, model_calls=None)
