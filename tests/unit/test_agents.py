"""The shared budget, the agent loop, and the channels."""

import asyncio
import json

import pytest

from nasma.agents.channels import ChannelContext, OrgCard, create
from nasma.agents.coordinator import Coordinator
from nasma.agents.harness import AgentContext, HarnessAgent
from nasma.agents.models.base import Model, ToolCall, Turn, Usage
from nasma.telemetry import EventBus
from nasma.tools import Tool, ToolSet, object_schema


class Scripted(Model):
    """Each turn is a list of (tool name, arguments)."""

    def __init__(self, *turns):
        self.queue = list(turns)

    async def complete(self, messages, tools):
        await asyncio.sleep(0)
        calls = [ToolCall(id=f'c{i}', name=n, arguments=a) for i, (n, a) in enumerate(self.queue.pop(0))]
        return Turn(message={'role': 'assistant', 'content': ''}, tool_calls=calls, usage=Usage(prompt_tokens=1))


async def test_budgets_and_deadline_are_shared_by_all_agents():
    c = Coordinator(['access', 'hosting'], max_calls=3, deadline_at=1e12)
    assert [c.reserve_call() for _ in range(4)] == [True, True, True, False]
    assert c.stop_reason == 'call_budget_exhausted'
    c = Coordinator(['access'], max_calls=10, max_tokens=1000, deadline_at=1e12)
    c.reserve_call()
    c.add_tokens(1100)
    assert (c.reserve_call(), c.stop_reason) == (False, 'token_budget_exhausted')
    c = Coordinator(['access'], max_calls=10, deadline_at=0, clock=lambda: 1)
    assert (c.reserve_call(), c.stop_reason) == (False, 'deadline')


async def test_idle_agent_is_released_at_the_deadline_when_its_peer_stalls():
    loop = asyncio.get_running_loop()
    c = Coordinator(['access', 'hosting'], max_calls=10, deadline_at=loop.time() + 0.05, clock=loop.time)
    c.mark_idle('access')
    assert not await asyncio.wait_for(c.wait_for_work('access'), 2)
    assert c.stop_reason == 'deadline'


async def test_on_call_agents_spend_nothing_until_tasked():
    c = Coordinator(['access', 'fabric', 'hosting'], max_calls=10, deadline_at=1e12)
    bus = EventBus('t')

    async def send(arguments):
        c.deliver(arguments['to'], 'task from access')
        return 'sent'

    tools = ToolSet([Tool('send', 'send', object_schema({'to': {'type': 'string'}}), send)])

    def ctx(org, brief, idle=False):
        return AgentContext(org=org, system='s', brief=brief, tools=tools, coordinator=c, bus=bus, start_idle=idle)

    runs = [
        HarnessAgent(Scripted([('send', {'to': 'hosting'})], [('finish', {})])).run(ctx('access', 'ticket')),
        HarnessAgent(Scripted([('finish', {})])).run(ctx('hosting', 'on call', True)),
        HarnessAgent(Scripted()).run(ctx('fabric', 'on call', True)),
    ]
    transcripts = await asyncio.wait_for(asyncio.gather(*runs), 2)
    assert (c.stop_reason, c.calls) == ('all_agents_finished', 3)
    assert len(transcripts[2]) == 2  # fabric: system prompt and brief, no model call
    assert sorted(e.source for e in bus.of('agent.turn')) == ['access', 'access', 'hosting']
    assert all(e.visibility == f'org:{e.source}' for e in bus.of('agent.tool'))


class Slow(Model):
    """Answers after *delay* seconds with one write call per turn, or with whatever *turns* say."""

    def __init__(self, delay, *turns):
        self.delay, self.turns = delay, list(turns)

    async def complete(self, messages, tools):
        await asyncio.sleep(self.delay)
        if self.turns:
            return self.turns.pop(0)
        return Turn(message={'role': 'assistant', 'content': ''}, tool_calls=[ToolCall(id='c', name='write')])


def writes_tool(log):
    async def write(arguments):
        log.append(arguments)
        return 'written'

    return ToolSet([Tool('write', 'write', object_schema({}), write)])


async def test_the_deadline_cuts_off_a_model_call_and_no_tool_runs_after_it():
    loop = asyncio.get_running_loop()
    c = Coordinator(['access'], max_calls=10, deadline_at=loop.time() + 0.2, clock=loop.time)
    bus, writes = EventBus('t'), []
    ctx = AgentContext(org='access', system='s', brief='b', tools=writes_tool(writes), coordinator=c, bus=bus)
    started = loop.time()
    await HarnessAgent(Slow(5)).run(ctx)
    assert loop.time() - started < 2 and c.stop_reason == 'deadline' and writes == []
    assert bus.of('agent.turn')[-1].data['stop_reason'] == 'deadline'

    c = Coordinator(['access'], max_calls=10, deadline_at=loop.time() + 30, clock=loop.time)
    model = Slow(0)
    model.complete = _halting(model.complete, c)  # the episode stops while the turn is in flight
    ctx = AgentContext(org='access', system='s', brief='b', tools=writes_tool(writes), coordinator=c, bus=bus)
    transcript = await HarnessAgent(model).run(ctx)
    assert writes == [] and transcript[-1]['content'] == 'not run: the episode stopped (budget)'


def _halting(complete, coordinator):
    async def wrapped(messages, tools):
        turn = await complete(messages, tools)
        coordinator.halt('budget')
        return turn

    return wrapped


async def test_a_turn_cut_off_at_the_output_limit_continues_instead_of_finishing():
    c = Coordinator(['access'], max_calls=10, deadline_at=1e12)
    bus = EventBus('t')
    cut = Turn(message={'role': 'assistant', 'content': None}, stop_reason='max_tokens')
    done = Turn(message={'role': 'assistant', 'content': 'done'}, stop_reason='end_turn')
    ctx = AgentContext(org='access', system='s', brief='b', tools=ToolSet([]), coordinator=c, bus=bus)
    await HarnessAgent(Slow(0, cut, done)).run(ctx)
    assert [e.data['stop_reason'] for e in bus.of('agent.turn')] == ['max_tokens', 'end_turn']
    assert c.stop_reason == 'all_agents_finished'


async def test_an_agent_cut_off_every_turn_goes_idle_instead_of_spending_the_shared_budget():
    c = Coordinator(['access'], max_calls=10, deadline_at=1e12)
    cut = Turn(message={'role': 'assistant', 'content': None}, stop_reason='length')
    ctx = AgentContext(org='access', system='s', brief='b', tools=ToolSet([]), coordinator=c, bus=EventBus('t'))
    await HarnessAgent(Slow(0, *[cut] * 10)).run(ctx)
    assert (c.calls, c.stop_reason) == (3, 'all_agents_finished')  # the turn and two continues


async def test_direct_messages_reach_the_inbox_and_are_logged():
    c = Coordinator(['access', 'hosting'], max_calls=10, deadline_at=1e12)
    bus = EventBus('t')
    channel = create('direct')
    await channel.start(
        ChannelContext(
            orgs=['access', 'hosting'],
            coordinator=c,
            bus=bus,
            cards={o: OrgCard(org=o, description=o) for o in ('access', 'hosting')},
        )
    )
    assert 'send_message' in channel.tools('access')
    out = await channel.tools('access').call('send_message', {'to': 'hosting', 'text': 'please look'})
    assert out.startswith('Sent')
    assert c.inbox['hosting'] == ['[message from access] please look']
    assert (await channel.tools('access').call('send_message', {'to': 'access', 'text': 'x'})).startswith('Error')
    assert bus.of('channel.message')[0].data['recipient'] == 'hosting'


async def test_a2a_tasks_flow_both_ways_with_authenticated_senders():
    loop = asyncio.get_running_loop()
    orgs = ['access', 'hosting']
    c = Coordinator(orgs, max_calls=10, deadline_at=loop.time() + 30, clock=loop.time)
    bus = EventBus('t')
    channel = create('a2a')
    await channel.start(
        ChannelContext(
            orgs=orgs, coordinator=c, bus=bus, cards={o: OrgCard(org=o, description=f'{o} ops') for o in orgs}
        )
    )
    try:
        sent = await channel.tools('access').call('a2a_send_task', {'to': 'hosting', 'text': 'check web'})
        assert sent.startswith('Opened task')
        for _ in range(100):
            if c.inbox['hosting']:
                break
            await asyncio.sleep(0.05)
        incoming = c.drain('hosting')[0]
        task_id = incoming.split('Incoming new task ')[1].split(' ')[0]
        answer = await channel.tools('hosting').call(
            'a2a_respond', {'task_id': task_id, 'state': 'completed', 'text': 'fixed'}
        )
        assert answer.startswith('Sent completed')
        for _ in range(100):
            if c.inbox['access']:
                break
            await asyncio.sleep(0.05)
        assert 'state=completed. fixed' in c.inbox['access'][0]
        record = channel.record()
        assert record['tasks_by_route'] == {'access->hosting': 1} and record['auth_rejections'] == 0
        assert [e.data['kind'] for e in bus.of('channel.message')] == ['request', 'response']
    finally:
        await channel.stop()


async def test_a_budget_per_agent_stops_only_the_agent_that_spent_it():
    shared = Coordinator(['a', 'b', 'c'], max_calls=4, deadline_at=1e12)
    assert [shared.reserve_call('a') for _ in range(5)] == [True] * 4 + [False]  # one agent can take all of it
    assert shared.stop_reason == 'call_budget_exhausted' and not shared.reserve_call('b')

    each = Coordinator(['a', 'b', 'c'], max_calls=4, max_tokens=100, deadline_at=1e12, per_agent=True)
    assert [each.reserve_call('a') for _ in range(5)] == [True] * 4 + [False]
    assert not each.stopped and each.dropped == {'a': 'call_budget_exhausted'}
    each.deliver('a', 'a task')  # it can read nothing more: it stays out, and holds nobody up
    assert each.reserve_call('b')
    each.add_tokens(150, 'b')  # the call in flight takes it past the cap; the next one does not start
    assert not each.reserve_call('b') and each.tokens_by['b'] == 150 and not each.stopped
    each.mark_idle('c')
    assert each.stop_reason == 'all_agents_finished' and each.calls == 5
    each = Coordinator(['a', 'b'], max_calls=1, deadline_at=1e12, per_agent=True)
    assert each.reserve_call('a') and each.reserve_call('b')
    assert not each.reserve_call('a') and not each.reserve_call('b')
    assert each.stop_reason == 'call_budget_exhausted'  # every agent spent its own


class Refusing(Model):
    """Answers *answered* turns with an unknown tool, then refuses every request as a provider would (a 400)."""

    def __init__(self, answered):
        self.answered = answered

    async def complete(self, messages, tools):
        from nasma.agents.models import ModelRequestError

        if self.answered:
            self.answered -= 1
            return Turn(message={'role': 'assistant', 'content': ''}, tool_calls=[ToolCall(id='c', name='look')])
        raise ModelRequestError('g: context length exceeded')


async def test_a_request_too_long_drops_the_agent_and_the_others_go_on():
    c = Coordinator(['access', 'hosting'], max_calls=10, deadline_at=1e12)
    bus = EventBus('t')
    ctx = AgentContext(org='access', system='s', brief='b', tools=ToolSet(), coordinator=c, bus=bus)
    await HarnessAgent(Refusing(1)).run(ctx)
    assert c.dropped == {'access': 'model_request_rejected'} and not c.stopped  # hosting is still working
    assert bus.of('agent.turn')[-1].data['rejected'] is True
    c = Coordinator(['access'], max_calls=10, deadline_at=1e12)
    ctx = AgentContext(org='access', system='s', brief='b', tools=ToolSet(), coordinator=c, bus=bus)
    await HarnessAgent(Refusing(0)).run(ctx)
    assert c.stop_reason == 'model_request_rejected'  # the drop left the episode quiet


async def test_a_turn_cut_off_by_a_full_context_window_drops_the_agent():
    c = Coordinator(['access', 'hosting'], max_calls=10, deadline_at=1e12)
    bus = EventBus('t')
    full = Turn(message={'role': 'assistant', 'content': 'so'}, stop_reason='model_context_window_exceeded')
    ctx = AgentContext(org='access', system='s', brief='b', tools=ToolSet(), coordinator=c, bus=bus)
    await HarnessAgent(Slow(0, full)).run(ctx)  # without the drop it would go on calling
    assert c.dropped == {'access': 'model_request_rejected'} and not c.stopped
    assert bus.of('agent.turn')[-1].data['rejected'] is True  # the replay says why the agent left


async def test_an_a2a_message_without_a_declared_sender_is_refused():
    from types import SimpleNamespace

    from nasma.agents.channels.a2a import _AuthorizeAndLog

    collab = SimpleNamespace(
        org_for_token=lambda token: 'access', http_log=[], auth_rejections=0, ctx=SimpleNamespace(bus=EventBus('t'))
    )
    passed, sent = [], []

    async def app(scope, receive, send):
        passed.append(await receive())

    async def send(message):
        sent.append(message)

    def post(message):
        body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'SendMessage', 'params': message}).encode()

        async def receive():
            return {'type': 'http.request', 'body': body, 'more_body': False}

        scope = {'type': 'http', 'method': 'POST', 'path': '/', 'headers': [(b'authorization', b'Bearer t')]}
        return _AuthorizeAndLog(app, collab, 'hosting')(scope, receive, send)

    await post({'message': {'metadata': {'sender_org': 'access'}}})
    await post({'id': 'task-1'})  # no message (a task lookup): nothing to declare
    assert len(passed) == 2 and collab.auth_rejections == 0
    await post({'message': {'parts': []}})
    assert len(passed) == 2 and collab.auth_rejections == 1 and sent[0]['status'] == 401


def test_a_drop_that_leaves_the_episode_quiet_stops_it_for_that_reason():
    c = Coordinator(['ticket', 'other'], max_calls=1, deadline_at=1e12, per_agent=True)
    c.idle['other'] = True  # on call, never woken (independent): only the ticket agent works
    assert c.reserve_call('ticket') and not c.reserve_call('ticket')
    assert c.stop_reason == 'call_budget_exhausted'
    c = Coordinator(['ticket', 'other'], max_calls=1, deadline_at=1e12, per_agent=True)
    c.hold()  # a trigger may still hand work over: the episode goes on, and dropped records it
    assert c.reserve_call('ticket') and not c.reserve_call('ticket')
    assert not c.stopped and c.dropped == {'ticket': 'call_budget_exhausted'}


async def test_whoever_writes_to_a_dropped_agent_is_told_it_has_stopped():
    from nasma.agents.channels.team import Place, TeamMessages

    c = Coordinator(['access', 'hosting'], max_calls=1, deadline_at=1e12, per_agent=True)
    bus = EventBus('t')
    channel = create('direct')
    await channel.start(ChannelContext(orgs=['access', 'hosting'], coordinator=c, bus=bus, cards={}))
    assert c.reserve_call('hosting') and not c.reserve_call('hosting')  # hosting spent its budget
    sent = await channel.tools('access').call('send_message', {'to': 'hosting', 'text': 'please check'})
    assert sent == 'Not sent. The hosting agent has stopped and will not read this.' and not c.inbox['hosting']
    team = TeamMessages({'access': Place(org='access', manager=None, team={'a1': 'hosting'})})
    await team.start(ChannelContext(orgs=['access', 'hosting'], coordinator=c, bus=bus))
    sent = await team.tools('access').call('message_team', {'to': 'a1', 'text': 'please check'})
    assert sent.startswith('Not sent. The hosting agent has stopped')


async def test_cut_tool_output_says_how_much_is_missing():
    c = Coordinator(['access'], max_calls=10, deadline_at=1e12)
    bus = EventBus('t')

    async def flows(arguments):
        return 'x' * 50

    tools = ToolSet([Tool('flows', 'flows', object_schema({}), flows)])
    ctx = AgentContext(org='access', system='s', brief='b', tools=tools, coordinator=c, bus=bus, output_limit=20)
    transcript = await HarnessAgent(Scripted([('flows', {})], [('finish', {})])).run(ctx)
    marker = '\n[output cut: 30 of 50 characters not shown]'
    assert transcript[3]['content'] == 'x' * 20 + marker
    assert bus.of('agent.tool')[0].data['output'] == 'x' * 20 + marker


async def test_an_a2a_task_waiting_on_a_dropped_agent_fails_at_once():
    loop = asyncio.get_running_loop()
    orgs = ['access', 'hosting']
    c = Coordinator(orgs, max_calls=1, deadline_at=loop.time() + 30, clock=loop.time, per_agent=True)
    channel = create('a2a')
    cards = {o: OrgCard(org=o, description=f'{o} ops') for o in orgs}
    await channel.start(ChannelContext(orgs=orgs, coordinator=c, bus=EventBus('t'), cards=cards))

    async def update_for_access():
        for _ in range(100):
            if c.inbox['access']:
                return c.drain('access')[0]
            await asyncio.sleep(0.05)
        raise AssertionError('access heard nothing')

    try:
        assert (await channel.tools('access').call('a2a_send_task', {'to': 'hosting', 'text': 'check web'})).startswith(
            'Opened'
        )
        for _ in range(100):  # the task waits for hosting's answer
            if channel.pending:
                break
            await asyncio.sleep(0.05)
        assert c.reserve_call('hosting') and not c.reserve_call('hosting')  # hosting spends its budget
        assert 'state=failed. The hosting agent has stopped' in await update_for_access()
        await channel.tools('access').call('a2a_send_task', {'to': 'hosting', 'text': 'still there?'})
        assert 'state=failed. The hosting agent has stopped' in await update_for_access()  # a new one, too
    finally:
        await channel.stop()


async def _a2a():
    """An A2A channel between access and hosting, with its coordinator and bus."""
    loop = asyncio.get_running_loop()
    orgs = ['access', 'hosting']
    c = Coordinator(orgs, max_calls=10, deadline_at=loop.time() + 30, clock=loop.time)
    bus = EventBus('t')
    channel = create('a2a')
    cards = {o: OrgCard(org=o, description=f'{o} ops') for o in orgs}
    await channel.start(ChannelContext(orgs=orgs, coordinator=c, bus=bus, cards=cards))
    return channel, c


async def _arrived(c, org, count=1):
    """Wait until *org*'s inbox holds *count* items, then take them."""
    for _ in range(100):
        if len(c.inbox[org]) >= count:
            break
        await asyncio.sleep(0.05)
    return c.drain(org)


async def _open_task(channel, c, text='check web'):
    sent = await channel.tools('access').call('a2a_send_task', {'to': 'hosting', 'text': text})
    assert sent.startswith('Opened task')
    (incoming,) = await _arrived(c, 'hosting')
    return incoming.split('Incoming new task ')[1].split(' ')[0]


async def test_a2a_answers_given_back_to_back_reach_the_requester_in_order():
    channel, c = await _a2a()
    try:
        task_id = await _open_task(channel, c)
        respond = channel.tools('hosting').call
        # back to back, as the harness runs one turn's tool calls
        answers = [('working', 'step 1: looking at h1'), ('working', 'step 2: found the ACL'), ('completed', 'fixed')]
        for state, text in answers:
            sent = await respond('a2a_respond', {'task_id': task_id, 'state': state, 'text': text})
            assert sent.startswith(f'Sent {state}')
        updates = await _arrived(c, 'access', 3)
        assert [u.split('state=')[1] for u in updates] == [f'{state}. {text}' for state, text in answers]
        late = await respond('a2a_respond', {'task_id': task_id, 'state': 'completed', 'text': 'again'})
        assert late.startswith('Error: no incoming task')
    finally:
        await channel.stop()


async def test_a2a_input_required_lets_the_requester_answer_on_the_same_task():
    channel, c = await _a2a()
    try:
        task_id = await _open_task(channel, c)
        await channel.tools('hosting').call(
            'a2a_respond', {'task_id': task_id, 'state': 'input_required', 'text': 'which host?'}
        )
        (update,) = await _arrived(c, 'access')
        assert 'state=input_required. which host?' in update
        sent = await channel.tools('access').call('a2a_send_task', {'task_id': task_id, 'text': 'h1'})
        assert sent.startswith('Sent your input on task')
        (follow_up,) = await _arrived(c, 'hosting')
        assert f'Incoming follow-up on task {task_id}' in follow_up and 'h1' in follow_up
        await channel.tools('hosting').call('a2a_respond', {'task_id': task_id, 'state': 'completed', 'text': 'ok'})
        assert 'state=completed. ok' in (await _arrived(c, 'access'))[0]
    finally:
        await channel.stop()


async def test_a2a_rejected_ends_the_task_for_the_requester():
    channel, c = await _a2a()
    try:
        task_id = await _open_task(channel, c)
        await channel.tools('hosting').call(
            'a2a_respond', {'task_id': task_id, 'state': 'rejected', 'text': 'not our node'}
        )
        assert 'state=rejected. not our node' in (await _arrived(c, 'access'))[0]
        more = await channel.tools('access').call('a2a_send_task', {'task_id': task_id, 'text': 'please?'})
        assert more.startswith(f'Error: task {task_id} is rejected')
    finally:
        await channel.stop()


async def test_answering_ones_own_task_says_it_is_ones_own():
    channel, c = await _a2a()
    try:
        task_id = await _open_task(channel, c)
        out = await channel.tools('access').call('a2a_respond', {'task_id': task_id, 'state': 'completed', 'text': 'x'})
        assert out.startswith(f'Error: task {task_id} is your own request to the hosting agent')
    finally:
        await channel.stop()


async def test_a2a_arguments_of_the_wrong_type_get_an_error_the_model_can_read():
    channel, _ = await _a2a()
    try:
        call = channel.tools('access').call
        assert (await call('a2a_send_task', {'to': 'hosting', 'text': None})).startswith(
            'Error: text must not be empty'
        )
        assert (await call('a2a_send_task', {'task_id': ['x'], 'text': 'h1'})).startswith(
            "Error: you have no task ['x']"
        )
        assert (await call('a2a_respond', {'task_id': ['x'], 'state': 'completed'})).startswith('Error: no incoming')
        assert (await call('a2a_respond', {'task_id': None, 'state': None, 'text': None})).startswith('Error')
    finally:
        await channel.stop()


async def test_a_server_that_cannot_listen_raises_and_does_not_end_the_run():
    import socket

    import uvicorn

    from nasma.agents.serving import quiet_server, start_server

    with socket.socket() as taken:
        taken.bind(('127.0.0.1', 0))
        taken.listen()
        port = taken.getsockname()[1]
        config = uvicorn.Config(lambda *_: None, host='127.0.0.1', port=port, log_level='critical', lifespan='off')
        with pytest.raises(RuntimeError, match='test server did not start'):  # uvicorn itself calls sys.exit
            await start_server(quiet_server(config), 'test server')


async def test_the_oracle_answers_a_request_that_arrives_after_its_second_turn():
    from nasma.agents.models.oracle import Oracle, OracleScript

    names = ['probe_http', 'port_set', 'a2a_send_task', 'a2a_respond', 'send_message', 'finish']
    tools = [{'type': 'function', 'function': {'name': n}} for n in names]
    task = '123e4567-e89b-12d3-a456-426614174000'
    for channel, request, answer in [
        ('a2a', f'[A2A] Incoming new task {task} from the access agent: please check', 'a2a_respond'),
        ('direct', '[message from access] please check', 'send_message'),
    ]:
        script = OracleScript(
            org='fabric', probe=('probe_http', {'url': 'http://x'}), repairs=[('port_set', {})], channel=channel
        )
        oracle, messages, turns = Oracle(script), [{'role': 'user', 'content': 'brief'}], []
        for turn in range(1, 6):
            if turn == 3:
                messages.append({'role': 'user', 'content': request})
            turns.append([c.name for c in (await oracle.complete(messages, tools)).tool_calls])
        assert turns == [['probe_http'], ['port_set'], [answer], ['finish'], ['finish']], channel


async def test_the_oracle_repairs_only_once_its_probe_has_seen_the_service_fail():
    from nasma.agents.models.oracle import Oracle, OracleScript

    tools = [{'type': 'function', 'function': {'name': n}} for n in ['probe_http', 'port_set', 'finish']]
    script = OracleScript(
        org='fabric', probe=('probe_http', {'url': 'http://x'}), repairs=[('port_set', {})], confirm_s=60
    )
    oracle, messages, turns = Oracle(script), [{'role': 'user', 'content': 'brief'}], []
    results = [
        'GET http://x: HTTP 200 in 0.01 s',
        'GET http://x: timed out after 5 s',
        'GET http://x: timed out after 5 s',
    ]
    for result in [None, *results]:
        if result:
            messages.append({'role': 'tool', 'content': result})
        turns.append([c.name for c in (await oracle.complete(messages, tools)).tool_calls])
    # healthy once (probe again, after a short wait), then two failures, then the repair
    assert turns == [['probe_http'], ['probe_http'], ['probe_http'], ['port_set']]


async def test_the_oracle_repairs_anyway_once_it_has_watched_long_enough():
    from nasma.agents.models.oracle import Oracle, OracleScript

    tools = [{'type': 'function', 'function': {'name': n}} for n in ['probe_http', 'port_set', 'finish']]
    script = OracleScript(
        org='fabric', probe=('probe_http', {'url': 'http://x'}), repairs=[('port_set', {})], confirm_s=0.05
    )
    oracle, messages, turns = Oracle(script), [{'role': 'user', 'content': 'brief'}], []
    for _ in range(4):
        turns.append([c.name for c in (await oracle.complete(messages, tools)).tool_calls])
        messages.append({'role': 'tool', 'content': 'GET http://x: HTTP 200 in 0.01 s'})
        if 'port_set' in turns[-1]:
            break
    assert turns[0] == ['probe_http'] and turns[-1] == ['port_set'] and len(turns) <= 3
