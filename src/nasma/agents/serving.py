"""Local HTTP servers for agents (A2A endpoints, MCP endpoints for external agents)."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

START_WAIT = 4  # seconds a server gets to start listening


def quiet_server(config: Any) -> Any:
    """A uvicorn server that leaves the process's signal handlers alone.

    A default uvicorn server replaces the SIGINT and SIGTERM handlers while it
    serves, which would bypass the runner's cleanup on Ctrl-C, and with several
    servers could restore the handlers in the wrong order.
    """
    import uvicorn

    class Server(uvicorn.Server):
        @contextlib.contextmanager
        def capture_signals(self):  # type: ignore[override]
            yield

    return Server(config)


async def start_server(server: Any, name: str) -> asyncio.Task[None]:
    """Serve with *server* in a task, once it listens; raise RuntimeError if it does not start in time.

    uvicorn calls sys.exit when it cannot start (its port taken, say), which would end the whole run:
    here it ends only the server's task.
    """

    async def serve() -> None:
        with contextlib.suppress(SystemExit):
            await server.serve()

    task = asyncio.create_task(serve())
    for _ in range(int(START_WAIT / 0.02)):
        if server.started or task.done():
            break
        await asyncio.sleep(0.02)
    if not server.started:
        server.should_exit = True
        with contextlib.suppress(Exception):
            await asyncio.wait_for(task, 5)
        raise RuntimeError(f'{name} did not start')
    return task
