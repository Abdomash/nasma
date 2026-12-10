"""Agents we did not write: any process that can use MCP tools (Claude Code, Codex, a local agent, ...).

An ``ExternalAgent`` works an organization's side of an episode like our harness
does, but the loop is someone else's:

1. it serves the organization's tools over MCP (streamable HTTP on localhost,
   behind a random path), plus ``read_inbox`` (messages that arrived while the
   process runs) and ``finish``; every call goes through the same tools, so the
   same gateway scopes and records it;
2. it launches the configured command, filling in ``{brief}``, ``{system}``,
   ``{system_file}``, ``{mcp_url}``, ``{mcp_config}`` (a JSON file in the common
   ``mcpServers`` format), ``{workdir}`` (the process's working directory),
   ``{org}`` (its organization) and ``{agent}`` (its agent's id);
3. it stops the process and everything it started at the deadline, when the
   budget is spent, or when the episode stops (and what it left running when it
   ends by itself), records what the process reported spending, keeps the tail
   of its output in the transcript, and removes its working directory.

The process gets a short list of environment variables (``PASS_ENV``, the
provider prefixes in ``PASS_PREFIXES``, and the ``env`` it is given), not all of
ours, and a home of its own inside its working directory: ``HOME``,
``CLAUDE_CONFIG_DIR``, ``CODEX_HOME`` and the XDG directories point there, so
the user's Claude Code and Codex settings, instructions, memory, plugins and MCP
servers never load. Their logins do not either: the process uses a credential
from the environment (an API key or token). On Linux the MCP server answers only
the process it launched, that process's descendants, and processes in another
pid namespace (a container, whose isolation is the container's job), so one
organization's process does not act through another's server by mistake. That
check is best effort: a process that hides itself from /proc gets through.
Nothing else is sandboxed: the process keeps its own built-in tools and can read
what our user can read (runs, configs, other workdirs). Isolation is only as
strong as the sandbox the command runs in.

An organization on call is launched only when work arrives, and again for work
that arrives after its process ended. A launch after the first gets a brief that
stands on its own: the original one, every message earlier launches saw (in
their brief or through read_inbox), the tool calls they made, and what arrived
since, so a CLI that starts a new session each time can carry on.

A launch takes one call from the shared budget. The process's own model calls
are counted from what it reports on its output (``external_usage``: Claude Code's
``stream-json``, Codex's ``--json``), as it runs, against the same call and token
budget; a launch that reports nothing is unmetered, and only the deadline and
the launch count bind it. Codex does not say how many model requests it made, so
a Codex launch is charged one call plus one for each tool call it makes through
NASMA, as it makes them (an upper bound when it asks for several tools at once).
Given prices, the launch's cost is its tokens at those prices, in place of what
the CLI estimated itself.
"""

import asyncio
import contextlib
import json
import logging
import os
import secrets
import shutil
import signal
import socket
import tempfile
from collections.abc import AsyncIterator, Iterable
from pathlib import Path
from typing import Any

from ..telemetry.metrics import cli_program
from ..tools import clip
from .coordinator import Coordinator
from .external_usage import Meter, rollout_total
from .harness import Agent, AgentContext
from .models.base import TOO_LONG, Prices
from .serving import quiet_server, start_server

PASS_ENV = [
    'PATH',
    'HOME',
    'USER',
    'LOGNAME',
    'SHELL',
    'LANG',
    'TERM',
    'TZ',
    'TMPDIR',
    'SSL_CERT_FILE',
    'SSL_CERT_DIR',
    'REQUESTS_CA_BUNDLE',
    'NODE_EXTRA_CA_CERTS',
    'HTTP_PROXY',
    'HTTPS_PROXY',
    'NO_PROXY',
    'http_proxy',
    'https_proxy',
    'no_proxy',
    # Claude Code's and Codex's logins and providers; not the rest of CLAUDE_* and CODEX_*, which holds
    # the settings of a Claude Code or Codex session that runs NASMA (its messaging socket and token, say)
    'CLAUDE_CODE_OAUTH_TOKEN',
    'CLAUDE_CODE_USE_BEDROCK',
    'CLAUDE_CODE_USE_VERTEX',
    'CLAUDE_CODE_USE_FOUNDRY',
    'CLAUDE_CODE_SKIP_BEDROCK_AUTH',
    'CLAUDE_CODE_SKIP_VERTEX_AUTH',
    'CLAUDE_CODE_SKIP_FOUNDRY_AUTH',
    'CODEX_API_KEY',
]
PASS_PREFIXES = (
    'LC_',
    'XDG_',  # the base directories are pointed at the process's own home (HOMES)
    'ANTHROPIC_',
    'OPENAI_',
    'OPENROUTER_',
    'GEMINI_',
    'GOOGLE_',
    # model providers' clouds: Bedrock, Azure, Vertex
    'AWS_',
    'AZURE_',
    'CLOUD_ML_',
    'CLOUDSDK_',
    'GCLOUD_',
    'VERTEX_',
)
# Where each CLI keeps its settings, relative to the process's own home: none of the user's load.
HOMES = {
    'HOME': '.',
    'CLAUDE_CONFIG_DIR': '.claude',
    'CODEX_HOME': '.codex',
    'XDG_CONFIG_HOME': '.config',
    'XDG_DATA_HOME': '.local/share',
    'XDG_STATE_HOME': '.local/state',
    'XDG_CACHE_HOME': '.cache',
}
OUTPUT_TAIL = 4000  # bytes of the process's output kept in the transcript
EARLIER = 'Your earlier runs have ended. Their tool calls, oldest first:'
RELAUNCH = 'Since then, this arrived (read_inbox returns only what arrives from now on):'
ANSWER_IT = 'Answer it with a2a_respond.'  # the end of an incoming A2A task
SHOWN_CALLS = 20  # the earlier tool calls a relaunch brief lists, the latest ones
INTERRUPT_WAIT = 3  # seconds a stopped process gets to write its final record after SIGINT


def _environment(extra: dict[str, str], home: Path) -> dict[str, str]:
    passed = {k: v for k, v in os.environ.items() if k in PASS_ENV or k.startswith(PASS_PREFIXES)}
    homes = {name: str((home / path).resolve()) for name, path in HOMES.items()}
    for path in homes.values():
        Path(path).mkdir(parents=True, exist_ok=True)
    return {**passed, **homes, **extra}


def _answers(call: dict[str, Any], message: str) -> bool:
    """Whether *call* answered the incoming A2A task in *message* for good: any state but ``working``
    ends the agent's turn on it, as the channel takes it, and a refused call answered nothing."""
    if call['role'] != 'tool' or call['name'] != 'a2a_respond':  # a message, a process's end, a refusal
        return False
    task = call['arguments'].get('task_id')
    return (
        call['arguments'].get('state') != 'working'
        and not str(call.get('output', '')).startswith('Error')
        and bool(task)
        and str(task) in message
    )


def _relaunch_brief(brief: str, log: list[dict[str, Any]], arrived: list[str]) -> str:
    """A brief that stands on its own: the first brief, every message earlier runs saw (in their brief
    or through read_inbox), what they did, and what arrived since. An incoming task they answered,
    after it arrived, is not asked again."""
    given = []
    for i, entry in enumerate(log):
        if entry['role'] == 'message':
            text = entry['text']
            if ANSWER_IT in text and any(_answers(later, text) for later in log[i + 1 :]):
                text = text.replace(ANSWER_IT, '(Earlier runs answered it.)')
            given.append(text)
    calls = [e for e in log if e['role'] == 'tool']
    shown = [f'- {c["name"]} {json.dumps(c["arguments"])[:200]}' for c in calls[-SHOWN_CALLS:]]
    if len(calls) > SHOWN_CALLS:
        shown.insert(0, f'- ({len(calls) - SHOWN_CALLS} earlier calls)')
    done = '\n'.join([EARLIER, *shown]) if shown else 'Your earlier runs have ended without a tool call.'
    return '\n\n'.join([brief, *given, done, RELAUNCH, *arrived])


def _charge(coordinator: Coordinator, agent: str, calls: int, tokens: int) -> None:
    """Count *agent*'s process's model use against the budget once it is reported.

    Once the budget is spent, the agent drops out (``per_agent``) or the episode stops (shared).
    The calls were already made, so the limit is passed, not reached.
    """
    coordinator.calls += calls
    coordinator.calls_by[agent] += calls
    coordinator.add_tokens(tokens, agent)
    own = coordinator.per_agent
    used, spent = (
        (coordinator.calls_by[agent], coordinator.tokens_by[agent]) if own else (coordinator.calls, coordinator.tokens)
    )
    reason = None
    if used > coordinator.max_calls:
        reason = 'call_budget_exhausted'
    elif coordinator.max_tokens is not None and spent >= coordinator.max_tokens:
        reason = 'token_budget_exhausted'
    if coordinator.stopped or agent in coordinator.dropped:
        return  # already out: what it spent while stopping still counts, but changes no reason
    if reason and own:
        coordinator.drop(agent, reason)
    elif reason:
        coordinator.halt(reason)


def _socket_owner(client_port: int, server_port: int) -> int | None:
    """The pid of the local process whose TCP socket connects from *client_port* to *server_port*.

    None when Linux's /proc cannot tell: no /proc, or the socket belongs to a
    process we may not inspect (another user, a rootful container).
    """
    try:
        table = Path('/proc/net/tcp').read_text().splitlines()[1:]
    except OSError:
        return None
    local, remote = f':{client_port:04X}', f':{server_port:04X}'
    sockets = {f'socket:[{f[9]}]' for f in map(str.split, table) if f[1].endswith(local) and f[2].endswith(remote)}
    if not sockets:
        return None
    for pid in filter(str.isdigit, os.listdir('/proc')):
        with contextlib.suppress(OSError):
            if any(os.readlink(f'/proc/{pid}/fd/{fd}') in sockets for fd in os.listdir(f'/proc/{pid}/fd')):
                return int(pid)
    return None


def _stat(pid: int | str) -> tuple[int, str] | None:
    """A process's parent pid and start time (which tells a pid apart from a later process that reuses it).

    None once the process is gone.
    """
    try:
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        return int(fields[1]), fields[19]
    except (OSError, IndexError, ValueError):
        return None


def _admitted(pid: int, launched: int) -> bool:
    """Whether *pid* is the *launched* process, descends from it, or runs in another pid namespace."""
    with contextlib.suppress(OSError):
        if os.readlink(f'/proc/{pid}/ns/pid') != os.readlink('/proc/self/ns/pid'):
            return True
    while pid > 1 and pid != launched:
        if (stat := _stat(pid)) is None:
            return False
        pid = stat[0]  # the parent
    return pid == launched


def _descendants(root: int) -> list[tuple[int, str]]:
    """Every process below *root*, as (pid, start time), found through /proc (empty where there is none)."""
    children: dict[int, list[tuple[int, str]]] = {}
    for pid in filter(str.isdigit, os.listdir('/proc') if os.path.isdir('/proc') else []):
        if stat := _stat(pid):
            children.setdefault(stat[0], []).append((int(pid), stat[1]))
    out, todo = [], [root]
    while todo:
        out += (found := children.get(todo.pop(), []))
        todo += [pid for pid, _ in found]
    return out


def _signal(group: int, tree: Iterable[tuple[int, str]], sig: int) -> None:
    """Send *sig* to the process group *group* and to each process of *tree* that is still the same process."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(group, sig)
    for pid, started in tree:
        if (stat := _stat(pid)) and stat[1] == started:
            with contextlib.suppress(OSError):
                os.kill(pid, sig)


def _alive(group: int, tree: set[tuple[int, str]]) -> bool:
    """Whether a process of the group *group*, or of *tree* (still the same process), is left."""
    try:
        os.killpg(group, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return any((stat := _stat(pid)) and stat[1] == started for pid, started in tree)


async def _stop(proc: asyncio.subprocess.Process, tree: set[tuple[int, str]]) -> None:
    """Stop *proc* and every process below it: SIGINT, then SIGTERM, then SIGKILL for whatever is left.

    SIGINT first lets a CLI write its final record (Claude Code's ``result``, with the cost) as it
    would when a user interrupts it; SIGTERM ends it without one. A wrapper that starts its own
    session (setsid, bwrap --new-session) takes the agent out of the process group, so every
    descendant is signalled too, found before the wrapper dies, with those *tree* holds from earlier.
    """
    tree = tree | set(await asyncio.to_thread(_descendants, proc.pid))
    for sig, wait in ((signal.SIGINT, INTERRUPT_WAIT), (signal.SIGTERM, 5)):
        _signal(proc.pid, tree, sig)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(proc.wait(), wait)
        if proc.returncode is not None:
            break
    _signal(proc.pid, tree, signal.SIGKILL)
    await proc.wait()


async def _stop_leftovers(group: int, tree: set[tuple[int, str]]) -> None:
    """Stop what a process that ended by itself left running in its group *group*, or of *tree*.

    SIGTERM, then SIGKILL for whatever is left a moment later. A process that left its group and was
    started after the last look at the tree is missed.
    """
    if not _alive(group, tree):
        return
    _signal(group, tree, signal.SIGTERM)
    for _ in range(20):
        await asyncio.sleep(0.1)
        if not _alive(group, tree):
            return
    _signal(group, tree, signal.SIGKILL)


def _program(pid: int | None) -> str:
    """The name of *pid*'s program, without its arguments, which may hold another organization's URL or brief."""
    with contextlib.suppress(OSError):
        return Path(f'/proc/{pid}/comm').read_text().strip()
    return ''


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


# Served beside the organization's tools: how an external agent reads its inbox and says it is done.
EXTRA_TOOLS: dict[str, dict[str, Any]] = {
    'read_inbox': {
        'description': 'Messages that arrived for you (requests, replies, alerts).',
        'parameters': {'type': 'object', 'properties': {}},
    },
    'finish': {
        'description': 'End your work with a short summary.',
        'parameters': {'type': 'object', 'properties': {'summary': {'type': 'string'}}, 'required': ['summary']},
    },
}


class ExternalAgent(Agent):
    def __init__(
        self,
        command: list[str],
        *,
        name: str = 'external',
        env: dict[str, str] | None = None,
        prices: Prices | None = None,
    ):
        if not command:
            raise ValueError('an external agent needs a command')
        self.command, self.name, self.env, self.prices = command, name, env or {}, prices
        self.pid: int | None = None  # the running process: the server answers it and its descendants

    async def run(self, ctx: AgentContext) -> list[dict[str, Any]]:
        import uvicorn

        log: list[dict[str, Any]] = []
        port, secret = _free_port(), secrets.token_urlsafe(16)
        url = f'http://127.0.0.1:{port}/{secret}/mcp'
        app = self._guard(self._app(ctx, log, secret), port, log)
        server = quiet_server(uvicorn.Config(app, host='127.0.0.1', port=port, log_level='warning'))
        serving = await start_server(server, f'MCP server of {self.name}')
        workdir = Path(tempfile.mkdtemp(prefix='nasma-external-'))
        try:
            (workdir / 'system.md').write_text(ctx.system)
            (workdir / 'mcp.json').write_text(json.dumps({'mcpServers': {'nasma': {'type': 'http', 'url': url}}}))
            coordinator = ctx.coordinator
            launched = False
            if ctx.start_idle:
                coordinator.idle[ctx.id] = True
            while not coordinator.stopped and ctx.id not in coordinator.dropped:
                if coordinator.idle[ctx.id] and not await coordinator.wait_for_work(ctx.id):
                    break
                if not coordinator.reserve_call(ctx.id):  # a launch takes a call, as a harness turn does
                    break
                arrived = [str(a) for a in coordinator.drain(ctx.id)]
                brief = _relaunch_brief(ctx.brief, log, arrived) if launched else '\n\n'.join([ctx.brief, *arrived])
                launched = True
                log += [{'role': 'message', 'text': m} for m in arrived]  # what the process saw, in order
                await self._launch(ctx, brief, url, workdir, log)
                coordinator.mark_idle(ctx.id)
        finally:
            server.should_exit = True
            with contextlib.suppress(Exception):
                await asyncio.wait_for(serving, 10)
            shutil.rmtree(workdir, ignore_errors=True)
        return log

    async def _launch(self, ctx: AgentContext, brief: str, url: str, workdir: Path, log: list[dict[str, Any]]) -> None:
        """Run the command once, counting what it reports spending as it goes; record it as one ``agent.turn``."""
        coordinator = ctx.coordinator
        values = {
            'brief': brief,
            'system': ctx.system,
            'system_file': str(workdir / 'system.md'),
            'mcp_url': url,
            'mcp_config': str(workdir / 'mcp.json'),
            'workdir': str(workdir),
            'org': ctx.org,
            'agent': ctx.id,
        }
        argv = [part.format(**values) for part in self.command]
        output_path = workdir / 'output.log'
        output = output_path.open('wb')
        env = _environment(self.env, workdir / 'home')
        sessions = Path(env['CODEX_HOME']) / 'sessions'  # Codex's session files: usage of a turn cut off
        earlier = set(sessions.rglob('rollout-*.jsonl'))
        # no input: Codex reads its stdin to the end before it starts, when stdin is not a terminal
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=output,
                stderr=output,
                cwd=workdir,
                env=env,
                start_new_session=True,
            )
        except OSError as e:  # no such program, or not one we may run: a failed launch, as a shell's 127
            output.close()
            turn = {'external': True, 'command': cli_program(self.command), 'exit_code': 127}
            ctx.bus.emit('agent.turn', ctx.id, {**turn, 'stopped': False, 'tool_calls': 0}, visibility=f'org:{ctx.org}')
            log.append({'role': 'process', 'exit_code': 127, 'output': str(e)})
            return
        self.pid = proc.pid
        tree: set[tuple[int, str]] = set()  # what the process started, as last seen
        meter, reader, calls_before = Meter(), output_path.open('rb'), len(log)
        stopped = False
        charged = [1, 0]  # calls and tokens already counted: the launch took one call

        def tool_calls() -> int:
            return sum(1 for e in log[calls_before:] if e['role'] == 'tool')

        def estimated() -> bool:
            """Codex says nothing of its model requests: one, then one after each tool call."""
            spent = meter.spent()
            return meter.cli == 'codex' and (spent is None or spent.model_calls is None)

        def measure(final: bool = False) -> None:
            meter.feed(reader.read(), final)
            spent = meter.spent()
            if spent is None and not estimated():
                return
            calls = 1 + tool_calls() if estimated() else max(1, (spent.model_calls if spent else None) or 1)
            tokens = spent.usage.tokens if spent else 0
            _charge(coordinator, ctx.id, calls - charged[0], tokens - charged[1])
            charged[:] = [calls, tokens]

        try:
            while proc.returncode is None:
                tree.update(await asyncio.to_thread(_descendants, proc.pid))  # /proc scans run off the loop
                measure()
                if coordinator.stopped or ctx.id in coordinator.dropped or coordinator.remaining() <= 0:
                    break
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(proc.wait(), min(1.0, max(0.05, coordinator.remaining())))
        finally:
            if proc.returncode is None:
                stopped = True
                await _stop(proc, tree)
            else:
                await _stop_leftovers(proc.pid, tree)
            self.pid = None
            output.close()
            measure(final=True)
            if (total := rollout_total(sorted(set(sessions.rglob('rollout-*.jsonl')) - earlier))) is not None:
                meter.codex_total(total)
                measure()  # charges what the session file adds (the output is read to its end)
            reader.close()
            if coordinator.remaining() <= 0:
                coordinator.halt('deadline')
            turn: dict[str, Any] = {
                'external': True,
                'command': cli_program(self.command),
                'exit_code': proc.returncode,
                'stopped': stopped,  # by NASMA: the deadline, the budget or the episode's end
                'tool_calls': tool_calls(),
            }
            if (spent := meter.spent()) is not None:
                if self.prices is not None:  # list prices: what the CLI says it cost is its own estimate
                    spent.usage.cost_usd = self.prices.cost(spent.usage, spent.cache_write_tokens)
                turn.update(usage=spent.usage.model_dump(), model_calls=spent.model_calls)
            if estimated():
                turn.update(model_calls=charged[0], model_calls_estimated=True)
            if meter.cli is not None:
                turn['builtin_tool_calls'] = meter.builtin_tool_calls
            if meter.error is not None:
                turn['cli_error'] = clip(meter.error, 500)
                if TOO_LONG.search(meter.error):  # its transcript outgrew the model: the agent's outcome
                    turn['rejected'] = True
            ctx.bus.emit('agent.turn', ctx.id, turn, visibility=f'org:{ctx.org}')
        with output_path.open('rb') as f:
            f.seek(max(0, f.seek(0, os.SEEK_END) - OUTPUT_TAIL))
            tail = f.read().decode(errors='replace')
        log.append({'role': 'process', 'exit_code': proc.returncode, 'output': tail})

    def _guard(self, app: Any, port: int, log: list[dict[str, Any]]) -> Any:
        """Refuse HTTP requests from any process but the one launched (see ``_admitted``), and record the refusal."""
        from starlette.responses import PlainTextResponse

        refused: set[int | None] = set()

        async def guarded(scope: Any, receive: Any, send: Any) -> None:
            if scope['type'] != 'http':
                await app(scope, receive, send)
                return
            client = scope.get('client')
            # None: /proc cannot tell, so admit. The /proc scans run off the loop, as blocking work does.
            owner = await asyncio.to_thread(_socket_owner, client[1], port) if client else None
            launched = self.pid
            if launched is not None and (owner is None or await asyncio.to_thread(_admitted, owner, launched)):
                await app(scope, receive, send)
                return
            if owner not in refused:
                refused.add(owner)
                program = _program(owner)
                log.append({'role': 'refused', 'pid': owner, 'program': program})
                logging.getLogger(__name__).warning(
                    'MCP server of %s refused process %s (%s): not the process it launched', self.name, owner, program
                )
            await PlainTextResponse('not the process this server was started for', 403)(scope, receive, send)

        return guarded

    async def _call(self, ctx: AgentContext, log: list[dict[str, Any]], name: str, arguments: dict[str, Any]) -> str:
        """Answer one MCP tool call, recording it like the harness does.

        Once the episode has stopped, a tool is not run: the answer says so, and it is no ``agent.tool``.
        """
        coordinator, ran = ctx.coordinator, True
        if name == 'read_inbox':
            items = [str(i) for i in coordinator.drain(ctx.id)]
            log += [{'role': 'message', 'text': m} for m in items]  # seen: later launches are told them too
            text = '\n\n'.join(items) or 'no messages'
        elif name == 'finish':
            text = 'ok'
        elif ctx.id in coordinator.dropped:
            text, ran = f'not run: you have stopped ({coordinator.dropped[ctx.id]})', False
        elif coordinator.stopped or coordinator.remaining() <= 0:
            text, ran = f'not run: the episode stopped ({coordinator.stop_reason or "deadline"})', False
        else:
            text = await ctx.tools.call(name, arguments)
        text = clip(text, ctx.output_limit)
        log.append({'role': 'tool', 'name': name, 'arguments': arguments, 'output': text})
        if ran:
            ctx.bus.emit(
                'agent.tool',
                ctx.id,
                {'tool': name, 'arguments': arguments, 'output': text, 'external': True},
                visibility=f'org:{ctx.org}',
            )
        return text

    def tool_schemas(self, ctx: AgentContext) -> list[dict[str, Any]]:
        return [
            *ctx.tools.schemas(),
            *({'type': 'function', 'function': {'name': n, **f}} for n, f in EXTRA_TOOLS.items()),
        ]

    def _app(self, ctx: AgentContext, log: list[dict[str, Any]], secret: str) -> Any:
        import mcp_types as types
        from mcp.server.lowlevel import Server
        from starlette.applications import Starlette
        from starlette.routing import Mount

        schemas = {s['function']['name']: s['function'] for s in ctx.tools.schemas()}
        extra = EXTRA_TOOLS

        async def list_tools(_: Any, __: Any) -> Any:
            return types.ListToolsResult(
                tools=[
                    types.Tool(
                        name=name,
                        description=f.get('description', ''),
                        input_schema=f.get('parameters') or {'type': 'object', 'properties': {}},
                    )
                    for name, f in {**schemas, **extra}.items()
                ]
            )

        async def call_tool(_: Any, params: Any) -> Any:
            text = await self._call(ctx, log, params.name, dict(params.arguments or {}))
            return types.CallToolResult(content=[types.TextContent(type='text', text=text)])

        server = Server('nasma', on_list_tools=list_tools, on_call_tool=call_tool)
        inner = server.streamable_http_app(streamable_http_path='/mcp')

        @contextlib.asynccontextmanager
        async def lifespan(_: Starlette) -> AsyncIterator[None]:
            async with inner.router.lifespan_context(inner):
                yield

        return Starlette(routes=[Mount(f'/{secret}', app=inner)], lifespan=lifespan)
