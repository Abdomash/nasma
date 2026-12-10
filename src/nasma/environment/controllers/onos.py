"""A minimal ONOS REST client: devices, flows and the controller view, and typed flows <-> ONOS rules.

Backends that change switches through Open vSwitch need ONOS to keep flows it did
not install (``allowExtraneousRules``), or it deletes injected faults and agents'
repairs within seconds; ``scripts/onos`` configures a development instance that
way, and ``reachable`` (``nasma doctor``, and Mininet before it builds anything)
refuses an ONOS that is not. Backends that cannot reach a switch directly install flows through ONOS
(``add_flow``), under their own application id.
"""

import base64
import json
import urllib.error
import urllib.request
from typing import Any

from ..operations import Flow

FLOW_RULE_MANAGER = 'org.onosproject.net.flow.impl.FlowRuleManager'


class Onos:
    def __init__(self, base_url: str, user: str = 'onos', password: str = 'rocks'):
        self.base = base_url.rstrip('/')
        token = base64.b64encode(f'{user}:{password}'.encode()).decode()
        self.headers = {'Authorization': f'Basic {token}', 'Accept': 'application/json'}

    def _send(self, method: str, path: str, body: Any = None, timeout: float = 10) -> tuple[str, Any]:
        data = None if body is None else json.dumps(body).encode()
        headers = dict(self.headers, **({'Content-Type': 'application/json'} if data else {}))
        url = self.base + '/' + path.lstrip('/')
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.read().decode(), response.headers

    def request(self, method: str, path: str, body: Any = None, timeout: float = 10) -> Any:
        text, _ = self._send(method, path, body, timeout)
        return json.loads(text) if text.strip() else {}

    def get(self, path: str) -> Any:
        return self.request('GET', path)

    def reachable(self) -> tuple[bool, str]:
        """Whether this ONOS is fit for NASMA: reachable, its OpenFlow and forwarding apps active, and
        keeping the flows it did not install (``allowExtraneousRules``)."""
        try:
            apps = self.get('/applications').get('applications', [])
            active = {a['name'] for a in apps if a.get('state') == 'ACTIVE'}
            needed = {'org.onosproject.openflow', 'org.onosproject.fwd'}
            if not needed <= active:
                return False, f'apps not active: {sorted(needed - active)} (run scripts/onos start, or activate them)'
            config = self.get(f'/configuration/{FLOW_RULE_MANAGER}').get(FLOW_RULE_MANAGER, {})
            allowed = config.get('allowExtraneousRules')
            if isinstance(allowed, dict):  # some versions give each property as {value, type, ...}
                allowed = allowed.get('value')
            if str(allowed).lower() != 'true':
                return False, (
                    f'{FLOW_RULE_MANAGER} has allowExtraneousRules={allowed}: ONOS would delete injected faults '
                    'and repairs within seconds. Set it to true (scripts/onos start does), e.g. POST '
                    f'{{"allowExtraneousRules": "true"}} to {self.base}/configuration/{FLOW_RULE_MANAGER}'
                )
            return True, f'{len(active)} apps active, allowExtraneousRules on'
        except (urllib.error.URLError, OSError, ValueError, AttributeError) as exc:
            return False, f'not reachable at {self.base}: {exc}'

    def app_id(self, name: str) -> int:
        return int(self.get(f'/applications/{name}')['id'])

    # ---- devices and flows ------------------------------------------------------------------
    def device(self, device: str) -> dict[str, Any]:
        return self.get(f'/devices/{device}')

    def ports(self, device: str) -> list[dict[str, Any]]:
        return self.get(f'/devices/{device}/ports').get('ports', [])

    def port_stats(self, device: str) -> dict[int, dict[str, Any]]:
        """Counters per port number."""
        entries = self.get(f'/statistics/ports/{device}').get('statistics', [])
        return {int(s['port']): s for entry in entries for s in entry.get('ports', [])}

    def set_port(self, device: str, port: int, enabled: bool) -> None:
        """Enable or disable a switch port through OpenFlow."""
        self._send('POST', f'/devices/{device}/portstate/{port}', {'enabled': enabled})

    def flows(self, device: str) -> list[dict[str, Any]]:
        return self.get(f'/flows/{device}').get('flows', [])

    def add_flow(self, device: str, app: str, flow: Flow, table: int | None = None) -> str:
        """Install *flow* on *device* under application *app*, in *table* if given; return ONOS's flow id."""
        _, headers = self._send('POST', f'/flows/{device}?appId={app}', to_onos(device, flow, table))
        return (headers.get('location') or '').rstrip('/').rsplit('/', 1)[-1]

    def delete_flow(self, device: str, flow_id: str) -> None:
        try:
            self._send('DELETE', f'/flows/{device}/{flow_id}')
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise

    def purge(self, device_ids: list[str], macs: set[str]) -> None:
        """Forget our devices and hosts so each episode starts from fresh controller state."""
        for device in device_ids:
            try:
                self.request('DELETE', f'/devices/{device}')
            except urllib.error.HTTPError:
                pass
        try:
            hosts = self.get('/hosts').get('hosts', [])
        except (urllib.error.URLError, OSError):
            return
        for h in hosts:
            if h.get('mac', '').lower() in macs:
                try:
                    self.request('DELETE', f'/hosts/{h["mac"]}/{h.get("vlan", "None")}')
                except urllib.error.HTTPError:
                    pass

    # ---- the view one switch's operator gets --------------------------------------------------
    def view(self, resource: str, device: str, name: str) -> str:
        if resource == 'devices':
            d = self.get(f'/devices/{device}')
            keys = ('id', 'available', 'role', 'mfr', 'sw', 'driver')
            return json.dumps({k: d.get(k) for k in keys}, indent=1)
        if resource == 'ports':
            ports = self.get(f'/devices/{device}/ports').get('ports', [])
            return (
                '\n'.join(
                    f'{name} port {p.get("port")} ({(p.get("annotations") or {}).get("portName")}): '
                    f'enabled={p.get("isEnabled")} speed={p.get("portSpeed")}'
                    for p in ports
                )
                or 'no ports'
            )
        if resource == 'flows':
            lines = []
            for f in self.get(f'/flows/{device}').get('flows', []):
                selector = ', '.join(_item(c) for c in (f.get('selector') or {}).get('criteria', []))
                treatment = ', '.join(_item(i) for i in (f.get('treatment') or {}).get('instructions', []))
                lines.append(
                    f'{name} id={f.get("id")} app={f.get("appId")} priority={f.get("priority")} '
                    f'state={f.get("state")} [{selector}] -> [{treatment or "drop"}] packets={f.get("packets")}'
                )
            return '\n'.join(lines) or 'no flows'
        if resource == 'hosts':
            hosts = [
                h
                for h in self.get('/hosts').get('hosts', [])
                if any(loc.get('elementId') == device for loc in h.get('locations', []))
            ]
            return (
                '\n'.join(
                    f'{h.get("mac")} {h.get("ipAddresses")} at '
                    f'{[(loc.get("elementId"), loc.get("port")) for loc in h.get("locations", [])]}'
                    for h in hosts
                )
                or 'no hosts'
            )
        links = [
            link
            for link in self.get('/links').get('links', [])
            if device in (link['src']['device'], link['dst']['device'])
        ]
        return (
            '\n'.join(
                f'{link["src"]["device"]}/{link["src"]["port"]} -> {link["dst"]["device"]}/{link["dst"]["port"]} '
                f'{link.get("state")}'
                for link in links
            )
            or 'no links'
        )


def _item(c: dict[str, Any]) -> str:
    rest = {k: v for k, v in c.items() if k != 'type'}
    return f'{c.get("type")}:{",".join(str(v) for v in rest.values())}'


# ---- typed flows <-> ONOS flow rules ------------------------------------------------------------
_PROTO = {'tcp': 6, 'udp': 17, 'icmp': 1}


def criteria(match: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    m = dict(match)
    protocol = m.pop('protocol', None)
    if protocol is None and any(k.startswith(('tcp_', 'udp_')) for k in m):
        protocol = 'tcp' if any(k.startswith('tcp_') for k in m) else 'udp'
    if protocol == 'arp':
        out.append({'type': 'ETH_TYPE', 'ethType': '0x806'})
    elif protocol or any(k.startswith('ip_') for k in m):
        out.append({'type': 'ETH_TYPE', 'ethType': '0x800'})
        if protocol in _PROTO:
            out.append({'type': 'IP_PROTO', 'protocol': _PROTO[protocol]})
    for key, value in m.items():
        if key in ('ip_src', 'ip_dst'):
            ip = str(value) if '/' in str(value) else f'{value}/32'
            out.append({'type': 'IPV4_SRC' if key == 'ip_src' else 'IPV4_DST', 'ip': ip})
        elif key in ('tcp_src', 'tcp_dst'):
            out.append({'type': key.upper(), 'tcpPort': int(value)})
        elif key in ('udp_src', 'udp_dst'):
            out.append({'type': key.upper(), 'udpPort': int(value)})
        elif key == 'in_port':
            out.append({'type': 'IN_PORT', 'port': int(value)})
        elif key in ('eth_src', 'eth_dst'):
            out.append({'type': key.upper(), 'mac': str(value)})
        elif key == 'eth_type':
            out.append({'type': 'ETH_TYPE', 'ethType': str(value)})
        elif key == 'ip_proto':
            out.append({'type': 'IP_PROTO', 'protocol': int(value)})
        elif key == 'ip_dscp':
            out.append({'type': 'IP_DSCP', 'ipDscp': int(value)})
    return out


def instructions(actions: list[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for action in actions:
        name, _, arg = action.partition(':')
        if name == 'drop':
            return []
        if name == 'output':
            out.append({'type': 'OUTPUT', 'port': arg})
        elif name in ('normal', 'flood', 'controller'):
            out.append({'type': 'OUTPUT', 'port': name.upper()})
        elif name == 'set_dscp':
            out.append({'type': 'L3MODIFICATION', 'subtype': 'IP_DSCP', 'ipDscp': int(arg)})
    return out


def to_onos(device: str, flow: Flow, table: int | None = None) -> dict[str, Any]:
    """ONOS's flow rule for *flow*. Without *table* ONOS puts it in table 0, which some switches refuse."""
    return {
        'priority': flow.priority,
        'timeout': flow.idle_timeout or 0,
        'isPermanent': not flow.idle_timeout,
        'deviceId': device,
        'treatment': {'instructions': instructions(flow.actions)},
        'selector': {'criteria': criteria(flow.match)},
    } | ({'tableId': table} if table is not None else {})


def _eth_type(value: Any) -> int | None:
    try:
        return value if isinstance(value, int) else int(str(value), 16)
    except ValueError:
        return None


def from_onos(rule: dict[str, Any]) -> Flow:
    match: dict[str, Any] = {}
    names = {6: 'tcp', 17: 'udp', 1: 'icmp'}
    for c in (rule.get('selector') or {}).get('criteria', []):
        t = c.get('type')
        if t == 'ETH_TYPE':  # IPv4 and ARP by name, any other (LLDP, BDDP, IPv6) as its number
            eth_type = _eth_type(c.get('ethType'))
            if eth_type == 0x806:
                match['protocol'] = 'arp'
            elif eth_type == 0x800:
                match.setdefault('protocol', 'ip')
            else:
                match['eth_type'] = str(c.get('ethType')).lower() if eth_type is None else f'0x{eth_type:x}'
        elif t == 'IP_PROTO':
            match['protocol'] = names.get(int(c.get('protocol', 0)), 'ip')
        elif t in ('IPV4_SRC', 'IPV4_DST'):
            match['ip_src' if t == 'IPV4_SRC' else 'ip_dst'] = str(c.get('ip', '')).removesuffix('/32')
        elif t in ('TCP_SRC', 'TCP_DST'):
            match[t.lower()] = int(c.get('tcpPort', 0))
        elif t in ('UDP_SRC', 'UDP_DST'):
            match[t.lower()] = int(c.get('udpPort', 0))
        elif t == 'IN_PORT':
            match['in_port'] = int(c.get('port', 0))
        elif t in ('ETH_SRC', 'ETH_DST'):
            match[t.lower()] = c.get('mac')
        elif t == 'IP_DSCP':
            match['ip_dscp'] = int(c.get('ipDscp', 0))
        else:
            match[t.lower()] = next((v for k, v in c.items() if k != 'type'), None)
    actions = []
    for i in (rule.get('treatment') or {}).get('instructions', []):
        if i.get('type') == 'OUTPUT':
            port = str(i.get('port'))
            actions.append(port.lower() if port in ('NORMAL', 'FLOOD', 'CONTROLLER') else f'output:{port}')
        elif i.get('type') == 'L3MODIFICATION' and i.get('subtype') == 'IP_DSCP':
            actions.append(f'set_dscp:{i.get("ipDscp")}')
        elif i.get('type') == 'NOACTION':  # how some hardware switches report a drop
            continue
        else:
            actions.append(str(i.get('type', '')).lower())
    return Flow.model_construct(
        priority=int(rule.get('priority', 0)),
        match=match,
        actions=actions or ['drop'],
        cookie=f'onos:{rule.get("id")}',
        idle_timeout=None,
        packets=rule.get('packets'),
    )
