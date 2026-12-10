"""A stand-in for Claude Code and Codex: prints what their headless modes print about usage, then exits or hangs.

fake_cli.py claude        Claude Code, --output-format stream-json --verbose: two model responses, then the result
fake_cli.py claude-stuck  the same responses, then hangs; SIGINT ends the turn with its result, as Claude Code does
fake_cli.py claude-deaf   the same, but SIGINT does nothing: stopped, it leaves no result
fake_cli.py claude-big    one response per 0.2 s, 1000 tokens each, until stopped
fake_cli.py no-login      Claude Code without a login: a <synthetic> message, an error result, exit 1
fake_cli.py codex         Codex, exec --json: two turns, each turn.completed with the thread's total so far
fake_cli.py codex-stuck   a Codex turn that never completes: no usage
fake_cli.py codex-rollout the same, but its session file in $CODEX_HOME/sessions has a token_count so far
fake_cli.py env           no usage: prints its environment as JSON

These call NASMA's echo tool over MCP at URL first:
fake_cli.py codex-tools URL N       Codex calling the tool N times in one turn, then the turn's usage
fake_cli.py codex-failed URL        Codex that runs a shell command, then fails its turn on a provider error, exit 1
fake_cli.py claude-api-error URL    Claude Code whose provider fails after one response: an API Error, exit 1
fake_cli.py claude-too-long URL     the same, but the provider refuses the prompt as too long
fake_cli.py claude-builtin URL      Claude Code using its Bash tool besides NASMA's echo, then the result
"""

import asyncio
import json
import os
import signal
import sys
import time


def say(event):
    print(json.dumps(event), flush=True)


def assistant(i, model='claude-sonnet-4-5', tokens=100):
    usage = {
        'input_tokens': 10,
        'cache_creation_input_tokens': 5,
        'cache_read_input_tokens': tokens,
        'output_tokens': 20,
    }
    return {'type': 'assistant', 'message': {'id': f'msg_{i}', 'model': model, 'usage': usage, 'content': []}}


def result():
    per_model = {
        'inputTokens': 20,
        'cacheCreationInputTokens': 10,
        'cacheReadInputTokens': 200,
        'outputTokens': 40,
        'thinkingTokens': 12,  # part of the output tokens
    }
    say(
        {
            'type': 'result',
            'subtype': 'success',
            'num_turns': 2,
            'duration_api_ms': 1500,
            'total_cost_usd': 0.0123,
            'usage': {'input_tokens': 20, 'output_tokens': 40},
            'modelUsage': {
                'claude-sonnet-4-5': per_model,
                'claude-haiku-4-5': {'inputTokens': 3, 'outputTokens': 1},
            },
        }
    )


def echo(url, times=1):
    from mcp import Client

    async def calls():
        async with Client(url) as client:
            for i in range(times):
                await client.call_tool('echo', {'text': str(i)})
                await asyncio.sleep(0.05)

    asyncio.run(calls())


def api_error(text):
    say(
        {
            'type': 'assistant',
            'message': {'id': 'x1', 'model': '<synthetic>', 'content': [{'type': 'text', 'text': text}]},
        }
    )
    say({'type': 'result', 'subtype': 'success', 'is_error': True, 'result': text, 'num_turns': 2, 'usage': {}})
    sys.exit(1)


def interrupted(*_):
    result()
    sys.exit(130)


mode = sys.argv[1]
if mode in ('codex-tools', 'codex-failed'):
    say({'type': 'thread.started', 'thread_id': 't'})
    say({'type': 'turn.started'})
    echo(sys.argv[2], int(sys.argv[3]) if mode == 'codex-tools' else 1)
    if mode == 'codex-failed':
        item = {'id': 'item_1', 'type': 'command_execution', 'command': 'cat /etc/hostname', 'status': 'completed'}
        say({'type': 'item.completed', 'item': item})
        say({'type': 'error', 'message': 'Reconnecting... 1/5'})
        say({'type': 'turn.failed', 'error': {'message': 'unexpected status 401 Unauthorized'}})
        sys.exit(1)
    say({'type': 'turn.completed', 'usage': {'input_tokens': 100, 'cached_input_tokens': 60, 'output_tokens': 7}})
elif mode in ('claude-api-error', 'claude-too-long', 'claude-builtin'):
    say({'type': 'system', 'subtype': 'init', 'model': 'claude-sonnet-4-5', 'session_id': 's'})
    say(assistant(1))
    echo(sys.argv[2])
    if mode == 'claude-builtin':
        message = assistant(2)
        message['message']['content'] = [
            {'type': 'tool_use', 'id': 'toolu_1', 'name': 'Bash', 'input': {'command': 'ls /work/runs'}},
            {'type': 'tool_use', 'id': 'toolu_2', 'name': 'mcp__nasma__echo', 'input': {'text': 'x'}},
        ]
        say(message)
        say(message)  # streamed once per content block: the same tool calls again
        result()
    else:
        api_error('API Error: 529 Overloaded' if mode == 'claude-api-error' else 'Prompt is too long')
elif mode == 'no-login':
    zero = {'input_tokens': 0, 'output_tokens': 0}
    say({'type': 'system', 'subtype': 'init', 'model': 'claude-sonnet-4-5'})
    say({'type': 'assistant', 'message': {'id': 'x1', 'model': '<synthetic>', 'usage': zero, 'content': []}})
    say({'type': 'result', 'is_error': True, 'num_turns': 1, 'total_cost_usd': 0, 'usage': zero, 'modelUsage': {}})
    sys.exit(1)
elif mode.startswith('claude'):
    signal.signal(signal.SIGINT, interrupted if mode in ('claude', 'claude-stuck') else signal.SIG_IGN)
    say({'type': 'system', 'subtype': 'init', 'model': 'claude-sonnet-4-5', 'session_id': 's'})
    if mode == 'claude-big':
        for i in range(10_000):
            say(assistant(i, tokens=970))
            time.sleep(0.2)
    say(assistant(1))
    say(assistant(1))  # a second content block of the same response
    say(assistant(2))
    if mode in ('claude-stuck', 'claude-deaf'):
        time.sleep(300)
    result()
elif mode.startswith('codex'):
    say({'type': 'thread.started', 'thread_id': 't'})
    for total in (
        {'input_tokens': 100, 'cached_input_tokens': 60, 'output_tokens': 7},
        {'input_tokens': 200, 'cached_input_tokens': 120, 'output_tokens': 14},
    ):
        say({'type': 'turn.started'})
        if mode == 'codex-rollout':
            sessions = os.path.join(os.environ['CODEX_HOME'], 'sessions', '2026', '11', '30')
            os.makedirs(sessions, exist_ok=True)
            count = {'type': 'token_count', 'info': {'total_token_usage': {**total, 'input_tokens': 150}}}
            with open(os.path.join(sessions, 'rollout-t.jsonl'), 'w') as f:
                f.write(json.dumps({'type': 'session_meta', 'payload': {'id': 't'}}) + '\n')
                f.write(json.dumps({'type': 'event_msg', 'payload': count}) + '\n')
        if mode in ('codex-stuck', 'codex-rollout'):
            time.sleep(300)
        say({'type': 'turn.completed', 'usage': total})
elif mode == 'env':
    print(json.dumps({'cwd': os.getcwd(), 'env': dict(os.environ)}))
