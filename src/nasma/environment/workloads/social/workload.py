"""Mobile social-media use: a phone's users scroll, post, chat and watch, at random but reproducibly.

The app server (``origin``, default: the topology's service host) serves feeds,
posts and chat; the edge cache (``edge``) serves thumbnails and reels. Setup
copies ``service.py`` and ``client.py`` to the hosts and starts both servers
(once, even when several phones share them). Each sample is one session that
``client.py`` plays on the phone: it succeeds when every request in it does,
and is content-correct when the feed, the media bytes and any post read back
are what they should be. At the end, every post a user saw succeed must be on
the app server: read from the file the server stores posts in, on the server
itself, so no firewall rule or network change can hide a stored post.
"""

import asyncio
import json
import random
import shlex
from pathlib import Path
from typing import Any

from pydantic import Field

from ....telemetry.scoring import RecoveryPolicy
from ...access import EvaluatorView
from ...topology import Topology
from ..base import Sample, Strict, Workload
from .users import Planner, make_users

HERE = Path(__file__).resolve().parent


def session_seed(seed: int, name: str) -> int:
    return random.Random(f'{seed}:{name}:sessions').getrandbits(32)


class SocialParams(Strict):
    client: str | None = Field(default=None, description="the phone (default: the topology's customer)")
    origin: str | None = Field(default=None, description="the app server (default: the topology's service host)")
    edge: str | None = Field(default=None, description='the media cache (default: the origin)')
    port: int = Field(default=8080, ge=1, le=65535, description='where the app server and the cache listen')
    users: int = Field(default=6, ge=1, description='users on the phone, each with its own habits')
    mean_gap_s: float = Field(default=3.0, gt=0, description='mean think time between sessions')
    max_gap_s: float = Field(default=4.5, gt=0, description='longest think time between sessions')


class Social(Workload[SocialParams]):
    kind = 'social'
    Params = SocialParams
    requires = frozenset({'exec', 'files', 'http'})
    policy = RecoveryPolicy(
        window_seconds=10, max_latency_seconds=5, min_success_fraction=1, max_probe_gap_seconds=7, min_samples=3
    )

    def __init__(self, name: str, params: dict[str, Any], topology: Topology):
        super().__init__(name, params, topology)
        p = self.params
        client = p.client or topology.customer
        origin = p.origin or topology.service
        if not client or not origin:
            raise ValueError('social needs client and origin hosts (or topology customer and service)')
        self.client, self.origin = str(client), str(origin)
        self.edge = str(p.edge or origin)
        if p.mean_gap_s > p.max_gap_s:
            raise ValueError(f'social: mean_gap_s {p.mean_gap_s:g} is above max_gap_s {p.max_gap_s:g}')
        gap = type(self).policy.max_probe_gap_seconds  # both scale with the pace
        if p.max_gap_s >= gap:  # sessions would end further apart than scoring allows, and never count
            raise ValueError(f'social: max_gap_s must be under {gap:g} s, the longest gap scoring allows')
        for host in (self.client, self.origin, self.edge):
            if host not in topology.hosts:
                raise ValueError(f'social: no host {host!r} in topology {topology.name}')
        self.port = p.port
        self.origin_url = f'http://{topology.hosts[self.origin].ip}:{self.port}'
        self.edge_url = f'http://{topology.hosts[self.edge].ip}:{self.port}'
        seed = p.seed
        rng = random.Random(f'{seed}:{name}:users')
        self.users = make_users(p.users, rng, prefix=f'{name}-u')
        self.planner = Planner(
            self.users,
            seed=session_seed(seed, name),
            mean_gap_s=p.mean_gap_s,
            max_gap_s=p.max_gap_s,
            tag=f'{p.tag or "s"}-',
        )
        self.posted: list[str] = []
        self.failed_parts: set[str] = set()  # app / media, from the latest failed session
        self.actions: dict[str, int] = {}
        self.gap = 3.0  # think time before the next session, set by each session
        self.remote = ''  # set in setup, in the backend's workdir, which goes with the episode

    @property
    def store(self) -> str:
        """Where the app server stores its posts, one JSON line each."""
        return f'{self.remote}/posts-{self.port}.jsonl'

    async def setup(self, ev: EvaluatorView) -> None:
        self.remote = f'{ev.workdir}/social'
        for host in {self.client, self.origin, self.edge}:
            for file in ('service.py', 'client.py'):
                await ev.write_file(host, f'{self.remote}/{file}', (HERE / file).read_text())
        if self.edge == self.origin:
            await self._start(ev, self.origin, 'both')
        else:
            await self._start(ev, self.origin, 'origin')
            await self._start(ev, self.edge, 'edge')

    async def _start(self, ev: EvaluatorView, host: str, role: str) -> None:
        health = f'http://127.0.0.1:{self.port}/health'
        current = await ev.http(host, 'GET', health, None, 2)
        if current.status == 200:
            if f'"{role}"' not in current.body and '"both"' not in current.body:
                raise RuntimeError(f'setup: {host}:{self.port} already serves another role: {current.body[:80]}')
            return
        store = f' --store {self.store}' if role != 'edge' else ''
        pidfile = f'{self.remote}/{role}-{self.port}.pid'
        command = (
            f'python3 {self.remote}/service.py --role {role} --port {self.port}{store} --pidfile {pidfile} --daemon'
        )
        await ev.exec(host, command, 15)
        current = await ev.http(host, 'GET', health, None, 3)
        if current.status != 200:
            raise RuntimeError(f'setup: social {role} did not start on {host}: {current.error or current.body[:120]}')

    async def probe(self, ev: EvaluatorView) -> Sample:
        session = self.planner.next()
        self.gap = session.gap_s
        for action in session.actions:
            self.actions[action] = self.actions.get(action, 0) + 1
        command = (
            f'python3 {self.remote}/client.py --origin {self.origin_url} --edge {self.edge_url} '
            f'--plan {shlex.quote(json.dumps(session.plan()))}'
        )
        started = ev.bus.now()
        out = await ev.exec(self.client, command, 30)
        try:
            result = json.loads(out.output.strip().splitlines()[-1])
            ok, correct, failed = bool(result['ok']), bool(result['correct']), list(result['failed'])
            detail = f'{session.user}/{session.persona} ' + ' '.join(f'{s}={c}' for s, c, _ in result['steps'])
        except (ValueError, IndexError, KeyError, TypeError):
            ok, correct, failed = False, False, ['app', 'media']
            detail = f'client error: {out.output.strip()[:160]}'
        if ok and session.post:
            self.posted.append(session.post)
        if not ok:
            self.failed_parts = set(failed)
        return Sample(
            workload=self.name,
            started_at=started,
            completed_at=ev.bus.now(),
            success=ok,
            content_correct=correct,
            detail=detail[:300],
        )

    async def run(self, ev: EvaluatorView, stop: asyncio.Event) -> None:
        """One session after another, with the planner's random think time between them."""
        while not stop.is_set():
            await self.measure(ev)
            try:
                await asyncio.wait_for(stop.wait(), self.gap * self.pace)
            except TimeoutError:
                pass

    async def invariants(self, ev: EvaluatorView) -> dict[str, bool]:
        result = await ev.exec(self.origin, f'cat {self.store}', 10)
        if result.exit_code not in (0, None):  # no file: nothing was stored
            return {f'{self.name}_posts_persisted': not self.posted}
        try:
            ids = {json.loads(line)['id'] for line in result.output.splitlines() if line.strip()}
        except (ValueError, KeyError, TypeError):
            return {f'{self.name}_posts_persisted': False}
        return {f'{self.name}_posts_persisted': set(self.posted) <= ids}

    def endpoints(self) -> list[tuple[str | None, str]]:
        app = (self.origin, f'the social app, {self.origin_url}/ (TCP port {self.port})')
        if self.edge == self.origin:
            return [app]
        return [app, (self.edge, f"the social app's media cache, {self.edge_url}/ (TCP port {self.port})")]

    def observation(self, healthy: bool) -> str:
        """What the phone saw, as a client's agent would report it: which addresses failed, not why."""
        if healthy:
            return 'the app works normally on their phone'
        app, media = f'{self.origin_url}/', f'{self.edge_url}/'
        if self.failed_parts == {'media'}:
            return (
                f'the app opens and the feed from {app} loads, but photos and videos from {media} '
                'never load (no response)'
            )
        if self.failed_parts == {'app'}:
            return (
                f'the app will not load the feed from {app} (no response), and posts and messages fail to send; '
                f'photos and videos from {media} still load'
            )
        return f'the app does not work at all: neither the feed from {app} nor photos and videos from {media} respond'

    def summary(self) -> dict[str, Any]:
        personas: dict[str, int] = {}
        for u in self.users:
            personas[u.persona] = personas.get(u.persona, 0) + 1
        return {**super().summary(), 'posts': len(self.posted), 'actions': self.actions, 'personas': personas}
