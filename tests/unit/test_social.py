"""The social workload: reproducible users, the app's servers and client, and the workload."""

import http.client
import json
import shutil
import socket
import subprocess
import sys
import time
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import pytest

from nasma.environment import topology as topo
from nasma.environment.workloads import KINDS, WorkloadSpec, create
from nasma.environment.workloads.social import client, users

from ..conftest import CONFIGS, ROOT

SOCIAL = ROOT / 'src' / 'nasma' / 'environment' / 'workloads' / 'social'


# ---- users and sessions ------------------------------------------------------------------------
def sessions(seed, n=300):
    import random

    people = users.make_users(6, random.Random(seed))
    planner = users.Planner(people, seed)
    return people, [planner.next() for _ in range(n)]


def test_the_same_seed_gives_the_same_users_and_sessions():
    a, b = sessions(7), sessions(7)
    assert a[0] == b[0] and [s.plan() for s in a[1]] == [s.plan() for s in b[1]]
    assert [s.plan() for s in sessions(8)[1]] != [s.plan() for s in a[1]]


def test_every_session_uses_both_paths_but_only_some_post_chat_or_watch():
    _, plan = sessions(3, 600)
    assert all(s.actions[:2] == ['feed', 'thumbs'] and 1 <= len(s.thumbs) <= 3 for s in plan)
    for action in ('post', 'chat', 'reel'):
        share = sum(action in s.actions for s in plan) / len(plan)
        assert 0.02 < share < 0.6, (action, share)
    assert all(0 < s.gap_s <= 4.5 for s in plan)
    posts = [s.post for s in plan if s.post]
    assert len(posts) == len(set(posts))


def test_scrollers_never_post():
    _, plan = sessions(11, 600)
    assert not [s for s in plan if s.persona == 'scroller' and s.post]


# ---- the app's servers and client (real processes on localhost) ------------------------------
def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


@pytest.fixture
def app():
    port = free_port()
    proc = subprocess.Popen([sys.executable, str(SOCIAL / 'service.py'), '--role', 'both', '--port', str(port)])
    url = f'http://127.0.0.1:{port}'
    for _ in range(50):
        if client.request('GET', f'{url}/health')[0] == 200:
            break
        time.sleep(0.1)
    yield url
    proc.terminate()
    proc.wait(5)


def test_a_full_session_succeeds_and_its_post_is_stored(app):
    plan = {'user': 'u1', 'thumbs': [1, 9], 'post': 'p-1', 'chat_to': 'u2', 'reel': 3}
    result = client.play(app, app, plan)
    assert result == {**result, 'ok': True, 'correct': True, 'failed': []}
    assert [s[0] for s in result['steps']] == ['feed', 'thumb/1', 'thumb/9', 'post', 'post/read', 'chat', 'reel/3']
    assert json.loads(client.request('GET', f'{app}/posts')[1])['ids'] == ['p-1']
    metrics = json.loads(client.request('GET', f'{app}/metrics')[1])
    assert metrics['requests'] >= 7 and metrics['errors'] == 0


def test_a_dead_edge_fails_the_media_but_not_the_app(app):
    dead = f'http://127.0.0.1:{free_port()}'
    result = client.play(app, dead, {'user': 'u1', 'thumbs': [2], 'reel': 1, 'post': 'p-2'}, timeout=1)
    assert not result['ok'] and result['failed'] == ['media']
    assert 'reel/1' not in [s[0] for s in result['steps']]  # no point trying more media
    assert 'post' in [s[0] for s in result['steps']]


def test_media_bytes_are_checked():
    from nasma.environment.workloads.social import service

    assert service.media('thumb', 4) == client.media('thumb', 4) != client.media('thumb', 5)


# ---- the workload itself -------------------------------------------------------------------------
@pytest.fixture
def mobile():
    return topo.load(CONFIGS / 'topologies' / 'mobile.yaml')


def test_social_is_registered_and_checks_its_hosts(mobile):
    assert 'social' in KINDS
    w: Any = create(
        WorkloadSpec.model_validate({'kind': 'social', 'name': 's', 'client': 'ue2', 'edge': 'mec', 'seed': 5}), mobile
    )
    assert w.origin == 'web' and w.edge_url == 'http://172.16.250.30:8080'
    with pytest.raises(ValueError, match='no host'):
        create(WorkloadSpec.model_validate({'kind': 'social', 'edge': 'nowhere'}), mobile)


def test_the_ticket_says_what_the_user_sees(mobile):
    w: Any = create(WorkloadSpec.model_validate({'kind': 'social', 'name': 's', 'edge': 'mec'}), mobile)
    w.failed_parts = {'media'}
    assert 'photos and videos' in w.observation(False)
    w.failed_parts = {'app'}
    assert 'feed' in w.observation(False)


# ---- HEAD, the post store, and files in the backend's workdir -------------------------------------
def serve(argv: list[str], health: str) -> subprocess.Popen:
    proc = subprocess.Popen([sys.executable, *argv])
    for _ in range(50):
        if client.request('GET', health)[0] == 200:
            return proc
        time.sleep(0.1)
    proc.terminate()
    raise RuntimeError(f'{argv[0]} did not start')


@pytest.fixture
def services(tmp_path):
    """The order service and the social app, as they run on Mininet hosts."""
    orders, social = free_port(), free_port()
    service = ROOT / 'src' / 'nasma' / 'environment' / 'workloads' / 'order_service.py'
    procs = [
        serve([str(service), '--port', str(orders), '--db', str(tmp_path / 'o.db')], f'http://127.0.0.1:{orders}/'),
        serve(
            [str(SOCIAL / 'service.py'), '--role', 'both', '--port', str(social), '--store', str(tmp_path / 'p.jsonl')],
            f'http://127.0.0.1:{social}/health',
        ),
    ]
    yield f'http://127.0.0.1:{orders}', f'http://127.0.0.1:{social}'
    for proc in procs:
        proc.terminate()
        proc.wait(5)


def test_head_gets_the_status_get_does_without_a_body(services):
    orders, social = services
    for url in (
        f'{orders}/',
        f'{orders}/stats',
        f'{orders}/orders/none',
        f'{social}/',
        f'{social}/feed',
        f'{social}/x',
    ):
        conn = http.client.HTTPConnection(urlsplit(url).netloc, timeout=5)
        statuses = []
        for method in ('GET', 'HEAD'):
            conn.request(method, urlsplit(url).path)
            response = conn.getresponse()
            body = response.read()
            statuses.append(response.status)
        assert statuses[0] == statuses[1] != 501 and body == b'', url
        if shutil.which('curl'):  # what the Linux backend runs, minus the namespaces
            run = subprocess.run(
                ['curl', '-s', '-m', '5', '--head', '-w', '\nNASMA_HTTP=%{http_code}', '--url', url],
                capture_output=True,
                text=True,
                timeout=10,
            )
            assert run.returncode == 0 and run.stdout.endswith(f'NASMA_HTTP={statuses[0]}'), url


class LocalEv:
    """Runs a workload's host commands on this machine, and has no network at all."""

    workdir = '/unused'

    async def exec(self, node, command, timeout=30.0):
        run = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=timeout)
        return SimpleNamespace(output=run.stdout + run.stderr, exit_code=run.returncode)

    async def http(self, *args, **kwargs):
        raise AssertionError('the persistence check must not use the network')


async def test_stored_posts_are_read_from_the_servers_file_not_over_the_network(services, tmp_path, mobile):
    _, social = services
    result = client.play(social, social, {'user': 'u1', 'thumbs': [1], 'post': 'p-9'})
    assert result['ok']
    w: Any = create(WorkloadSpec.model_validate({'kind': 'social', 'name': 's', 'edge': 'mec'}), mobile)
    w.remote, w.port = str(tmp_path), int(social.rsplit(':', 1)[1])
    (tmp_path / f'posts-{w.port}.jsonl').write_text((tmp_path / 'p.jsonl').read_text())
    w.posted = ['p-9']
    assert await w.invariants(LocalEv()) == {'s_posts_persisted': True}
    w.posted = ['p-9', 'p-lost']
    assert await w.invariants(LocalEv()) == {'s_posts_persisted': False}
    w.remote = str(tmp_path / 'none')
    assert await w.invariants(LocalEv()) == {'s_posts_persisted': False}  # posts made, but no store at all


async def test_social_files_and_servers_live_in_the_backends_workdir(mobile):
    w: Any = create(WorkloadSpec.model_validate({'kind': 'social', 'name': 's', 'edge': 'mec'}), mobile)
    ev = RecordingEv()
    await w.setup(ev)
    assert {path.rsplit('/', 1)[0] for _, path in ev.files} == {'/tmp/nasma-abcd1234/social'}
    started = [c for _, c in ev.commands if 'service.py' in c]
    assert started and all(c.startswith('python3 /tmp/nasma-abcd1234/social/service.py') for c in started)
    assert '--store /tmp/nasma-abcd1234/social/posts-8080.jsonl' in next(c for c in started if '--role origin' in c)


class RecordingEv:
    workdir = '/tmp/nasma-abcd1234'

    def __init__(self):
        self.files: list[tuple[str, str]] = []
        self.commands: list[tuple[str, str]] = []
        self.started = False

    async def write_file(self, host, path, content):
        self.files.append((host, path))

    async def exec(self, node, command, timeout=30.0):
        self.commands.append((node, command))
        self.started = self.started or 'service.py' in command
        return SimpleNamespace(output='1234\n', exit_code=0)

    async def http(self, host, method, url, body=None, timeout=3.0):
        role = 'origin' if host == 'web' else 'edge'
        return SimpleNamespace(status=200 if self.started else None, body=f'{{"role": "{role}"}}', error=None)


def test_a_restarted_origin_still_serves_the_posts_it_stored(tmp_path):
    port, store = free_port(), tmp_path / 'posts.jsonl'
    argv = [str(SOCIAL / 'service.py'), '--role', 'both', '--port', str(port), '--store', str(store)]
    url = f'http://127.0.0.1:{port}'
    first = serve(argv, f'{url}/health')
    try:
        assert client.play(url, url, {'user': 'u1', 'thumbs': [1], 'post': 'p-kept'})['ok']
    finally:
        first.terminate()
        first.wait(5)
    second = serve(argv, f'{url}/health')
    try:
        assert client.request('GET', f'{url}/posts/p-kept')[0] == 200
        assert json.loads(client.request('GET', f'{url}/posts')[1])['ids'] == ['p-kept']
    finally:
        second.terminate()
        second.wait(5)
