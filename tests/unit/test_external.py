"""External agents: an outside process gets the organization's tools over MCP, within the deadline."""

import asyncio
import contextlib
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from nasma.agents.coordinator import Coordinator
from nasma.agents.external import ExternalAgent
from nasma.agents.harness import AgentContext
from nasma.telemetry import EventBus
from nasma.tools import Tool, ToolSet, object_schema

from ..conftest import ROOT

FIXTURES = ROOT / 'tests' / 'fixtures'
FAKE = str(FIXTURES / 'fake_external_agent.py')
CLI = [sys.executable, str(FIXTURES / 'fake_cli.py')]


def tools() -> ToolSet:
    async def echo(arguments):
        return f'echo: {arguments.get("text")}'

    return ToolSet([Tool('echo', 'Echo text.', object_schema({'text': {'type': 'string'}}), echo)])


def context(seconds: float = 60, brief: str = 'b', max_tokens: int | None = None, org: str = 'access') -> AgentContext:
    """One organization's context, with a deadline *seconds* from now."""
    loop = asyncio.get_running_loop()
    coordinator = Coordinator(
        [org], max_calls=10, deadline_at=loop.time() + seconds, clock=loop.time, max_tokens=max_tokens
    )
    return AgentContext(org=org, system='s', brief=brief, tools=tools(), coordinator=coordinator, bus=EventBus('t'))


needs_proc = pytest.mark.skipif(not Path('/proc/net/tcp').exists(), reason='the client check needs Linux /proc')


async def test_an_outside_agent_uses_the_tools_over_mcp_and_every_call_is_recorded():
    ctx = context(brief='customers cannot order')
    log = await ExternalAgent([sys.executable, FAKE, '{mcp_url}', '{brief}']).run(ctx)
    calls = [e.data['tool'] for e in ctx.bus.of('agent.tool')]
    assert calls == ['echo', 'finish']
    assert ctx.bus.of('agent.tool')[0].data['output'] == 'echo: customers cannot ord'
    assert log[-1]['exit_code'] == 0 and '"echo": "echo: customers' in log[-1]['output']
    assert ctx.coordinator.stop_reason == 'all_agents_finished'


async def test_an_outside_agent_in_a_team_works_under_its_own_id():
    loop = asyncio.get_running_loop()
    team = ['fabric', 'fabric/f1-agent']
    coordinator = Coordinator(team, max_calls=10, deadline_at=loop.time() + 60, clock=loop.time)
    coordinator.mark_idle('fabric')  # its manager is not part of this test
    ctx = AgentContext(
        org='fabric',
        name='fabric/f1-agent',
        system='s',
        brief='look at f1',
        tools=tools(),
        coordinator=coordinator,
        bus=EventBus('t'),
    )
    await ExternalAgent([sys.executable, FAKE, '{mcp_url}', '{brief}'], name='external:fabric/f1-agent').run(ctx)
    events = [*ctx.bus.of('agent.turn'), *ctx.bus.of('agent.tool')]
    assert [e.data['tool'] for e in ctx.bus.of('agent.tool')] == ['echo', 'finish']
    assert {(e.source, e.visibility) for e in events} == {('fabric/f1-agent', 'org:fabric')}  # its id, its organization
    assert coordinator.stop_reason == 'all_agents_finished'


async def test_the_deadline_stops_an_outside_agent():
    ctx = context(seconds=1)
    loop = asyncio.get_running_loop()
    started = loop.time()
    await ExternalAgent([sys.executable, '-c', 'import time; time.sleep(60)']).run(ctx)
    assert loop.time() - started < 10 and ctx.coordinator.stop_reason == 'deadline'


async def test_an_outside_agent_gets_a_short_environment_a_home_of_its_own_and_its_workdir_is_removed(monkeypatch):
    monkeypatch.setenv('NASMA_TEST_SECRET', 'x')
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'k')
    monkeypatch.setenv('AWS_REGION', 'us-east-1')  # Claude Code on Bedrock
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', '/home/someone/.claude')  # the user's own: not passed on
    monkeypatch.setenv('XDG_CONFIG_HOME', '/home/someone/.config')
    monkeypatch.setenv('CLAUDE_CODE_OAUTH_TOKEN', 't')
    monkeypatch.setenv('CODEX_API_KEY', 'k')
    monkeypatch.setenv('CLAUDE_CODE_MESSAGING_TOKEN', 'x')  # a Claude Code session that runs NASMA: its own
    monkeypatch.setenv('CLAUDE_EFFORT', 'max')
    agent = ExternalAgent([*CLI, 'env'], env={'EXTRA': '1'})
    seen = json.loads((await agent.run(context()))[-1]['output'])
    env, cwd = seen['env'], Path(seen['cwd'])
    assert {'PATH', 'ANTHROPIC_API_KEY', 'AWS_REGION', 'CLAUDE_CODE_OAUTH_TOKEN', 'CODEX_API_KEY', 'EXTRA'} <= set(env)
    assert not {'NASMA_TEST_SECRET', 'CLAUDE_CODE_MESSAGING_TOKEN', 'CLAUDE_EFFORT'} & set(env)
    home = cwd / 'home'
    assert env['HOME'] == str(home) != os.environ.get('HOME')
    assert (env['CLAUDE_CONFIG_DIR'], env['CODEX_HOME']) == (str(home / '.claude'), str(home / '.codex'))
    assert env['XDG_CONFIG_HOME'] == str(home / '.config')
    assert not cwd.exists()  # removed, with the home in it


async def test_a_relaunch_is_told_every_earlier_message_what_it_did_and_what_arrived_since(tmp_path):
    # a CLI like `claude -p` starts a new session at each launch: the brief is all it knows
    out = tmp_path / 'launches.jsonl'
    ctx = context(seconds=30, brief='You are on call.')
    ctx.start_idle = True
    coordinator = ctx.coordinator
    coordinator.hold()  # a trigger keeps the episode open
    agent = ExternalAgent([sys.executable, str(FIXTURES / 'record_launch.py'), '{mcp_url}', '{brief}', str(out)])
    task = asyncio.create_task(agent.run(ctx))
    messages = [
        'TICKET: customers cannot reach the shop',
        'reply from hosting: the ACL on h1 is fixed, please re-check',
        'reply from fabric: f1 looks fine',
    ]
    for launch, message in enumerate(messages, 1):
        coordinator.deliver('access', message)
        while not out.exists() or len(out.read_text().splitlines()) < launch:
            await asyncio.sleep(0.05)
        while not coordinator.idle['access']:
            await asyncio.sleep(0.05)
    coordinator.release()
    await asyncio.wait_for(task, 20)
    first, second, third = (json.loads(line)['brief'] for line in out.read_text().splitlines())
    assert first == f'You are on call.\n\n{messages[0]}'
    assert second.startswith(first) and 'tool calls, oldest first:\n- read_inbox {}' in second
    assert second.endswith(f'read_inbox returns only what arrives from now on):\n\n{messages[1]}')
    assert third.startswith(f'{first}\n\n{messages[1]}')  # the second launch's message is not lost
    assert third.count('- read_inbox {}') == 2 and third.endswith(messages[2])
    assert all(json.loads(line)['read_inbox'] == 'no messages' for line in out.read_text().splitlines())
    assert coordinator.calls == 3  # each launch takes a call


async def test_a_message_read_with_read_inbox_is_in_every_later_launch_brief(tmp_path):
    out = tmp_path / 'launches.jsonl'
    ctx = context(seconds=30, brief='On call.')
    ctx.start_idle = True
    coordinator = ctx.coordinator
    coordinator.hold()
    command = [sys.executable, str(FIXTURES / 'record_launch.py'), '{mcp_url}', '{brief}', str(out), '--wait']
    task = asyncio.create_task(ExternalAgent(command).run(ctx))
    coordinator.deliver('access', 'TICKET: shop down')
    while not ctx.bus.of('agent.tool'):  # the first launch is polling read_inbox
        await asyncio.sleep(0.05)
    coordinator.deliver('access', 'reply read through read_inbox')
    while not out.exists() or not coordinator.idle['access']:
        await asyncio.sleep(0.05)
    coordinator.deliver('access', 'third message')
    while len(out.read_text().splitlines()) < 2:
        await asyncio.sleep(0.05)
    coordinator.release()
    coordinator.halt('done')
    await asyncio.wait_for(task, 20)
    first, second = (json.loads(line) for line in out.read_text().splitlines())
    assert first['read_inbox'] == 'reply read through read_inbox'
    assert second['brief'].startswith('On call.\n\nTICKET: shop down\n\nreply read through read_inbox\n\n')


def _incoming(task):
    return f'[A2A] Incoming new task {task} from the access agent: check h1\nAnswer it with a2a_respond.'


def _respond(task, state, output='Sent'):
    arguments = {'task_id': task, 'state': state, 'text': 'x'}
    return {'role': 'tool', 'name': 'a2a_respond', 'arguments': arguments, 'output': output}


def test_a_relaunch_brief_does_not_ask_again_for_a_task_already_answered():
    from nasma.agents.external import _relaunch_brief

    task = '123e4567-e89b-12d3-a456-426614174000'
    log = [{'role': 'message', 'text': _incoming(task)}, _respond(task, 'completed')]
    brief = _relaunch_brief('On call.', log, ['[A2A] Update on another task'])
    assert 'Answer it with a2a_respond' not in brief and '(Earlier runs answered it.)' in brief
    assert f'- a2a_respond {{"task_id": "{task}", "state": "completed", "text": "x"}}' in brief


def test_a_task_still_waiting_for_an_answer_is_asked_again():
    from nasma.agents.external import _relaunch_brief

    task = '123e4567-e89b-12d3-a456-426614174000'
    incoming = {'role': 'message', 'text': _incoming(task)}

    def asks(*log):
        return _relaunch_brief('On call.', [incoming, *log], []).count('Answer it with a2a_respond')

    assert asks(_respond(task, 'working')) == 1  # still open
    assert asks(_respond(task, 'completed', output='Error: state must be one of ...')) == 1  # refused
    assert asks(_respond(task, 'rejected')) == 0
    # a process's end or a refused request before the answer has no arguments: not an answer, no error
    ended, refused = {'role': 'process', 'exit_code': 0, 'output': ''}, {'role': 'refused', 'pid': None, 'program': ''}
    assert asks(ended, refused) == 1 and asks(ended, _respond(task, 'completed')) == 0
    # a question ends this turn on it; the requester's follow-up opens it again
    follow_up = {'role': 'message', 'text': _incoming(task).replace('new task', 'follow-up on task')}
    assert asks(_respond(task, 'input_required'), follow_up) == 1


async def test_what_claude_code_reports_is_recorded_and_counted_against_the_budget():
    ctx = context()
    await ExternalAgent([*CLI, 'claude']).run(ctx)
    (turn,) = ctx.bus.of('agent.turn')
    usage = turn.data['usage']
    # the result's per-model totals, cache reads and writes in the prompt; the main model is the one that ran
    assert (usage['prompt_tokens'], usage['cached_tokens'], usage['completion_tokens']) == (233, 200, 41)
    assert usage['cost_usd'] == 0.0123 and usage['latency_s'] == 1.5 and usage['reasoning_tokens'] == 12
    assert usage['served_model'] == 'claude-sonnet-4-5' and turn.data['model_calls'] == 2
    assert (turn.data['exit_code'], turn.data['stopped'], turn.data['tool_calls']) == (0, False, 0)
    assert (ctx.coordinator.calls, ctx.coordinator.tokens) == (2, 274)


async def test_a_claude_code_process_stopped_at_the_deadline_is_interrupted_and_leaves_its_result():
    ctx = context(seconds=2)
    await ExternalAgent([*CLI, 'claude-stuck']).run(ctx)
    assert ctx.coordinator.stop_reason == 'deadline'
    (turn,) = ctx.bus.of('agent.turn')
    assert turn.data['stopped'] and turn.data['usage']['cost_usd'] == 0.0123  # SIGINT: it wrote its result


async def test_a_claude_code_process_that_leaves_no_result_keeps_the_usage_it_streamed():
    ctx = context(seconds=2)
    await ExternalAgent([*CLI, 'claude-deaf']).run(ctx)  # ignores SIGINT; SIGTERM ends it
    (turn,) = ctx.bus.of('agent.turn')
    usage = turn.data['usage']  # two responses (the first streamed twice), no result
    assert (usage['prompt_tokens'], usage['completion_tokens'], usage['cost_usd']) == (230, 40, None)
    assert turn.data['model_calls'] == 2 and usage['served_model'] == 'claude-sonnet-4-5'


async def test_an_outside_agent_is_stopped_once_it_spends_the_token_budget():
    ctx = context(seconds=30, max_tokens=5000)
    loop = asyncio.get_running_loop()
    started = loop.time()
    await ExternalAgent([*CLI, 'claude-big']).run(ctx)
    assert ctx.coordinator.stop_reason == 'token_budget_exhausted' and loop.time() - started < 15
    assert ctx.coordinator.tokens >= 5000


async def test_with_a_budget_per_agent_an_outside_agent_that_spends_its_own_drops_out_alone():
    loop = asyncio.get_running_loop()
    coordinator = Coordinator(
        ['access', 'hosting'],
        max_calls=10,
        max_tokens=5000,
        per_agent=True,
        deadline_at=loop.time() + 30,
        clock=loop.time,
    )
    coordinator.hold()  # a trigger may still hand hosting work: the episode goes on
    ctx = AgentContext(org='access', system='s', brief='b', tools=tools(), coordinator=coordinator, bus=EventBus('t'))
    started = loop.time()
    await ExternalAgent([*CLI, 'claude-big']).run(ctx)
    assert coordinator.dropped == {'access': 'token_budget_exhausted'} and not coordinator.stopped
    assert loop.time() - started < 15 and coordinator.tokens_by['access'] >= 5000
    assert coordinator.calls_by['access'] == coordinator.calls and 'hosting' not in coordinator.tokens_by
    assert ctx.bus.of('agent.turn')[0].data['stopped']  # its process was stopped at the drop
    text = await ExternalAgent(['agent'])._call(ctx, [], 'echo', {'text': 'late'})
    assert text == 'not run: you have stopped (token_budget_exhausted)'


async def test_codex_usage_is_its_last_running_total_and_a_turn_cut_off_reports_none():
    ctx = context()
    await ExternalAgent([*CLI, 'codex', '-m', 'gpt-5-codex']).run(ctx)
    (turn,) = ctx.bus.of('agent.turn')
    usage = turn.data['usage']
    assert (usage['prompt_tokens'], usage['cached_tokens'], usage['completion_tokens']) == (200, 120, 14)
    assert usage['served_model'] is None  # Codex does not say
    # nor how many model requests it made: one, and one after each tool call (it made none)
    assert (turn.data['model_calls'], turn.data['model_calls_estimated']) == (1, True)
    stuck = context(seconds=2)
    await ExternalAgent([*CLI, 'codex-stuck']).run(stuck)
    assert 'usage' not in stuck.bus.of('agent.turn')[0].data  # unmetered
    # unless its session file has a token_count: then the thread's total up to the last response
    cut = context(seconds=2)
    await ExternalAgent([*CLI, 'codex-rollout']).run(cut)
    (turn,) = cut.bus.of('agent.turn')
    assert turn.data['stopped'] and turn.data['usage']['prompt_tokens'] == 150
    assert turn.data['model_calls_estimated'] and cut.coordinator.tokens_by['access'] == 157


def _summary(ctx, command, model='oracle', commands=None):
    from nasma.telemetry.metrics import summarize

    treatment = {'name': 'x', 'agent': 'external', 'command': command, 'commands': commands or {}}
    plan = {'treatment': treatment, 'model': {'name': model}}
    started = ctx.bus.emit('episode.started', 'runner', {'plan': plan})
    return summarize([started, *ctx.bus.of('agent.turn')])


async def test_the_summary_keeps_the_planned_model_and_lists_what_served_and_what_went_unmetered():
    metered, unmetered = context(), context(seconds=2)
    await ExternalAgent([*CLI, 'claude']).run(metered)
    await ExternalAgent([*CLI, 'codex-stuck']).run(unmetered)
    s = _summary(metered, ['claude', '-p', '{brief}', '--model', 'sonnet'])
    assert (s['model'], s['served_models'], s['model_calls'], s['cost_usd']) == (
        'sonnet',
        ['claude-sonnet-4-5'],
        2,
        0.0123,
    )
    assert s['unmetered_agents'] == [] and 'launch_failed' not in s['validity']
    assert s['stopped_without_finish'] == []  # a launch's tool calls are not on its agent.turn
    s = _summary(unmetered, ['codex', 'exec', '--json', '-m', 'gpt-5-codex'])
    assert (s['model'], s['served_models'], s['unmetered_agents']) == ('gpt-5-codex', [], ['access'])
    assert 'launch_failed' not in s['validity']  # stopped at the deadline: not a failed launch
    s = _summary(unmetered, ['docker', 'run', '-m', '2g', 'img', 'codex', 'exec', '--json'])
    assert s['model'] == 'oracle'  # docker's -m is memory; codex names no model, so the experiment's


async def test_a_launch_that_fails_before_any_tool_call_makes_the_episode_invalid():
    ctx = context()
    await ExternalAgent([*CLI, 'no-login']).run(ctx)
    s = _summary(ctx, ['claude', '-p', '{brief}'])
    assert s['failed_launches'] == 1 and 'launch_failed' in s['validity']
    assert s['served_models'] == []  # never <synthetic>


async def test_a_program_that_does_not_exist_is_a_failed_launch():
    ctx = context()
    log = await ExternalAgent(['no-such-cli-nasma-test', '{brief}']).run(ctx)
    (turn,) = ctx.bus.of('agent.turn')
    assert (turn.data['exit_code'], log[-1]['exit_code']) == (127, 127) and 'no-such-cli' in log[-1]['output']
    assert 'launch_failed' in _summary(ctx, ['no-such-cli-nasma-test'])['validity']


async def test_an_mcp_server_that_does_not_start_stops_the_agent_before_its_launch(monkeypatch):
    import socket

    from nasma.agents import external

    with socket.socket() as taken:
        taken.bind(('127.0.0.1', 0))
        taken.listen()
        monkeypatch.setattr(external, '_free_port', lambda: taken.getsockname()[1])
        ctx = context()
        with pytest.raises(RuntimeError, match='did not start'):
            await ExternalAgent([*CLI, 'env']).run(ctx)
    assert ctx.bus.of('agent.turn') == []


def _gone(pid: int) -> bool:
    return not Path(f'/proc/{pid}').exists() or ' Z ' in Path(f'/proc/{pid}/stat').read_text()


@needs_proc
@pytest.mark.parametrize(
    'leave',
    [
        'sleep 300 & echo $! > {out}',  # in its process group
        # in a session of its own, as under bwrap --new-session: found while the process ran
        'setsid sleep 300 & echo $! > {out}; sleep 1.5',
    ],
)
async def test_what_a_process_leaves_running_when_it_ends_is_stopped(tmp_path, leave):
    if 'setsid' in leave and shutil.which('setsid') is None:
        pytest.skip('needs setsid')
    out = tmp_path / 'pid'
    log = await ExternalAgent(['sh', '-c', leave.format(out=out)]).run(context())
    pid = int(out.read_text())
    assert log[-1]['exit_code'] == 0
    for _ in range(50):  # signalled before run returns; give the kernel a moment to reap it
        if _gone(pid):
            break
        await asyncio.sleep(0.05)
    else:
        os.kill(pid, 9)
        raise AssertionError('a process the agent left running outlived it')


@needs_proc
async def test_only_the_launched_process_may_use_its_organizations_tools(tmp_path):
    from mcp import Client

    ctx = context(seconds=30)
    leak = tmp_path / 'url'  # stands for a URL another organization's process found
    wait = 'import sys, time; open(sys.argv[1], "w").write(sys.argv[2]); time.sleep(30)'
    running = asyncio.create_task(ExternalAgent([sys.executable, '-c', wait, str(leak), '{mcp_url}']).run(ctx))
    while not leak.exists() or not leak.read_text():
        await asyncio.sleep(0.05)
    with pytest.raises(Exception):  # noqa: B017 - the client raises its own transport error on a 403
        async with Client(leak.read_text()) as client:
            await client.call_tool('echo', {'text': 'from another organization'})
    ctx.coordinator.halt('done')
    log = await running
    assert ctx.bus.of('agent.tool') == []
    assert (log[0]['role'], log[0]['pid']) == ('refused', os.getpid())  # the refusal is on record
    assert 'command' not in log[0] and log[0]['program']  # its arguments may hold another organization's URL


@needs_proc
async def test_a_launched_agent_in_a_session_of_its_own_still_reaches_its_tools():
    # as under bwrap --new-session: the client is a child of the launched process, in another session
    ctx = context()
    await ExternalAgent(['setsid', '--wait', sys.executable, FAKE, '{mcp_url}', '{brief}']).run(ctx)
    assert [e.data['tool'] for e in ctx.bus.of('agent.tool')] == ['echo', 'finish']


@pytest.mark.skipif(shutil.which('setsid') is None, reason='needs setsid')
async def test_the_deadline_stops_an_agent_in_a_session_of_its_own(tmp_path):
    # setsid, like bwrap --new-session, takes the agent out of the process group the deadline signals
    pidfile = tmp_path / 'pid'
    await ExternalAgent(['setsid', '--wait', 'sh', '-c', f'echo $$ > {pidfile}; exec sleep 300']).run(
        context(seconds=1)
    )
    pid = int(pidfile.read_text())
    for _ in range(50):  # it gets the signal before run returns; give the kernel a moment to reap it
        if not Path(f'/proc/{pid}').exists() or ' Z ' in Path(f'/proc/{pid}/stat').read_text():
            break
        await asyncio.sleep(0.05)
    else:
        os.kill(pid, 9)
        raise AssertionError('the agent outlived its deadline')


async def test_a_call_after_the_stop_is_answered_but_not_counted_as_a_tool_call():
    ctx = context()
    ctx.coordinator.halt('budget')  # stopped while the process was still working
    log = []
    text = await ExternalAgent(['agent'])._call(ctx, log, 'echo', {'text': 'late'})
    assert text == 'not run: the episode stopped (budget)' and log[0]['output'] == text
    assert ctx.bus.of('agent.tool') == []


@pytest.mark.skipif(shutil.which('unshare') is None, reason='needs Linux and unshare')
async def test_the_guard_admits_descendants_and_containers_but_not_a_neighbour():
    from nasma.agents.external import _admitted

    child = await asyncio.create_subprocess_exec('sleep', '30')
    neighbour = await asyncio.create_subprocess_exec('sleep', '30')
    contained = await asyncio.create_subprocess_exec('unshare', '-Urpf', 'sleep', '30')  # a pid namespace of its own
    try:
        assert _admitted(child.pid, launched=os.getpid())  # our child: a descendant
        assert not _admitted(child.pid, launched=neighbour.pid)  # same uid and namespace, another lineage
        children: list[str] = []
        while not children and contained.returncode is None:
            await asyncio.sleep(0.02)
            with contextlib.suppress(FileNotFoundError, ProcessLookupError):  # unshare may exit at once
                children = Path(f'/proc/{contained.pid}/task/{contained.pid}/children').read_text().split()
        if not children:
            pytest.skip('unprivileged user namespaces are off')
        assert _admitted(int(children[0]), launched=child.pid)
    finally:
        for process in (child, neighbour, contained):
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()


async def test_the_command_is_told_its_organization_and_agent():
    show = 'import sys; print(" ".join(sys.argv[1:]))'
    log = await ExternalAgent([sys.executable, '-c', show, '{org}', '{agent}', '{{literal}}']).run(context())
    assert log[-1]['output'].strip() == 'access access {literal}'


async def test_a_codex_launch_is_charged_a_call_per_tool_call_so_the_call_budget_stops_it():
    ctx = context(seconds=30)  # ten calls
    await ExternalAgent([*CLI, 'codex-tools', '{mcp_url}', '200']).run(ctx)
    (turn,) = ctx.bus.of('agent.turn')
    assert ctx.coordinator.stop_reason == 'call_budget_exhausted' and turn.data['stopped']
    assert turn.data['model_calls_estimated'] and turn.data['model_calls'] == 1 + turn.data['tool_calls']
    assert 10 <= turn.data['tool_calls'] < 200  # stopped within about a second of passing the budget


async def test_list_prices_replace_the_cost_the_cli_reports():
    from nasma.agents.models.base import Prices

    claude = context()
    prices = Prices(input=1.0, output=5.0, cache_read=0.1, cache_write=1.25)
    await ExternalAgent([*CLI, 'claude'], prices=prices).run(claude)
    usage = claude.bus.of('agent.turn')[0].data['usage']
    # the result's totals over both models: 23 input, 10 cache writes, 200 cache reads, 41 output
    assert usage['cost_usd'] == pytest.approx((23 * 1.0 + 10 * 1.25 + 200 * 0.1 + 41 * 5.0) / 1e6)
    deaf = context(seconds=2)  # stopped with no result: the streamed responses, now with a cost
    await ExternalAgent([*CLI, 'claude-deaf'], prices=prices).run(deaf)
    usage = deaf.bus.of('agent.turn')[0].data['usage']
    assert usage['cost_usd'] == pytest.approx((20 * 1.0 + 10 * 1.25 + 200 * 0.1 + 40 * 5.0) / 1e6)
    codex = context()
    await ExternalAgent([*CLI, 'codex'], prices=Prices(input=2.0, output=8.0, cache_read=0.5)).run(codex)
    usage = codex.bus.of('agent.turn')[0].data['usage']
    assert usage['cost_usd'] == pytest.approx((80 * 2.0 + 120 * 0.5 + 14 * 8.0) / 1e6)
    s = _summary(codex, ['codex', 'exec', '-m', 'luna'])
    assert s['cost_usd'] == pytest.approx(usage['cost_usd']) and s['model_calls_estimated']


async def test_a_provider_error_after_a_tool_call_makes_the_episode_invalid():
    claude = context()
    await ExternalAgent([*CLI, 'claude-api-error', '{mcp_url}']).run(claude)
    (turn,) = claude.bus.of('agent.turn')
    assert turn.data['cli_error'] == 'API Error: 529 Overloaded' and turn.data['tool_calls'] == 1
    s = _summary(claude, ['claude', '-p', '{brief}'])
    assert 'model_error' in s['validity'] and 'launch_failed' not in s['validity'] and s['cli_errors'] == 1
    codex = context()
    await ExternalAgent([*CLI, 'codex-failed', '{mcp_url}']).run(codex)
    (turn,) = codex.bus.of('agent.turn')
    assert turn.data['cli_error'] == 'unexpected status 401 Unauthorized'
    assert 'model_error' in _summary(codex, ['codex', 'exec'])['validity']


async def test_a_prompt_refused_as_too_long_is_the_agents_outcome_and_the_episode_stays_valid():
    ctx = context()
    await ExternalAgent([*CLI, 'claude-too-long', '{mcp_url}']).run(ctx)
    (turn,) = ctx.bus.of('agent.turn')
    assert turn.data['rejected'] and 'model_error' not in _summary(ctx, ['claude', '-p', '{brief}'])['validity']


async def test_a_cli_retry_that_succeeds_is_no_error():
    from nasma.agents.external_usage import Meter

    meter = Meter()
    lines = [
        {'type': 'thread.started', 'thread_id': 't'},
        {'type': 'error', 'message': 'Reconnecting... 1/5'},
        {'type': 'turn.completed', 'usage': {'input_tokens': 1, 'output_tokens': 1}},
    ]
    meter.feed('\n'.join(json.dumps(line) for line in lines).encode(), final=True)
    assert meter.error is None and meter.cli == 'codex'


async def test_built_in_tool_calls_are_counted_and_nasmas_are_not():
    claude = context()
    await ExternalAgent([*CLI, 'claude-builtin', '{mcp_url}']).run(claude)
    assert claude.bus.of('agent.turn')[0].data['builtin_tool_calls'] == 1  # Bash, once though streamed twice
    codex = context()
    await ExternalAgent([*CLI, 'codex-failed', '{mcp_url}']).run(codex)
    assert codex.bus.of('agent.turn')[0].data['builtin_tool_calls'] == 1  # its shell command
    assert _summary(claude, ['claude'])['builtin_tool_calls'] == 1
    plain = context()
    await ExternalAgent([sys.executable, FAKE, '{mcp_url}', '{brief}']).run(plain)
    assert 'builtin_tool_calls' not in plain.bus.of('agent.turn')[0].data  # no CLI it knows: nothing to say


async def test_a_treatment_whose_organizations_run_different_models_keeps_the_planned_model():
    ctx = context()
    await ExternalAgent([*CLI, 'claude']).run(ctx)
    claude, codex = ['claude', '-p', '{brief}', '--model', 'haiku'], ['codex', 'exec', '-m', 'luna']
    assert _summary(ctx, claude, 'mixed', commands={'transport': codex})['model'] == 'mixed'
    assert _summary(ctx, [], 'mixed', commands={'ran': claude, 'core': claude})['model'] == 'haiku'


# ---- external treatments in an experiment --------------------------------------------------------
CLAUDE = ['claude', '-p', '{brief}', '--model', 'haiku']
CODEX = ['codex', 'exec', '-m', 'luna', '{brief}']


@pytest.mark.parametrize(
    ('treatment', 'problem'),
    [
        ({'command': ['codex', '-c', 'x={a=1}']}, '{a=1}, which is no placeholder'),
        ({'command': ['codex', '{brief']}, "expected '}' before end of string"),
        ({'commands': {'access': ['agent', '{}']}}, '{}, which is no placeholder'),
        ({'agent': 'harness', 'env': {'A': '1'}}, 'env only for agent: external'),
        ({'command': []}, 'needs a command'),
        ({'price_usd_per_million_tokens': {'sonnet': {'input': 1, 'output': 2}}}, 'prices for sonnet'),
        (
            {'commands': {'hosting': CODEX}, 'price_usd_per_million_tokens': {'haiku': {'input': 1, 'output': 2}}},
            'no prices for luna',
        ),
    ],
)
def test_a_command_mistake_is_refused_when_the_treatment_is_read(treatment, problem):
    from pydantic import ValidationError

    from nasma.agents.teams import Treatment

    with pytest.raises(ValidationError, match=problem.replace('{', r'\{').replace('(', r'\(')):
        Treatment.model_validate({'name': 'x', 'agent': 'external', 'command': CLAUDE, **treatment})


def test_a_literal_credential_in_a_treatment_env_is_run_but_not_recorded():
    from nasma.agents.teams import Treatment

    env = {
        'ANTHROPIC_AUTH_TOKEN': 'sk-1',
        'ANTHROPIC_API_KEY': '',
        'KEY_REF': 'env:K',
        'BASE_URL': 'https://x',
        'MAX_THINKING_TOKENS': '0',  # a setting, not a credential: TOKENS is not TOKEN
        'MONKEY': 'banana',
        'aws_secret_access_key': 'abc',
    }
    treatment = Treatment.model_validate({'name': 'x', 'agent': 'external', 'command': CLAUDE, 'env': env})
    assert treatment.env == treatment.model_dump()['env'] == env  # what runs, and what the episode id hashes
    recorded = json.loads(treatment.model_dump_json())['env']
    hidden = '(literal, not recorded)'
    assert recorded == {**env, 'ANTHROPIC_AUTH_TOKEN': hidden, 'aws_secret_access_key': hidden}


def test_experiment_json_leaves_out_a_literal_credential_as_plan_json_does(tmp_path):
    from nasma.runner.experiment import record

    from .test_episodes import experiment_for

    env = {'ANTHROPIC_API_KEY': 'sk-literal-secret', 'MAX_THINKING_TOKENS': '0'}
    treatment = {'name': 'x', 'agent': 'external', 'command': CLAUDE, 'env': env}
    exp = experiment_for(['client-prefix-acl'], ['native', treatment])
    record(tmp_path, exp, planned=[], fields={}, invocation={})
    stored = json.loads((tmp_path / 'experiment.json').read_text())['experiment']['treatments']
    assert stored == ['native', {**treatment, 'env': {**env, 'ANTHROPIC_API_KEY': '(literal, not recorded)'}}]
    assert exp.treatments[1]['env'] == env  # the experiment itself keeps the value it runs with


def test_commands_for_an_organization_the_topology_lacks_are_refused_when_planned():
    from nasma.runner.config import Paths, plan

    from ..conftest import CONFIGS
    from .test_episodes import experiment_for

    def planned(**extra):
        treatment = {'name': 'mixed', 'agent': 'external', **extra}
        return plan(experiment_for(['client-prefix-acl'], [treatment]), Paths(CONFIGS))

    with pytest.raises(ValueError, match=r'commands for transport, not an organization with an agent in small-tree'):
        planned(command=CLAUDE, commands={'transport': CODEX})
    with pytest.raises(ValueError, match='no command for access, fabric, hosting_b'):
        planned(commands={'hosting': CODEX})
    (alone,) = planned(command=CLAUDE)
    prices = {'haiku': {'input': 1, 'output': 5}}
    (priced,) = planned(command=CLAUDE, env={}, commands={}, price_usd_per_million_tokens=prices)
    assert priced.id == alone.id  # empty fields and prices rename no episode
    (mixed,) = planned(command=CLAUDE, commands={'hosting': CODEX})
    assert mixed.id != alone.id


async def test_each_organization_runs_its_own_command_with_its_env_and_prices(tmp_path, monkeypatch):
    from nasma.agents.teams import Treatment
    from nasma.runner import roster
    from nasma.runner.episode import Episode

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    (tmp_path / '.env').write_text('OPENAI_API_KEY=sk-from-dotenv\n')
    claude = tmp_path / 'claude'  # stands for Claude Code: says what it was given
    claude.write_text(
        f'#!{sys.executable}\nimport json, os, sys\n'
        'print(json.dumps([sys.argv[1:], os.environ.get("ANTHROPIC_AUTH_TOKEN")]))\n'
    )
    claude.chmod(0o755)
    treatment = Treatment(
        name='mixed',
        agent='external',
        command=[str(claude), 'default', '{org}', '--model', 'haiku'],
        commands={'hosting': [str(claude), 'own', '{org}']},
        env={'ANTHROPIC_AUTH_TOKEN': 'env:OPENAI_API_KEY', 'ANTHROPIC_BASE_URL': 'https://example.test'},
        price_usd_per_million_tokens={'haiku': {'input': 1, 'output': 5}},
    )
    members = [roster.Member('access', 'access', nodes=()), roster.Member('hosting', 'hosting', nodes=())]
    holder = type('Held', (), {'plan': type('Plan', (), {'treatment': treatment, 'model': None})()})()
    seen, prices = {}, {}
    for member in members:
        agent = Episode._agent(holder, member.id, members, [], 'none')  # type: ignore[arg-type]
        seen[member.org] = json.loads((await agent.run(context(org=member.org)))[-1]['output'])
        prices[member.org] = agent.prices and agent.prices.input  # type: ignore[attr-defined]
    assert prices == {'access': 1, 'hosting': None}  # priced by the model its command names
    assert seen == {
        'access': [['default', 'access', '--model', 'haiku'], 'sk-from-dotenv'],
        'hosting': [['own', 'hosting'], 'sk-from-dotenv'],
    }


async def test_the_process_reads_no_input():
    # Codex reads stdin to the end before it starts when stdin is not a terminal: it must not wait for ours
    log = await ExternalAgent([sys.executable, '-c', 'import sys; print(repr(sys.stdin.read()))']).run(context(10))
    assert log[-1]['output'].strip() == "''"
