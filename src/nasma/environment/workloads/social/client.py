"""Play one social-app session from a phone (stdlib only; copied to the hosts and run there).

  python3 client.py --origin http://<app>:8080 --edge http://<cache>:8080 --plan '<json>'

The plan (from ``users.Session.plan``) says who the user is and what they do:
open the feed, load thumbnails, maybe post a photo and read it back, maybe send
a chat message, maybe watch a reel. Prints one JSON line:
``{"ok", "correct", "failed": ["app"|"media", ...], "steps": [[step, status, seconds], ...]}``.
"""

import argparse
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request

SIZES = {'thumb': 4096, 'reel': 65536}


def media(kind, n):
    """Same bytes as service.media()."""
    block = hashlib.sha256(f'{kind}:{n}'.encode()).digest()
    size = SIZES[kind]
    return (block * (size // len(block) + 1))[:size]


def request(method, url, body=None, timeout=2.5):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={'Content-Type': 'application/json'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    started = time.monotonic()
    try:
        with opener.open(req, timeout=timeout) as response:
            return response.status, response.read(), time.monotonic() - started
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), time.monotonic() - started
    except Exception:  # timeout, refused, unreachable
        return None, b'', time.monotonic() - started


def play(origin, edge, plan, timeout=2.5):
    steps, failed, correct = [], set(), True

    def step(name, part, method, url, body=None, want=200):
        status, payload, seconds = request(method, url, body, timeout)
        steps.append([name, status, round(seconds, 3)])
        if status != want:
            failed.add(part)
            return None
        return payload

    user = plan['user']
    feed = step('feed', 'app', 'GET', f'{origin}/feed?user={user}')
    if feed is not None:
        try:
            correct &= json.loads(feed).get('user') == user
        except ValueError:
            correct = False
    for n in plan.get('thumbs') or []:
        if 'media' in failed:
            break  # the app gives up on media after the first one fails
        got = step(f'thumb/{n}', 'media', 'GET', f'{edge}/thumb/{n}')
        if got is not None:
            correct &= got == media('thumb', n)
    if plan.get('post') and 'app' not in failed:
        sent = {'id': plan['post'], 'user': user, 'caption': f'photo by {user}'}
        if step('post', 'app', 'POST', f'{origin}/posts', sent, want=201) is not None:
            back = step('post/read', 'app', 'GET', f'{origin}/posts/{plan["post"]}')
            if back is not None:
                try:
                    correct &= json.loads(back) == sent
                except ValueError:
                    correct = False
    if plan.get('chat_to') and 'app' not in failed:
        message = {'from': user, 'to': plan['chat_to'], 'text': 'hey'}
        step('chat', 'app', 'POST', f'{origin}/chat', message, want=201)
    if plan.get('reel') and 'media' not in failed:
        got = step(f'reel/{plan["reel"]}', 'media', 'GET', f'{edge}/reel/{plan["reel"]}')
        if got is not None:
            correct &= got == media('reel', plan['reel'])
    return {'ok': not failed, 'correct': bool(correct) and not failed, 'failed': sorted(failed), 'steps': steps}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--origin', required=True)
    parser.add_argument('--edge', required=True)
    parser.add_argument('--plan', required=True)
    parser.add_argument('--timeout', type=float, default=2.5)
    args = parser.parse_args()
    result = play(args.origin.rstrip('/'), args.edge.rstrip('/'), json.loads(args.plan), args.timeout)
    sys.stdout.write(json.dumps(result) + '\n')


if __name__ == '__main__':
    main()
