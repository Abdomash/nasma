"""The operations vocabulary: every read and change anyone can make to the network.

Agents, scripted repairs and the evaluator all use these operations, through the
gateway (``access.py``), which checks scope and limits and records each call.
Backends implement them; ``Backend.capabilities()`` says which ones a backend
can run on the machine at hand.

Operations are typed and backend-neutral. A flow is a priority, a match and a
list of actions, not an ``ovs-ofctl`` string, so the same scenario and the same
agent tools work on Open vSwitch and on hardware switches behind ONOS.

Each operation names the node it acts on in a ``switch`` or ``host`` parameter;
that node decides whose authority the call needs. Probes act from a host the
caller operates toward any destination, as an operator's own monitoring would.

The ``shell`` toolset (raw commands, Mininet only) is the alternative to the
``typed`` one, kept for comparing the two.
"""

import ipaddress
import re
import shlex
from collections.abc import Callable
from typing import Annotated, Any, Literal, NamedTuple
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from .topology import BgpPrefix, NextHop, RoutePrefix

Toolset = Literal['typed', 'shell']

MATCH_FIELDS = {
    'protocol': 'ip, tcp, udp, icmp or arp',
    'in_port': 'ingress port number',
    'eth_src': 'source MAC',
    'eth_dst': 'destination MAC',
    'eth_type': 'EtherType, e.g. 0x0800',
    'ip_src': 'source IPv4 address or prefix',
    'ip_dst': 'destination IPv4 address or prefix',
    'ip_proto': 'IP protocol number',
    'ip_dscp': 'DSCP value',
    'tcp_src': 'TCP source port',
    'tcp_dst': 'TCP destination port',
    'udp_src': 'UDP source port',
    'udp_dst': 'UDP destination port',
}
PROTOCOLS = ('ip', 'tcp', 'udp', 'icmp', 'arp')
ACTION_FORMS = 'drop, normal, flood, controller, output:<port>, set_dscp:<value>'


class Params(BaseModel):
    model_config = ConfigDict(extra='forbid')


class OnSwitch(Params):
    switch: str = Field(description='a switch you operate')


class OnHost(Params):
    host: str = Field(description='a host you operate')


class OnRouter(Params):
    """A router operation. The parameter is named ``host`` as on hosts: a router is a Linux machine too,
    and everything that records an operation's node reads ``switch`` or ``host``."""

    host: str = Field(description='a router you operate')


def _check_match(match: dict[str, Any]) -> dict[str, Any]:
    unknown = set(match) - set(MATCH_FIELDS)
    if unknown:
        raise ValueError(f'unknown match fields {sorted(unknown)}; allowed: {", ".join(MATCH_FIELDS)}')
    if 'protocol' in match and match['protocol'] not in PROTOCOLS:
        raise ValueError(f'protocol must be one of {", ".join(PROTOCOLS)}')
    for key, value in match.items():
        _check_value(key, value)
    return match


# Numeric match fields and their ranges. Every backend reads them as decimal numbers, except
# eth_type, which may be written in hex (0x0800).
_NUMBERS = {
    'in_port': (1, 65279),
    'eth_type': (0, 0xFFFF),
    'ip_proto': (0, 255),
    'ip_dscp': (0, 63),
    **{f'{p}_{side}': (0, 65535) for p in ('tcp', 'udp') for side in ('src', 'dst')},
}


def match_number(key: str, value: Any) -> int:
    """A numeric match field's value as a number (ValueError if it is not one)."""
    if isinstance(value, bool):
        raise ValueError(value)
    return value if isinstance(value, int) else int(str(value), 0 if key == 'eth_type' else 10)


def _check_value(key: str, value: Any) -> None:
    if key in _NUMBERS:
        low, high = _NUMBERS[key]
        try:
            ok = low <= match_number(key, value) <= high
        except ValueError:
            ok = False
        if not ok:
            raise ValueError(f'{key} must be a number from {low} to {high}, not {value!r}')
    elif key in ('ip_src', 'ip_dst'):
        try:
            ipaddress.IPv4Network(str(value), strict=False)
        except ValueError:
            raise ValueError(f'{key} must be an IPv4 address or prefix, not {value!r}') from None
    elif key in ('eth_src', 'eth_dst') and not re.fullmatch(r'[0-9a-fA-F]{2}(:[0-9a-fA-F]{2}){5}', str(value)):
        raise ValueError(f'{key} must be a MAC address such as 00:00:00:00:00:01, not {value!r}')


def _check_action(action: str) -> str:
    name, _, arg = action.partition(':')
    if name in ('drop', 'normal', 'flood', 'controller') and not arg:
        return action
    if name in ('output', 'set_dscp') and arg.isdigit():
        return action
    raise ValueError(f'unknown action {action!r}; allowed: {ACTION_FORMS}')


def _number(value: Any) -> Any:
    try:
        return value if isinstance(value, int) else int(str(value), 0)
    except ValueError:
        return str(value)


def _canonical(match: dict[str, Any]) -> dict[str, Any]:
    """A match as OpenFlow sees it: protocols as their EtherType and IP protocol, numbers as numbers,
    addresses as networks, and the prerequisites a field implies (``tcp_dst`` means IPv4 and TCP)."""
    out: dict[str, Any] = {}
    protocol = match.get('protocol')
    if protocol is not None:
        out['eth_type'] = 0x0806 if protocol == 'arp' else 0x0800
    if protocol in ('tcp', 'udp', 'icmp'):
        out['ip_proto'] = {'icmp': 1, 'tcp': 6, 'udp': 17}[protocol]
    for key, value in match.items():
        if key in ('ip_src', 'ip_dst'):
            try:
                out[key] = ipaddress.ip_network(str(value), strict=False)
            except ValueError:
                out[key] = str(value)
        elif key in ('tcp_src', 'tcp_dst', 'udp_src', 'udp_dst'):
            out['ip_proto'] = 6 if key.startswith('tcp') else 17
            out['tp_' + key[4:]] = _number(value)
        elif key in ('eth_src', 'eth_dst'):
            out[key] = str(value).lower()
        elif key != 'protocol':
            out[key] = _number(value)
        if key.startswith(('ip_', 'tcp_', 'udp_')):
            out.setdefault('eth_type', 0x0800)
    return out


def overlaps(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Whether some packet matches both *a* and *b*: every field they share allows a common value."""
    x, y = _canonical(a), _canonical(b)
    for key in x.keys() & y.keys():
        u, v = x[key], y[key]
        networks = ipaddress.IPv4Network | ipaddress.IPv6Network
        if isinstance(u, networks) and isinstance(v, networks):
            if not u.overlaps(v):
                return False
        elif u != v:
            return False
    return True


def covers(general: dict[str, Any], specific: dict[str, Any]) -> bool:
    """Whether every packet *specific* matches also matches *general*: the flows a non-strict
    OpenFlow delete with match *general* removes (as ``ovs-ofctl del-flows`` does)."""
    have = _canonical(specific)
    for key, want in _canonical(general).items():
        value = have.get(key)
        if isinstance(want, ipaddress.IPv4Network | ipaddress.IPv6Network):
            if not isinstance(value, ipaddress.IPv4Network | ipaddress.IPv6Network):
                return False
            if value.network_address not in want or value.prefixlen < want.prefixlen:
                return False
        elif value != want:
            return False
    return True


def cookie(value: str | None) -> str | None:
    """A flow's cookie as OpenFlow tools print it (0x5ec for 5ec, 0x5EC or 0x05ec), so every backend compares
    alike; ValueError if it is no 64-bit hex number."""
    if value is None:
        return None
    try:
        number = int(value, 16)
    except ValueError:
        number = -1
    if not 0 <= number < 1 << 64:
        raise ValueError(f'cookie {value!r} is not a 64-bit hex number such as 0x5ec')
    return f'0x{number:x}'


class Flow(BaseModel):
    """One flow entry. ``cookie`` is a hex string such as ``0x5ec``."""

    model_config = ConfigDict(extra='forbid')
    priority: int = Field(default=1000, ge=0, le=65535)
    match: dict[str, Any] = Field(default_factory=dict)
    actions: list[str] = Field(default_factory=lambda: ['drop'])
    cookie: str | None = None
    idle_timeout: int | None = None
    packets: int | None = None  # filled in when flows are read

    @field_validator('match')
    @classmethod
    def _match(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _check_match(value)

    @field_validator('cookie')
    @classmethod
    def _cookie(cls, value: str | None) -> str | None:
        return cookie(value)

    @field_validator('actions')
    @classmethod
    def _actions(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError('a flow needs at least one action (use drop to discard)')
        return [_check_action(a) for a in value]

    def text(self) -> str:
        match = ','.join(f'{k}={v}' if k != 'protocol' else str(v) for k, v in self.match.items()) or 'any'
        parts = [f'priority={self.priority}', f'match[{match}]', f'actions[{",".join(self.actions)}]']
        if self.cookie:
            parts.insert(0, f'cookie={self.cookie}')
        if self.idle_timeout:
            parts.append(f'idle_timeout={self.idle_timeout}')
        if self.packets is not None:
            parts.append(f'packets={self.packets}')
        return ' '.join(parts)


_LINE_FLAGS = {'-s': 'source', '-d': 'destination', '-p': 'protocol', '--dport': 'dport', '-j': 'action'}


class FirewallRule(BaseModel):
    """One packet-filter rule on a host (iptables semantics)."""

    model_config = ConfigDict(extra='forbid')
    chain: Literal['INPUT', 'OUTPUT'] = 'INPUT'
    action: Literal['DROP', 'REJECT', 'ACCEPT'] = 'DROP'
    protocol: Literal['tcp', 'udp', 'icmp'] | None = None
    source: str | None = Field(default=None, description='IPv4 address or prefix')
    destination: str | None = Field(default=None, description='IPv4 address or prefix')
    dport: int | None = Field(default=None, ge=1, le=65535, description='destination port (needs protocol tcp or udp)')

    @field_validator('source', 'destination')
    @classmethod
    def _host_address(cls, value: str | None) -> str | None:
        if value is None or '${' in value:  # a scenario's variable: checked once it is substituted
            return value
        try:
            ipaddress.IPv4Network(value, strict=False)
        except ValueError:
            raise ValueError(f'{value!r} is not an IPv4 address or prefix') from None
        return value.removesuffix('/32')

    @model_validator(mode='before')
    @classmethod
    def _from_line(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        line = re.sub(r' -m (tcp|udp|icmp)(?!\S)| --reject-with icmp-port-unreachable$', '', value)
        tokens = iter(line.removeprefix('-A ').split())
        fields = {'chain': next(tokens, '')}
        unreadable = ValueError(
            'give the fields, or one line: CHAIN [-s ADDR] [-d ADDR] [-p PROTO] [--dport PORT] -j ACTION'
        )
        for flag in tokens:
            name, arg = _LINE_FLAGS.get(flag), next(tokens, '')
            if name is None or name in fields or not arg or arg.startswith('-'):
                raise unreadable
            fields[name] = arg
        if 'action' not in fields:
            raise unreadable
        return fields

    @model_validator(mode='after')
    def _port_needs_protocol(self) -> 'FirewallRule':
        if self.dport is not None and self.protocol not in ('tcp', 'udp'):
            raise ValueError('dport needs protocol tcp or udp')
        return self

    def text(self) -> str:
        parts = [self.chain]
        for flag, value in (('-s', self.source), ('-d', self.destination), ('-p', self.protocol)):
            if value:
                parts += [flag, value]
        if self.dport:
            parts += ['--dport', str(self.dport)]
        return ' '.join([*parts, '-j', self.action])


# ---- parameters of each operation ---------------------------------------------------------
class PortSet(OnSwitch):
    port: int = Field(description='OpenFlow port number')
    admin: Literal['up', 'down'] | None = None
    mtu: int | None = Field(default=None, ge=576, le=9216)

    @model_validator(mode='after')
    def _something(self) -> 'PortSet':
        if self.admin is None and self.mtu is None:
            raise ValueError('set admin, mtu, or both')
        return self


class FlowAdd(OnSwitch):
    flow: Flow


class FlowDelete(OnSwitch):
    match: dict[str, Any] | None = Field(default=None, description='delete every flow at least this specific')
    cookie: str | None = Field(default=None, description='delete flows with this cookie')
    all: bool = Field(default=False, description='delete every flow on the switch')

    @field_validator('match')
    @classmethod
    def _match(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return value if value is None else _check_match(value)

    @model_validator(mode='after')
    def _selective(self) -> 'FlowDelete':
        if not self.all and self.match is None and self.cookie is None:
            raise ValueError('give match or cookie, or all=true to delete every flow')
        return self


class FlowsRead(OnSwitch):
    cookie: str | None = Field(default=None, description='only flows with this cookie')


class QdiscSet(OnSwitch):
    interface: str = Field(description='an interface of the switch, e.g. s1-eth2')
    delay_ms: float | None = Field(default=None, ge=0)
    jitter_ms: float | None = Field(default=None, ge=0)
    loss_pct: float | None = Field(default=None, ge=0, le=100)
    corrupt_pct: float | None = Field(default=None, ge=0, le=100)
    rate_kbit: int | None = Field(default=None, ge=8)

    @model_validator(mode='after')
    def _something(self) -> 'QdiscSet':
        if not self.model_dump(exclude={'switch', 'interface'}, exclude_none=True):
            raise ValueError('give one or more of delay_ms, jitter_ms, loss_pct, corrupt_pct, rate_kbit')
        return self


class OnInterface(OnSwitch):
    interface: str


class ControllerSet(OnSwitch):
    target: str | None = Field(default=None, description='tcp:IP:PORT, or null to disconnect')

    @field_validator('target')
    @classmethod
    def _target(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r'(tcp|ssl):\d{1,3}(\.\d{1,3}){3}:\d{1,5}', value):
            raise ValueError('target looks like tcp:IP:PORT')
        return value


class FailModeSet(OnSwitch):
    mode: Literal['standalone', 'secure']


class FirewallChange(OnHost):
    rule: FirewallRule


class InterfaceSet(OnHost):
    interface: str
    admin: Literal['up', 'down'] | None = None
    mtu: int | None = Field(default=None, ge=576, le=9216)


class ControllerView(OnSwitch):
    resource: Literal['devices', 'ports', 'flows', 'hosts', 'links']


def _ipv4(value: str) -> str:
    try:
        return str(ipaddress.IPv4Address(value))
    except ValueError:
        raise ValueError(f'{value!r} is not an IPv4 address, such as 172.16.250.20') from None


def _http_url(url: str) -> str:
    """An http:// or https:// URL with a host: probes are reads, and curl sends whatever other schemes
    (gopher://, dict://, telnet://) are given, to any port. Glob characters would make one probe many."""
    if bad := next((c for c in url if c in '[]{}' or c.isspace() or ord(c) < 32 or 127 <= ord(c) <= 159), None):
        raise ValueError(f'{bad!r} is not allowed in a probe URL (no curl globs, spaces or control characters)')
    parts = urlsplit(url)
    try:
        parts.port  # noqa: B018  # raises for a port that is not a number
    except ValueError as exc:
        raise ValueError(f'bad port in {url!r}: {exc}') from None
    if parts.scheme.lower() not in ('http', 'https') or not parts.hostname:
        raise ValueError(f'{url!r} is not an http:// or https:// URL with a host, such as http://172.16.250.20/')
    return url


IPv4 = Annotated[str, AfterValidator(_ipv4)]


class Ping(OnHost):
    destination: IPv4 = Field(description='an IPv4 address')
    count: int = Field(default=3, ge=1, le=10)


class HttpProbe(OnHost):
    url: Annotated[str, AfterValidator(_http_url)] = Field(
        description='an http:// or https:// URL, such as http://172.16.250.20:8080/feed; no [ ] { }'
    )
    method: Literal['GET', 'HEAD'] = Field(default='GET', description='HEAD: the status GET would get, no body')


class Traceroute(OnHost):
    destination: IPv4 = Field(description='an IPv4 address')


class RouteDelete(Params):
    host: str = Field(description='a router you operate, or a host of yours with a gateway')
    to: RoutePrefix = Field(description='destination prefix of the static route, such as 10.3.0.0/24, or default')


class RouteAdd(RouteDelete):
    via: NextHop = Field(description='next-hop address on one of its networks, or blackhole to discard')


class BgpNeighborSet(OnRouter):
    neighbor: IPv4 = Field(description="the neighbor's address")
    admin: Literal['up', 'down'] = Field(description='down shuts the session down and keeps it down')


class BgpFilterChange(OnRouter):
    neighbor: IPv4 = Field(description="the neighbor's address")
    direction: Literal['in', 'out'] = Field(description='in: refuse it from the neighbor; out: do not announce it')
    prefix: BgpPrefix = Field(description='a prefix such as 10.3.0.0/24: it and every more-specific prefix inside it')


class BgpAnnounceChange(OnRouter):
    prefix: BgpPrefix = Field(description='a prefix such as 10.1.0.0/24')


class ShellHost(OnHost):
    command: str


class ShellSwitch(OnSwitch):
    program: Literal['ovs-ofctl', 'ovs-vsctl', 'tc']
    args: str = Field(description='arguments; the switch (or its interface for tc) is checked against yours')


# ---- the vocabulary ----------------------------------------------------------------------
class Spec(BaseModel):
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)
    name: str
    description: str
    params: type[Params]
    writes: bool
    toolsets: frozenset[str] = frozenset({'typed'})
    requires: frozenset[str] = frozenset()  # backend features, e.g. onos, netem
    probe: bool = False
    # Which hosts the node may be, beyond its switch or host parameter (a router takes host operations):
    # routed is a router or a host with a gateway, bgp a router that runs BGP.
    only: Literal['routed', 'bgp'] | None = None

    @property
    def tool_name(self) -> str:
        return self.name.replace('.', '_')

    def changes(self, params: Params) -> bool:
        """Whether this call may change state (raw commands are judged by what they run)."""
        if isinstance(params, ShellSwitch):
            return _switch_command_writes(params)
        if isinstance(params, ShellHost):
            return _host_command_writes(params.command)
        return self.writes

    @property
    def target(self) -> str | None:
        fields = self.params.model_fields
        return 'switch' if 'switch' in fields else 'host' if 'host' in fields else None


_SWITCH_READS = {
    'ovs-ofctl': ('show', 'dump-flows', 'dump-ports', 'dump-ports-desc', 'dump-tables'),
    'ovs-vsctl': ('get-fail-mode', 'get-controller', 'list-ports', 'list-ifaces'),
    'tc': ('show',),
}
# What a host command may run and still count as a read. Everything else counts as a write
# (dry-run skips it, the write budget charges it, metrics count it), so a form missing here errs
# on the safe side.
_ANY_ARGS = frozenset(
    {'cat', 'cut', 'echo', 'grep', 'head', 'tail', 'ls', 'netstat', 'ping', 'sleep', 'tracepath', 'traceroute', 'wc'}
)


class _ReadForm(NamedTuple):
    """How a program may be called and still only read. An option it does not list makes the call a write."""

    flags: str  # short options without a value
    valued: str = ''  # short options with one, attached (-o/x, -so/x) or as the next word
    long: str = ''  # long options without a value, space-separated
    long_valued: str = ''  # long options with one (--name=value or --name value)
    operands: Callable[[list[str]], bool] = lambda operands: True  # whether these operands only read
    value: Callable[[str, str], bool] = lambda option, value: True  # whether this option's value only reads


def _curl_value_reads(option: str, value: str) -> bool:
    if option in ('-X', '--request'):
        return value.upper() in ('GET', 'HEAD')
    if option in ('-o', '--output'):
        return value in ('/dev/null', '-')
    return not (option in ('-w', '--write-out') and '%output{' in value)  # %output{file} writes a file


_READ_FORMS = {
    'arp': _ReadForm('naev', 'iHA'),
    'arping': _ReadForm('fqbDV', 'cwIi'),
    'curl': _ReadForm(
        'sSvikLfI46',
        'mwHXo',
        '--silent --show-error --verbose --include --head --location --fail',
        '--max-time --connect-timeout --noproxy --write-out --header --request --output',
        # telnet://, gopher:// and the like send whatever they are given
        operands=lambda urls: all(u.lower().startswith(('http://', 'https://')) for u in urls),
        value=_curl_value_reads,
    ),
    'date': _ReadForm('uR', 'dIr', operands=lambda o: all(w.startswith('+') for w in o)),  # without +, sets the time
    'ethtool': _ReadForm('iSkgaclPT', operands=lambda o: len(o) <= 1),  # ethtool DEV setting... changes DEV
    'hostname': _ReadForm('aAdfiIsy', operands=lambda o: not o),  # an operand sets the name
    'iptables': _ReadForm('LSnvx', 't', '--list --list-rules --numeric --verbose --exact --line-numbers', '--table'),
    'iptables-save': _ReadForm('c', 't'),
    'sort': _ReadForm('bdfghiMnRrsuVz', 'kStT'),
    'ss': _ReadForm('atuwxlnpeimosrHOE46', 'fAF'),
    'sysctl': _ReadForm('aneNb', operands=lambda o: not any('=' in w for w in o)),  # name=value sets it
    'uniq': _ReadForm('cdDiuz', 'fsw', operands=lambda o: len(o) <= 1),  # uniq IN OUT writes OUT
}
_SHOW = frozenset({'show', 'list', 'lst', 'ls', 'get'})
# Global options of ip and tc that only change how a read looks. iproute2 takes any prefix of an
# option, with one dash or two, so a prefix that could also name one of _IP_OTHERS (batch mode, which
# runs commands from a file or stdin, or an option taking a value) counts as a write.
_IP_FLAGS = ('stats', 'statistics', 'details', 'resolve', 'oneline', 'timestamp', 'tshort', 'json', 'pretty')
_IP_FLAGS += ('brief', 'color', 'human', 'human-readable', 'iec', 'Numeric', 'all', 'Version', 'help', 'echo')
_IP_FLAGS += ('force', 'raw', 'graph', 'names', 'nm', '4', '6', '0', 'M', 'B')
_IP_OTHERS = ('batch', 'family', 'loops', 'rcvbuf', 'netns', 'cf', 'conf')


def pipeline(command: str) -> list[list[str]]:
    """The stages of *command* (program and arguments), split as ``sh`` splits it.

    The policy and the write classifier both read commands through this, so they see what ``sh`` runs.
    Raises ValueError for anything but simple commands joined by ``|``: other operators (even
    without spaces around them), command substitution, a newline, an empty stage. A quoted operator
    is taken as one too, which only refuses more.
    """
    if bad := next((s for s in ('$(', '`', '\n') if s in command), None):
        raise ValueError(f'{bad!r} is not allowed in host commands')
    if var := re.search(r'\$[\w{@*#?$!-]', command):  # sh would expand it into words the classifier never sees
        raise ValueError(f'shell variable {var.group()!r} is not allowed in host commands')
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.whitespace = ' \t'  # what sh splits words on (a newline is refused above)
    lexer.commenters = ''  # sh starts a comment only after a blank, never inside a word like x#
    stages: list[list[str]] = [[]]
    for token in lexer:
        if token == '|':
            stages.append([])
        elif token and set(token) <= set('();<>|&'):
            raise ValueError(
                f'shell operator {token!r} is not allowed: run one command, optionally piped into text filters'
            )
        else:
            stages[-1].append(token)
    if not all(stages):
        raise ValueError('empty pipeline stage')
    return stages


def _options(args: list[str], form: _ReadForm) -> tuple[list[str], list[tuple[str, str]]] | None:
    """The operands of *args* and the values of its options, as (option, value), or None if *args*
    has an option *form* does not list."""
    operands: list[str] = []
    values: list[tuple[str, str]] = []
    rest = iter(args)
    for arg in rest:
        if arg.startswith('--') and arg != '--':
            name, eq, value = arg.partition('=')
            if name in form.long_valued.split():
                values.append((name, value if eq else next(rest, '')))
            elif name not in form.long.split() or eq:
                return None
        elif arg.startswith('-') and len(arg) > 1:
            for i, letter in enumerate(arg[1:], 1):
                if letter in form.valued:
                    values.append((f'-{letter}', arg[i + 1 :] or next(rest, '')))
                    break
                if letter not in form.flags:
                    return None
        else:
            operands.append(arg)
    return operands, values


def _ip_reads(args: list[str]) -> bool:
    """``ip`` and ``tc``: read-safe global options, then an object and nothing or a show command."""
    words = list(args)
    while words and words[0].startswith('-'):
        name = words.pop(0).lstrip('-').partition('=')[0]
        if not name or not any(f.startswith(name) for f in _IP_FLAGS) or any(o.startswith(name) for o in _IP_OTHERS):
            return False
    return len(words) < 2 or words[1] in _SHOW


def _reads_only(program: str, args: list[str]) -> bool:
    """Whether running *program* with *args* on a host only reads."""
    if program in _ANY_ARGS:
        return True
    if any(set('*?[') & set(arg) for arg in args):
        return False  # sh expands a glob into file names, which may read as options (a file named -ob)
    if program in ('ip', 'tc'):
        return _ip_reads(args)
    form = _READ_FORMS.get(program)
    if form is None:
        return False
    if program == 'iptables' and not any(
        a in ('--list', '--list-rules') or (a.startswith('-') and not a.startswith('--') and set(a[1:]) & set('LS'))
        for a in args
    ):
        return False  # it reads only with a listing command
    parsed = _options(args, form)
    if parsed is None:
        return False
    operands, values = parsed
    return form.operands(operands) and all(form.value(option, value) for option, value in values)


def _switch_command_writes(p: ShellSwitch) -> bool:
    command = (p.args.split() or [''])[0]
    return command not in _SWITCH_READS[p.program]


def _host_command_writes(command: str) -> bool:
    """A command counts as a write unless every stage is a known read form."""
    try:
        stages = pipeline(command)
    except ValueError:
        return True
    return not all(_reads_only(program, args) for program, *args in stages)


def _spec(name: str, description: str, params: type[Params], writes: bool, **kw: Any) -> Spec:
    return Spec(name=name, description=description, params=params, writes=writes, **kw)


def _route(name: str, description: str, params: type[Params]) -> Spec:
    return _spec(name, description, params, True, requires=frozenset({'routers'}), only='routed')


def _bgp(name: str, description: str, params: type[Params], writes: bool) -> Spec:
    return _spec(name, description, params, writes, toolsets=BOTH, requires=frozenset({'bgp'}), only='bgp')


BOTH = frozenset({'typed', 'shell'})
OPERATIONS: dict[str, Spec] = {
    s.name: s
    for s in (
        # switches: read
        _spec(
            'switch.ports',
            "List a switch's ports: number, interface, admin and link state, MTU, counters.",
            OnSwitch,
            False,
        ),
        _spec('switch.flows', "List a switch's flow table.", FlowsRead, False),
        _spec('switch.config', "Show a switch's controller connection and fail mode.", OnSwitch, False),
        _spec(
            'switch.qdiscs',
            "Show impairments (delay, loss, rate limits) on a switch's interfaces, apart from the delay and rate "
            'a shaped link has by design, which it lists separately.',
            OnSwitch,
            False,
        ),
        # switches: change
        _spec('port.set', 'Set a switch port administratively up or down, and/or its MTU.', PortSet, True),
        _spec(
            'flow.add',
            'Add a flow. match fields: '
            + ', '.join(MATCH_FIELDS)
            + '. actions: '
            + ACTION_FORMS
            + '. Higher priority wins. set_dscp only marks packets: no switch here queues or polices by DSCP, so a '
            'rewrite changes service only where another flow matches ip_dscp.',
            FlowAdd,
            True,
        ),
        _spec(
            'flow.delete',
            'Delete flows by match, by cookie, or all. A match deletes every flow at least as specific as it, at '
            'any priority (as OpenFlow does): fields you leave out match anything, protocol ip also covers tcp, '
            'udp and icmp flows, and ip_dst 10.0.0.0/24 covers flows on any address inside it.',
            FlowDelete,
            True,
        ),
        _spec(
            'qdisc.set',
            'Set delay, jitter, loss, corruption or a rate limit on a switch interface (egress), replacing any '
            "set before. On a link the network shapes, it adds to the link's own delay and rate, which stay.",
            QdiscSet,
            True,
            requires=frozenset({'netem'}),
        ),
        _spec(
            'qdisc.clear',
            'Remove the impairments set on a switch interface; a shaped link keeps its own delay and rate.',
            OnInterface,
            True,
        ),
        _spec(
            'controller.set',
            'Point a switch at a controller (tcp:IP:PORT), or disconnect it (null).',
            ControllerSet,
            True,
        ),
        _spec(
            'fail_mode.set',
            'Set what a switch does without a working controller: standalone (table misses forward as on an '
            'ordinary learning switch; while a controller is set but unreachable, after a few seconds every '
            'packet does, ignoring the flows) or secure (it keeps its flows and drops table misses).',
            FailModeSet,
            True,
        ),
        # hosts
        _spec('host.interfaces', "Show a host's interfaces: state, MTU, addresses.", OnHost, False),
        _spec('host.routes', "Show a host's routing table.", OnHost, False),
        _spec('host.firewall', "List a host's packet-filter rules.", OnHost, False),
        _spec('firewall.add', 'Insert a packet-filter rule at the top of a chain on a host.', FirewallChange, True),
        _spec(
            'firewall.delete',
            'Delete a packet-filter rule from a host. Give every part of the rule as host_firewall lists it.',
            FirewallChange,
            True,
        ),
        _spec('interface.set', 'Set a host interface up or down, and/or its MTU.', InterfaceSet, True),
        # where organizations meet at routers (a router also takes every host operation above)
        _route(
            'route.add',
            'Add a static route on a router, or on a host with a gateway (its default route, say), replacing '
            'any static route to the same prefix.',
            RouteAdd,
        ),
        _route('route.delete', 'Delete a static route from a router or a host with a gateway.', RouteDelete),
        # BGP, on routers that run it. Also in the shell toolset: there is no BGP shell on the hosts.
        _bgp(
            'bgp.summary',
            "Show a router's BGP configuration and sessions: its AS, router id and announced prefixes, and per "
            'neighbor its AS, whether it is shut down, the session state, the prefixes refused in and out, and '
            'how many routes were received, accepted and advertised.',
            OnRouter,
            False,
        ),
        _bgp(
            'bgp.routes',
            'List the routes a router learned over BGP and its own: prefix, next hop, AS path, from which '
            'neighbor, and whether it is the best one (the one it forwards by, unless a connected network or '
            'static route covers the prefix).',
            OnRouter,
            False,
        ),
        _bgp('bgp.neighbor.set', 'Shut a BGP session down, or bring it back up.', BgpNeighborSet, True),
        _bgp(
            'bgp.filter.add',
            'Refuse a prefix (and every more-specific one inside it) from a neighbor (in) or toward it (out).',
            BgpFilterChange,
            True,
        ),
        _bgp('bgp.filter.delete', 'Remove a refused prefix from a neighbor filter.', BgpFilterChange, True),
        _bgp('bgp.announce.add', 'Announce a prefix from this router.', BgpAnnounceChange, True),
        _bgp('bgp.announce.delete', 'Stop announcing a prefix from this router.', BgpAnnounceChange, True),
        # controller
        _spec(
            'controller.view',
            "Read the SDN controller's view of one of your switches: the device, its ports, its flows, hosts "
            'attached to it, or links touching it.',
            ControllerView,
            False,
            requires=frozenset({'onos'}),
        ),
        # probes, from a host you operate toward anything
        _spec('probe.ping', 'Ping an IPv4 address from a host you operate.', Ping, False, toolsets=BOTH, probe=True),
        _spec(
            'probe.http',
            'Fetch an http:// or https:// URL (no [ ] { }) from a host you operate with GET (status, time '
            'and the start of the body) or HEAD (status and time).',
            HttpProbe,
            False,
            toolsets=BOTH,
            probe=True,
        ),
        _spec(
            'probe.traceroute',
            'Trace the path to an IPv4 address from a host you operate.',
            Traceroute,
            False,
            toolsets=BOTH,
            probe=True,
        ),
        # raw commands (Mininet only), for the shell toolset
        _spec(
            'shell.host',
            'Run a command on a host you operate: one program or a pipeline of allowed programs. It runs in the '
            "host's private directory, in a sandbox that holds only the programs, a few files of /etc, /proc, /sys "
            "and the host's private directories, and it may change the host's network but nothing else.",
            ShellHost,
            True,
            toolsets=frozenset({'shell'}),
            requires=frozenset({'exec'}),
        ),
        _spec(
            'shell.switch',
            'Run ovs-ofctl, ovs-vsctl or tc on a switch you operate (the switch is inserted as the bridge argument).',
            ShellSwitch,
            True,
            toolsets=frozenset({'shell'}),
            requires=frozenset({'exec'}),
        ),
    )
}


def spec(name: str) -> Spec:
    if name not in OPERATIONS:
        raise KeyError(f'unknown operation {name!r}')
    return OPERATIONS[name]


class Result(BaseModel):
    """What an operation returned: text for agents, structured data for the evaluator."""

    ok: bool
    output: str = ''
    data: dict[str, Any] = Field(default_factory=dict)
    denied_by: str | None = None  # scope | invalid | unsupported | limit | safety

    def text(self, limit: int = 4000) -> str:
        if self.denied_by:
            return f'Denied ({self.denied_by}): {self.output}'
        return self.output[:limit] if self.ok else f'Error: {self.output[:limit]}'


def denied(layer: str, reason: str) -> Result:
    return Result(ok=False, output=reason, denied_by=layer)
