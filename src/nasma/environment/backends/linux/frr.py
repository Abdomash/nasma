"""BGP on Linux routers with FRR: the configuration NASMA writes, and reading it and FRR's state back.

Each router runs its own zebra and bgpd inside its network namespace, with every file (configuration,
PID files, sockets) under ``<workdir>/frr/<router>/``, so the episode's cleanup finds and stops them.

The configuration pins what the simulator's model assumes (``environment/bgp.py``): eBGP routes flow
without a policy, a router announces a prefix it cannot reach, ties go to the lowest router id, a
neighbor filter is a prefix list that refuses a prefix and everything inside it, and timers are short
(keepalive 3 s, hold 9 s, reconnect after 2 s, updates sent at once), so a repair takes effect in seconds.
One best path per prefix (``maximum-paths 1``), as the model has.
"""

import ipaddress
import json
import re
import shutil
from pathlib import Path
from typing import Any

from ...bgp import Peer, Speaker

DAEMONS = Path('/usr/lib/frr')
PERMIT_SEQ = 4_000_000_000  # the permit-everything entry that ends each neighbor's prefix list


def available() -> bool:
    return (DAEMONS / 'bgpd').exists() and (DAEMONS / 'zebra').exists() and shutil.which('vtysh') is not None


def start_commands(folder: str, daemons: tuple[str, ...] = ('zebra', 'bgpd')) -> list[str]:
    """The commands that start *daemons* in a router's namespace, every file of theirs in *folder*."""
    common = f'-d -u root -g root -P 0 -z {folder}/zserv.api --vty_socket {folder}'  # -P 0: no TCP vty
    return [f'{DAEMONS}/{d} {common} -f {folder}/{d}.conf -i {folder}/{d}.pid' for d in daemons]


def list_name(neighbor: str, direction: str) -> str:
    return f'{direction}-{neighbor}'


def prefix_list(neighbor: str, direction: str, refused: list[str]) -> list[str]:
    """The prefix list of one neighbor and direction: each refused prefix and what lies inside it, then the rest."""
    name = list_name(neighbor, direction)
    lines = []
    for i, prefix in enumerate(refused, start=1):
        inside = '' if ipaddress.ip_network(prefix).prefixlen == 32 else ' le 32'
        lines.append(f'ip prefix-list {name} seq {5 * i} deny {prefix}{inside}')
    return [*lines, f'ip prefix-list {name} seq {PERMIT_SEQ} permit 0.0.0.0/0 le 32']


def bgpd_conf(speaker: Speaker) -> str:
    lines = [
        f'router bgp {speaker.asn}',
        f' bgp router-id {speaker.router_id}',
        ' no bgp ebgp-requires-policy',
        ' no bgp network import-check',
        ' bgp bestpath compare-routerid',
        ' timers bgp 3 9',
    ]
    for ip, peer in speaker.peers.items():
        lines += [f' neighbor {ip} remote-as {peer.asn}', f' neighbor {ip} timers connect 2']
        lines += [f' neighbor {ip} shutdown'] if peer.admin == 'down' else []
    lines += [' address-family ipv4 unicast', '  maximum-paths 1', *(f'  network {p}' for p in speaker.announce)]
    for ip in speaker.peers:
        lines += [
            f'  neighbor {ip} soft-reconfiguration inbound',
            f'  neighbor {ip} advertisement-interval 0',
            f'  neighbor {ip} prefix-list {list_name(ip, "in")} in',
            f'  neighbor {ip} prefix-list {list_name(ip, "out")} out',
        ]
    lines.append(' exit-address-family')
    for ip, peer in speaker.peers.items():
        lines += prefix_list(ip, 'in', peer.deny_in) + prefix_list(ip, 'out', peer.deny_out)
    return '\n'.join(lines) + '\n'


def parse(running: str) -> Speaker | None:
    """The configuration a router runs, from ``show running-config``, as the model holds it."""
    asn = re.search(r'^router bgp (\d+)', running, re.M)
    if asn is None:
        return None
    rid = re.search(r'^ bgp router-id (\S+)', running, re.M)
    peers = {ip: Peer(int(remote)) for ip, remote in re.findall(r'^ neighbor (\S+) remote-as (\d+)', running, re.M)}
    for ip in re.findall(r'^ neighbor (\S+) shutdown', running, re.M):
        if ip in peers:
            peers[ip].admin = 'down'
    for direction, ip, prefix in re.findall(r'^ip prefix-list (in|out)-(\S+) seq \d+ deny (\S+)', running, re.M):
        if ip in peers:
            (peers[ip].deny_in if direction == 'in' else peers[ip].deny_out).append(prefix)
    return Speaker(
        asn=int(asn.group(1)),
        router_id=rid.group(1) if rid else '',
        announce=re.findall(r'^  network (\S+)', running, re.M),
        peers=peers,
    )


def states(summary_json: str, received: dict[str, int]) -> dict[str, dict[str, Any]]:
    """Per neighbor: the session state and route counts, from ``show bgp ipv4 unicast summary json``."""
    data = _json(summary_json)
    peers = data.get('peers') or data.get('ipv4Unicast', {}).get('peers') or {}
    return {
        ip: {
            'state': 'established' if p.get('state') == 'Established' else 'down',
            'received': received.get(ip, 0),
            'accepted': p.get('pfxRcd', 0) if p.get('state') == 'Established' else 0,
            'advertised': p.get('pfxSnt', 0) if p.get('state') == 'Established' else 0,
        }
        for ip, p in peers.items()
    }


def received_count(neighbor_json: str) -> int:
    """How many routes came in from a neighbor before its filter, from ``... received-routes json``."""
    data = _json(neighbor_json)
    return int(data.get('totalPrefixCounter', len(data.get('receivedRoutes', {}))))


def routes(table_json: str) -> list[dict[str, Any]]:
    """bgp.routes's rows from ``show bgp ipv4 unicast json``, as the model gives them."""
    rows = []
    for prefix, paths in (_json(table_json).get('routes') or {}).items():
        for path in paths:
            if not path.get('valid'):
                continue
            peer = path.get('peerId')
            own = peer in (None, '(unspec)', '0.0.0.0')
            hop = next((h.get('ip') for h in path.get('nexthops', []) if h.get('ip')), None)
            rows.append(
                {
                    'prefix': prefix,
                    'next_hop': None if own else hop,
                    'as_path': [int(a) for a in str(path.get('path', '')).split() if a.isdigit()],
                    'neighbor': None if own else peer,
                    'best': bool(path.get('bestpath')),
                }
            )
    return sorted(rows, key=lambda r: (ipaddress.ip_network(r['prefix']), r['neighbor'] or ''))


def _json(text: str) -> dict[str, Any]:
    try:
        data = json.loads(text[text.index('{') :])
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
