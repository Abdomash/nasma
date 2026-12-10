"""Open vSwitch command lines: typed flows to ``ovs-ofctl`` syntax and back, and output parsers."""

import json
import re
from typing import Any

from ...operations import FirewallRule, Flow

OFCTL = ['ovs-ofctl', '-O', 'OpenFlow13']

_TO_OFCTL = {
    'in_port': 'in_port',
    'eth_src': 'dl_src',
    'eth_dst': 'dl_dst',
    'eth_type': 'dl_type',
    'ip_src': 'nw_src',
    'ip_dst': 'nw_dst',
    'ip_proto': 'nw_proto',
    'ip_dscp': 'ip_dscp',
}
_FROM_OFCTL = {v: k for k, v in _TO_OFCTL.items()}
_PROTOCOLS = ('ip', 'tcp', 'udp', 'icmp', 'arp')


def match_text(match: dict[str, Any]) -> str:
    """Neutral match fields as an ``ovs-ofctl`` match (adding the prerequisites OpenFlow needs)."""
    m = dict(match)
    protocol = m.pop('protocol', None)
    if protocol is None:
        if any(k.startswith('tcp_') for k in m):
            protocol = 'tcp'
        elif any(k.startswith('udp_') for k in m):
            protocol = 'udp'
        elif any(k in m for k in ('ip_src', 'ip_dst', 'ip_proto', 'ip_dscp')):
            protocol = 'ip'
    parts = [protocol] if protocol else []
    for key, value in m.items():
        if key in ('tcp_src', 'udp_src'):
            parts.append(f'tp_src={value}')
        elif key in ('tcp_dst', 'udp_dst'):
            parts.append(f'tp_dst={value}')
        else:
            parts.append(f'{_TO_OFCTL[key]}={value}')
    return ','.join(parts)


def action_text(action: str) -> str:
    name, _, arg = action.partition(':')
    return {'drop': 'drop', 'normal': 'NORMAL', 'flood': 'FLOOD', 'controller': 'CONTROLLER:65535'}.get(name) or (
        f'output:{arg}' if name == 'output' else f'set_field:{arg}->ip_dscp'
    )


def cookie_text(cookie: str) -> str:
    """*cookie* as ``ovs-ofctl`` takes it; raises ValueError unless it is a hex number of at most 64 bits."""
    if not re.fullmatch(r'(0x)?[0-9a-fA-F]{1,16}', cookie):
        raise ValueError(f'bad cookie {cookie!r}: give a hex number such as 0x5ec')
    return f'0x{int(cookie, 16):x}'


def flow_text(flow: Flow) -> str:
    parts = []
    if flow.cookie:
        parts.append(f'cookie={cookie_text(flow.cookie)}')
    parts.append(f'priority={flow.priority}')
    if flow.idle_timeout:
        parts.append(f'idle_timeout={flow.idle_timeout}')
    match = match_text(flow.match)
    if match:
        parts.append(match)
    return ','.join(parts) + ' actions=' + ','.join(action_text(a) for a in flow.actions)


def parse_flows(output: str) -> list[Flow]:
    """``ovs-ofctl dump-flows --no-names`` lines as flows (fields we do not model are kept under their ofctl names)."""
    flows = []
    for line in output.splitlines():
        line = line.strip()
        if ' actions=' not in line and not line.startswith('cookie='):
            continue
        head, _, actions = line.partition(' actions=')
        fields: dict[str, str] = {}
        flags = []
        for token in re.split(r',\s*|\s+', head):
            if not token:
                continue
            key, sep, value = token.partition('=')
            if sep:
                fields[key] = value
            else:
                flags.append(key)
        match: dict[str, Any] = {}
        protocol = next((f for f in flags if f in _PROTOCOLS), None)
        if protocol:
            match['protocol'] = protocol
        for key, value in fields.items():
            if key in (
                'cookie',
                'duration',
                'table',
                'n_packets',
                'n_bytes',
                'priority',
                'idle_timeout',
                'idle_age',
                'hard_age',
                'hard_timeout',
                'reset_counts',
            ):
                continue
            if key in ('tp_src', 'tp_dst', 'tcp_src', 'tcp_dst', 'udp_src', 'udp_dst'):
                side = key.split('_')[1]
                prefix = protocol if protocol in ('tcp', 'udp') else 'tcp'
                match[f'{prefix}_{side}'] = int(value)
            else:
                name = _FROM_OFCTL.get(key, key)
                match[name] = int(value) if value.isdigit() else value
        flows.append(
            Flow.model_construct(
                priority=int(fields.get('priority', 32768)),
                match=match,
                actions=_parse_actions(actions),
                cookie=fields.get('cookie'),
                idle_timeout=int(fields['idle_timeout']) if 'idle_timeout' in fields else None,
                packets=int(fields['n_packets']) if 'n_packets' in fields else None,
            )
        )
    return flows


def _parse_actions(text: str) -> list[str]:
    out = []
    for raw in re.split(r',(?![^()]*\))', text.strip()):
        a = raw.strip()
        if not a or a == 'drop':
            out.append('drop')
        elif a == 'NORMAL':
            out.append('normal')
        elif a == 'FLOOD':
            out.append('flood')
        elif a.startswith('CONTROLLER'):
            out.append('controller')
        elif a.startswith('output:') or a.isdigit():
            out.append('output:' + a.removeprefix('output:'))
        elif (m := re.fullmatch(r'set_field:(\d+)->ip_dscp', a)) or (m := re.fullmatch(r'mod_nw_tos:(\d+)', a)):
            value = int(m.group(1))
            out.append(f'set_dscp:{value if "ip_dscp" in a else value // 4}')
        else:
            out.append(a)
    return out or ['drop']


def parse_port_desc(output: str) -> dict[int, dict[str, Any]]:
    """``ovs-ofctl dump-ports-desc``: per OpenFlow port, its interface name and admin/link state."""
    ports: dict[int, dict[str, Any]] = {}
    current: dict[str, Any] | None = None
    for line in output.splitlines():
        if m := re.match(r'\s*(\d+)\(([^)]+)\):', line):
            current = {'port': int(m.group(1)), 'name': m.group(2), 'admin': 'up', 'link': 'up'}
            ports[current['port']] = current
        elif re.match(r'\s*LOCAL\(', line):
            current = None
        elif current is not None and (m := re.match(r'\s*config:\s*(.*)', line)):
            current['admin'] = 'down' if 'PORT_DOWN' in m.group(1) else 'up'
        elif current is not None and (m := re.match(r'\s*state:\s*(.*)', line)):
            current['link'] = 'down' if 'LINK_DOWN' in m.group(1) else 'up'
    return ports


def parse_port_stats(output: str) -> dict[int, dict[str, int]]:
    """``ovs-ofctl dump-ports``: rx/tx packets and drops per port."""
    stats: dict[int, dict[str, int]] = {}
    port = None
    for line in output.splitlines():
        if m := re.match(r'\s*port\s+(\d+):\s*rx pkts=(\d+), bytes=(\d+), drop=(\d+), errs=(\d+)', line):
            port = int(m.group(1))
            stats[port] = {
                'rx_packets': int(m.group(2)),
                'rx_bytes': int(m.group(3)),
                'dropped': int(m.group(4)),
                'errors': int(m.group(5)),
            }
        elif port is not None and (m := re.match(r'\s*tx pkts=(\d+), bytes=(\d+), drop=(\d+), errs=(\d+)', line)):
            stats[port].update(tx_packets=int(m.group(1)), tx_bytes=int(m.group(2)))
            stats[port]['dropped'] += int(m.group(3))
            stats[port]['errors'] += int(m.group(4))
            port = None
    return stats


VSCTL_JSON = ['ovs-vsctl', '--format=json']


def _uuids(value: Any) -> set[str]:
    """An OVSDB reference column: one ``["uuid", id]`` or a ``["set", [...]]`` of them."""
    if isinstance(value, list) and value[:1] == ['uuid']:
        return {value[1]}
    if isinstance(value, list) and value[:1] == ['set']:
        return {v[1] for v in value[1]}
    return set()


def _rows(output: str) -> list[list[Any]]:
    try:
        return json.loads(output).get('data', [])
    except (ValueError, AttributeError):
        return []


def controller_connected(bridge: str, controllers: str) -> bool:
    """Whether a controller of this bridge is connected.

    *bridge* is ``list Bridge <name>`` with ``--columns=controller``, *controllers* is
    ``list Controller`` with ``--columns=_uuid,is_connected``, both in ``--format=json``.
    Only the bridge's own rows count: other bridges on the machine may use the same target.
    """
    ours = {u for row in _rows(bridge) for u in _uuids(row[0])}
    return any(row[1] is True for row in _rows(controllers) if _uuids(row[0]) & ours)


def parse_mtus(output: str) -> dict[str, int]:
    """``ip -o link show``: MTU per interface."""
    out = {}
    for line in output.splitlines():
        if m := re.match(r'\d+:\s+([^:@]+)(@\S+)?:.*\smtu (\d+)', line):
            out[m.group(1)] = int(m.group(3))
    return out


def firewall_argv(op: str, rule: FirewallRule) -> list[str]:
    argv = ['iptables', op, rule.chain]
    if rule.source:
        argv += ['-s', rule.source]
    if rule.destination:
        argv += ['-d', rule.destination]
    if rule.protocol:
        argv += ['-p', rule.protocol]
    if rule.dport:
        argv += ['--dport', str(rule.dport)]
    return [*argv, '-j', rule.action]


def parse_firewall(output: str) -> list[str]:
    """``iptables -S`` rules in the vocabulary's text form (policies are left out)."""
    rules = []
    for line in output.splitlines():
        if not line.startswith('-A '):
            continue
        try:
            rules.append(FirewallRule.model_validate(line).text())
        except ValueError:
            rules.append(line.removeprefix('-A '))
    return rules
