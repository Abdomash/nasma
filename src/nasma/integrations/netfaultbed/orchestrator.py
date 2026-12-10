"""The client for the testbed's own service: the only file that knows its API.

NASMA uses it to hold the testbed, check that it is ready, activate a topology
and read its path probes. Everything else (faults, repairs, reads) goes to ONOS
and the machines directly, so a change of this service touches this file only.
"""

import asyncio
from typing import Any

import httpx

TOOL = 'nasma'  # how our telemetry requests are counted


class OrchestratorError(RuntimeError):
    pass


class Orchestrator:
    def __init__(self, base_url: str, token: str, ca: str | None = None, user: str = 'nasma'):
        self.user = user
        self.client = httpx.AsyncClient(
            base_url=base_url.rstrip('/'),
            timeout=60,
            verify=ca or True,
            headers={'X-NetFaultBed-Token': token, 'X-AgenNet-User': user},
        )

    async def busy(self) -> str:
        r = await self.client.get('/api/busy')
        r.raise_for_status()
        return r.text.strip()

    async def state(self) -> dict[str, Any]:
        r = await self.client.get('/api/state')
        r.raise_for_status()
        return r.json()

    async def active_topology(self) -> str | None:
        topology = (await self.state()).get('topology')
        return topology.get('name') if isinstance(topology, dict) else topology

    async def hold(self, seconds: float) -> bool:
        """Take the testbed for *seconds*: True when held, False when the testbed has no hold yet.

        Raises when it is busy.
        """
        r = await self.client.post('/api/hold', json={'owner': self.user, 'seconds': seconds})
        if r.status_code == 404:
            busy = await self.busy()
            if busy != 'idle':
                raise OrchestratorError(f'the testbed is busy ({busy}); wait until /api/busy says idle')
            return False
        if r.status_code >= 400:
            raise OrchestratorError(f'hold refused: {_detail(r)}')
        return True

    async def release(self) -> None:
        r = await self.client.post('/api/hold/release', json={'owner': self.user})
        if r.status_code not in (200, 204, 404):
            raise OrchestratorError(f'release refused: {_detail(r)}')

    async def activate(self, topology: str, timeout: float = 300) -> None:
        """Activate a testbed topology and wait until it is active."""
        r = await self.client.post('/api/action', json={'action': 'topology.activate', 'target': topology})
        if r.status_code >= 400:
            raise OrchestratorError(f'topology.activate {topology}: {_detail(r)}')
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            state = await self.state()
            if not state.get('switching') and await self.active_topology() == topology:
                return
            await asyncio.sleep(5)
        raise OrchestratorError(f'topology {topology} was not active after {timeout:.0f} s')

    async def paths(self) -> list[dict[str, Any]]:
        r = await self.client.get('/api/telemetry/paths', params={'tool': TOOL})
        r.raise_for_status()
        return r.json().get('paths', [])

    async def close(self) -> None:
        await self.client.aclose()


def _detail(r: httpx.Response) -> str:
    try:
        return str(r.json().get('detail'))
    except ValueError:
        return r.text
