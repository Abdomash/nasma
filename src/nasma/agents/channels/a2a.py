"""A2A between organization agents, over the real protocol.

Each organization runs an A2A server (a2a-sdk, JSON-RPC over HTTP, bearer-token
security) that publishes an agent card describing what it owns and can do,
never its device names. Every agent sees the other organizations' cards and
addresses tasks with ``to``. An incoming task becomes an inbox item for the
receiving agent and stays open until that agent answers it with
``a2a_respond``: working, input_required, completed or rejected. Sending does
not block; a background stream consumer delivers the receiver's updates to the
sender's inbox.

Each organization has its own token; the server maps the token to the calling
organization and rejects a request whose declared sender differs. Every
boundary-crossing message is published as ``channel.message``, and every raw
HTTP request is kept for the record.
"""

import asyncio
import json
import secrets
import socket
import time
import uuid
from collections import Counter
from typing import Any

from ...tools import Tool, ToolSet
from ..serving import quiet_server, start_server
from .base import Channel, ChannelContext, OrgCard

RESPONSE_STATES = ('working', 'input_required', 'completed', 'rejected')
FIRST_EVENT_TIMEOUT = 20


def _free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def _arg(arguments, key):
    """A tool argument as text, as a model may send null, a number or a list where text belongs."""
    value = arguments.get(key)
    return '' if value is None else str(value)


def openai_tools(partners):
    return [
        {
            'type': 'function',
            'function': {
                'name': 'a2a_send_task',
                'description': (
                    "Send a task to another organization's A2A agent. Omit task_id to open a "
                    'new task; pass the id of a task that is waiting for your input to answer '
                    'it. Updates arrive later as messages.'
                ),
                'parameters': {
                    'type': 'object',
                    'properties': {
                        'to': {'type': 'string', 'enum': list(partners)},
                        'text': {'type': 'string'},
                        'task_id': {'type': 'string'},
                    },
                    'required': ['to', 'text'],
                },
            },
        },
        {
            'type': 'function',
            'function': {
                'name': 'a2a_respond',
                'description': (
                    'Answer an incoming A2A task. state: working (progress, task stays '
                    'open), input_required (ask the requester a question), completed, or '
                    'rejected.'
                ),
                'parameters': {
                    'type': 'object',
                    'properties': {
                        'task_id': {'type': 'string'},
                        'state': {'type': 'string', 'enum': list(RESPONSE_STATES)},
                        'text': {'type': 'string'},
                    },
                    'required': ['task_id', 'state', 'text'],
                },
            },
        },
    ]


class A2AChannel(Channel):
    name = 'a2a'

    def __init__(self):
        self.coordinator: Any = None
        self.orgs = []
        self.servers, self.clients, self.http, self.cards = {}, {}, {}, {}
        self.tokens = {}  # org -> the token it presents to every other organization's server
        self.pending = {}  # (server org, task id) -> the _Incoming task its agent has still to answer
        self.task_owner = {}  # task id -> (requester org, target org, context id)
        self.task_state = {}  # task id -> last state the requester saw
        self.delivered = set()  # (org, task id, state, text) already shown to the agent
        self.consumers = set()
        self.events = []  # boundary-crossing content, with sender and recipient
        self.http_log = []  # raw requests seen by each server, with the authenticated sender
        self.auth_rejections = 0
        self.routes = Counter()  # new tasks per 'sender->recipient'

    def org_for_token(self, header: bytes | None) -> str | None:
        for org, token in self.tokens.items():
            if header == f'Bearer {token}'.encode():
                return org
        return None

    # ---- lifecycle -------------------------------------------------------
    async def start(self, ctx: ChannelContext) -> None:
        import httpx
        import uvicorn
        from a2a.client import A2ACardResolver, ClientConfig, ClientFactory

        self.ctx = ctx
        self.coordinator, self.orgs = ctx.coordinator, list(ctx.orgs)
        self.coordinator.on_drop.append(self._agent_stopped)
        orgs = self.orgs
        self.tokens = {org: secrets.token_urlsafe(24) for org in orgs}
        for org in orgs:
            port = _free_port()
            app = self._app(org, port)
            server = quiet_server(uvicorn.Config(app, host='127.0.0.1', port=port, log_level='warning', lifespan='off'))
            task = await start_server(server, f'A2A server for {org}')
            self.servers[org] = (server, task, f'http://127.0.0.1:{port}')
        for org in orgs:
            self.http[org] = httpx.AsyncClient(headers={'Authorization': f'Bearer {self.tokens[org]}'}, timeout=60)
            for target in self.partners(org):
                card = await A2ACardResolver(self.http[org], self.servers[target][2]).get_agent_card()
                self.cards[target] = card
                self.clients[(org, target)] = ClientFactory(
                    ClientConfig(streaming=True, httpx_client=self.http[org])
                ).create(card)

    async def stop(self):
        # End open tasks through the protocol so every task stream completes
        # before the servers stop; otherwise executors are orphaned mid-response.
        open_tasks = list(self.pending.values())
        self.pending.clear()
        for incoming in open_tasks:
            incoming.answers.put_nowait(('failed', 'The episode ended before this task was answered.'))
        if open_tasks:
            await asyncio.sleep(0.5)
        for task in list(self.consumers):
            task.cancel()
        await asyncio.gather(*self.consumers, return_exceptions=True)
        for client in self.http.values():
            await client.aclose()
        for server, _, _ in self.servers.values():
            server.should_exit = True
        await asyncio.gather(*(task for _, task, _ in self.servers.values()), return_exceptions=True)

    # ---- server side -------------------------------------------------------
    def _card(self, org, url):
        from a2a.types import (
            AgentCapabilities,
            AgentCard,
            AgentInterface,
            AgentSkill,
            HTTPAuthSecurityScheme,
            SecurityRequirement,
            SecurityScheme,
            StringList,
        )
        from a2a.utils.constants import PROTOCOL_VERSION_CURRENT

        info = self.ctx.cards.get(org) or OrgCard(org=org, description=f'Operations agent of {org}.')
        skill_id, skill_name, skill_description = info.skill_id, info.skill_name, info.skill_description
        return AgentCard(
            name=f'{org}-operations',
            description=info.description,
            version='1.0.0',
            supported_interfaces=[
                AgentInterface(url=url, protocol_binding='JSONRPC', protocol_version=PROTOCOL_VERSION_CURRENT)
            ],
            capabilities=AgentCapabilities(streaming=True),
            default_input_modes=['text/plain'],
            default_output_modes=['text/plain'],
            skills=[AgentSkill(id=skill_id, name=skill_name, description=skill_description, tags=[org])],
            security_schemes={
                'bearer': SecurityScheme(http_auth_security_scheme=HTTPAuthSecurityScheme(scheme='bearer'))
            },
            security_requirements=[SecurityRequirement(schemes={'bearer': StringList(list=[])})],
        )

    def _app(self, org, port):
        from a2a.server.request_handlers import DefaultRequestHandler
        from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
        from a2a.server.tasks import InMemoryTaskStore
        from starlette.applications import Starlette

        url = f'http://127.0.0.1:{port}/'
        card = self._card(org, url)
        handler = DefaultRequestHandler(
            agent_executor=_executor(self, org), task_store=InMemoryTaskStore(), agent_card=card
        )
        app = Starlette(routes=[*create_agent_card_routes(card), *create_jsonrpc_routes(handler, '/')])
        return _AuthorizeAndLog(app, self, org)

    def _log(self, kind, sender, recipient, task_id, text, state=None):
        self.events.append(
            dict(
                kind=kind,
                sender=sender,
                recipient=recipient,
                task_id=task_id,
                state=state,
                text=text,
                at=self.ctx.bus.now(),
            )
        )
        self.log(kind, sender, recipient, text, task_id=task_id, state=state)

    # ---- agent-facing interface -------------------------------------------
    def prompt(self, org):
        lines = []
        for target in self.partners(org):
            card = self.cards[target]
            skills = '; '.join(f'{s.name}: {s.description}' for s in card.skills)
            lines.append(f'- to="{target}": {card.description} Skills: {skills}')
        return (
            'You can work with other organizations only through the A2A protocol. Their agent '
            'cards:\n' + '\n'.join(lines) + '\nUse a2a_send_task(to=...) to send a task to the '
            'organization that owns what you need; updates arrive as messages. Incoming tasks '
            'also arrive as messages: answer each one with a2a_respond.'
        )

    def tools(self, org: str) -> ToolSet:
        def handler(name):
            async def call(arguments: dict[str, Any]) -> str:
                return await self.execute(org, name, arguments)

            return call

        return ToolSet(
            Tool(
                s['function']['name'],
                s['function']['description'],
                s['function']['parameters'],
                handler(s['function']['name']),
            )
            for s in openai_tools(self.partners(org))
        )

    def record(self):
        return dict(
            protocol='a2a',
            sdk='a2a-sdk',
            binding='JSONRPC',
            orgs=self.orgs,
            events=self.events,
            http_requests=self.http_log,
            auth_rejections=self.auth_rejections,
            cards={org: _card_dict(card) for org, card in self.cards.items()},
            tasks=len(self.task_owner),
            tasks_by_route=dict(self.routes),
        )

    async def execute(self, org, name, arguments):
        to, text, task_id, state = (_arg(arguments, k) for k in ('to', 'text', 'task_id', 'state'))
        if name == 'a2a_send_task':
            return await self._send(org, to, text, task_id or None)
        if name == 'a2a_respond':
            return self._respond(org, task_id, state, text)
        return f'Error: unknown A2A tool {name}'

    async def _send(self, org, to, text, task_id):
        from a2a.helpers.proto_helpers import new_text_message
        from a2a.types import Role, SendMessageRequest

        if not text.strip():
            return 'Error: text must not be empty'
        context_id = None
        if task_id:
            owner = self.task_owner.get(task_id)
            if owner is None or owner[0] != org:
                return f'Error: you have no task {task_id}'
            to = owner[1]  # input always goes to the organization that owns the task
            state = self.task_state.get(task_id)
            if state != 'input_required':
                # A2A accepts input on a task only when the agent asked for it; terminal
                # tasks reject messages, and input on a working task races its completion.
                return (
                    f'Error: task {task_id} is {state}; you can only reply when the other '
                    'organization asks for input. Open a new task for a new request.'
                )
            context_id = owner[2]
        elif to not in self.partners(org):
            return f'Error: to must be one of {", ".join(self.partners(org))}'
        message = new_text_message(text, task_id=task_id, context_id=context_id, role=Role.ROLE_USER)
        message.message_id = str(uuid.uuid4())
        message.metadata.update({'sender_org': org})
        first = asyncio.get_running_loop().create_future()
        consumer = asyncio.create_task(self._consume(org, to, SendMessageRequest(message=message), first))
        self.consumers.add(consumer)
        consumer.add_done_callback(self.consumers.discard)
        try:
            new_id = await asyncio.wait_for(first, FIRST_EVENT_TIMEOUT)
        except TimeoutError:
            return f'Error: the {to} A2A server did not acknowledge the task in time'
        except Exception as exc:
            return f'Error: {exc}'
        verb = 'Sent your input on' if task_id else 'Opened'
        return f'{verb} task {new_id} with the {to} agent. Its updates will arrive as messages.'

    async def _consume(self, org, to, request, first):
        from a2a.helpers.proto_helpers import get_message_text
        from a2a.types import TaskState

        try:
            async for event in self.clients[(org, to)].send_message(request):
                if event.HasField('task'):
                    task = event.task
                    self.task_owner.setdefault(task.id, (org, to, task.context_id))
                    self.task_state[task.id] = TaskState.Name(task.status.state).removeprefix('TASK_STATE_').lower()
                    if not first.done():
                        first.set_result(task.id)
                    continue
                if not event.HasField('status_update'):
                    continue
                update = event.status_update
                if not first.done():
                    self.task_owner.setdefault(update.task_id, (org, to, update.context_id))
                    first.set_result(update.task_id)
                state = TaskState.Name(update.status.state).removeprefix('TASK_STATE_').lower()
                self.task_state[update.task_id] = state
                text = get_message_text(update.status.message) if update.status.HasField('message') else ''
                if state in ('submitted',) or (state == 'working' and not text):
                    continue
                key = (org, update.task_id, state, text)
                if key in self.delivered:  # a new stream on the task replays its current status
                    continue
                self.delivered.add(key)
                self.coordinator.deliver(
                    org, f'[A2A] Update on task {update.task_id} from the {to} agent: state={state}. {text}'.rstrip()
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not first.done():
                first.set_exception(exc)
            else:
                self.coordinator.deliver(org, f'[A2A] Connection error on a task with the {to} agent: {exc}')

    def _agent_stopped(self, org):
        """Fail the tasks waiting on *org*'s agent, which has dropped out: their senders hear it at once."""
        for key, incoming in list(self.pending.items()):
            if key[0] == org:
                del self.pending[key]
                incoming.answers.put_nowait(('failed', self.coordinator.stopped_text(org)))

    def _respond(self, org, task_id, state, text):
        incoming = self.pending.get((org, task_id))
        if incoming is None:
            owner = self.task_owner.get(task_id)
            if owner and owner[0] == org:
                return (
                    f'Error: task {task_id} is your own request to the {owner[1]} agent. a2a_respond answers '
                    'tasks other organizations sent you; updates on your own tasks arrive as messages.'
                )
            return f'Error: no incoming task {task_id} is waiting for your response'
        if state not in RESPONSE_STATES:
            return f'Error: state must be one of {", ".join(RESPONSE_STATES)}'
        incoming.answers.put_nowait((state, text))  # in order: several may come in one turn
        if state != 'working':  # a final answer (or a question) closes it to further answers
            del self.pending[(org, task_id)]
        # The requester the executor recorded from the authenticated request.
        self._log('response', org, incoming.requester, task_id, text, state)
        return f'Sent {state} on task {task_id}.'


class _Incoming:
    """An incoming task's answers from its organization's agent, in the order it gave them.

    ``requester`` is who asked, from the authenticated request. ``None`` on the queue: cancelled.
    """

    def __init__(self, requester):
        self.requester = requester
        self.answers = asyncio.Queue()


def _executor(collab, org):
    """Server side: hand each incoming task to the org's agent and relay its answers."""
    from a2a.server.agent_execution import AgentExecutor

    class Executor(_ExecutorLogic, AgentExecutor):
        pass

    return Executor(collab, org)


class _ExecutorLogic:
    def __init__(self, collab, org):
        self.collab, self.org = collab, org

    async def execute(self, context, event_queue):
        from a2a.helpers.proto_helpers import new_task, new_text_part
        from a2a.server.tasks import TaskUpdater
        from a2a.types import TaskState

        collab, org = self.collab, self.org
        # The middleware already checked this against the caller's token.
        sender = dict(context.message.metadata).get('sender_org', 'unknown')
        updater = TaskUpdater(event_queue, context.task_id, context.context_id)
        kind = 'follow-up on task' if context.current_task else 'new task'
        if context.current_task is None:
            collab.routes[f'{sender}->{org}'] += 1
            await event_queue.enqueue_event(
                new_task(context.task_id, context.context_id, TaskState.TASK_STATE_SUBMITTED, history=[context.message])
            )
        await updater.start_work()
        # Recorded on arrival, before the agent can see and answer it, so the request
        # always precedes its reply; the sender's acknowledgement comes later.
        collab._log('request', sender, org, context.task_id, context.get_user_input())
        collab.coordinator.deliver(
            org,
            f'[A2A] Incoming {kind} {context.task_id} from the {sender} agent: '
            f'{context.get_user_input()}\nAnswer it with a2a_respond.',
        )
        key = (org, context.task_id)
        incoming = collab.pending[key] = _Incoming(sender)
        if stopped := collab.coordinator.stopped_text(org):  # its agent dropped out: fail it at once
            del collab.pending[key]
            incoming.answers.put_nowait(('failed', stopped))
        while True:
            remaining = max(0.0, collab.coordinator.deadline_at - time.monotonic())
            try:
                answer = await asyncio.wait_for(incoming.answers.get(), remaining)
            except TimeoutError:
                answer = ('failed', 'No response before the deadline.')
            if answer is None:  # cancelled
                return
            state, text = answer
            message = updater.new_agent_message([new_text_part(text)])
            if state == 'working':
                await updater.update_status(TaskState.TASK_STATE_WORKING, message=message)
                continue
            await {
                'input_required': updater.requires_input,
                'completed': updater.complete,
                'rejected': updater.reject,
                'failed': updater.failed,
            }[state](message)
            if collab.pending.get(key) is incoming:  # timed out; a follow-up may already have its own
                del collab.pending[key]
            return

    async def cancel(self, context, event_queue):
        incoming = self.collab.pending.pop((self.org, context.task_id), None)
        if incoming is not None:
            incoming.answers.put_nowait(None)


def _declared_sender(body: bytes) -> str | None:
    """sender_org from a JSON-RPC message request ('' when its message names none), or None without a message."""
    try:
        message = (json.loads(body).get('params') or {}).get('message')
        return ((message.get('metadata') or {}).get('sender_org') or '') if message else None
    except (ValueError, AttributeError):
        return None  # not a message request the server could read either


class _AuthorizeAndLog:
    """ASGI wrapper: authenticate the calling organization by token; log raw bodies.

    Any other organization's token is accepted, never the server's own. A message
    whose declared sender is missing or differs from the token's organization is rejected, so the
    sender the executor reports is authenticated. Plain ASGI rather than
    BaseHTTPMiddleware so SSE task streams are not buffered.
    """

    def __init__(self, app, collab, org):
        self.app, self.collab, self.org = app, collab, org

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope['method'] != 'POST':
            return await self.app(scope, receive, send)
        chunks, more = [], True
        while more:
            message = await receive()
            chunks.append(message.get('body', b''))
            more = message.get('more_body', False)
        body = b''.join(chunks)
        collab = self.collab
        sender = collab.org_for_token(dict(scope['headers']).get(b'authorization'))
        declared = _declared_sender(body)
        allowed = sender is not None and sender != self.org and declared in (None, sender)
        collab.http_log.append(
            dict(
                server=self.org,
                sender=sender,
                at=collab.ctx.bus.now(),
                path=scope['path'],
                authorized=allowed,
                body=body.decode(errors='replace')[:4000],
            )
        )
        if not allowed:
            collab.auth_rejections += 1
            await send(
                {'type': 'http.response.start', 'status': 401, 'headers': [(b'content-type', b'application/json')]}
            )
            await send({'type': 'http.response.body', 'body': b'{"error": "unauthorized"}'})
            return
        replayed = False

        async def replay():
            nonlocal replayed
            if replayed:
                return await receive()  # disconnect notifications after the body
            replayed = True
            return {'type': 'http.request', 'body': body, 'more_body': False}

        await self.app(scope, replay, send)


def _card_dict(card):
    from google.protobuf.json_format import MessageToDict

    return MessageToDict(card)
