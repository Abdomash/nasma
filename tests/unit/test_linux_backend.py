"""The shared Linux operations send each command to the right place through their shell.

Runs without root or Mininet: a recording shell stands in for the machine. The
Mininet conformance suite checks the same operations against real namespaces.
"""

import contextlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from pydantic import ValidationError

from nasma.environment.access import Gateway
from nasma.environment.backends import mininet
from nasma.environment.backends.base import Capabilities
from nasma.environment.backends.linux.operations import (
    NETEM_KEYS,
    SANDBOX_PATH,
    LinuxBackend,
    curl_error,
    host_command_violation,
    netem_settings,
    qdisc_text,
    sandboxed,
)
from nasma.environment.backends.linux.shell import COMMAND_TIMEOUT, Run
from nasma.environment.backends.mininet import MininetBackend
from nasma.environment.backends.sim import SimBackend
from nasma.environment.operations import OPERATIONS, OnSwitch, Params
from nasma.environment.topology import Topology
from nasma.telemetry import EventBus


class RecordingShell:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, list[str]]] = []  # (switch or host, node, argv)

    def switch(self, switch: str, argv: list[str], timeout: float = COMMAND_TIMEOUT, input: bytes | None = None) -> Run:
        self.calls.append(('switch', switch, argv))
        return Run('', False, 0)

    def host(self, host: str, argv: list[str], timeout: float = COMMAND_TIMEOUT, input: bytes | None = None) -> Run:
        self.calls.append(('host', host, argv))
        return Run('', False, 0)


class Linux(LinuxBackend):
    name = 'linux-test'

    async def up(self, topology, control):
        self.topology = topology

    async def down(self):
        return {}

    def capabilities(self):
        raise NotImplementedError


@pytest.fixture
async def linux(small):
    backend = Linux()
    backend.shell = RecordingShell()
    await backend.up(small, backend.control)
    return backend


async def call(backend: Linux, operation: str, **arguments) -> list[tuple[str, str, list[str]]]:
    shell = backend.shell
    assert isinstance(shell, RecordingShell)
    shell.calls.clear()
    params: Params = OPERATIONS[operation].params.model_validate(arguments)
    await backend.apply(operation, params)
    return shell.calls


async def test_switch_operations_run_on_the_switch(linux):
    assert await call(linux, 'port.set', switch='a1', port=2, admin='down') == [
        ('switch', 'a1', ['ovs-ofctl', '-O', 'OpenFlow13', 'mod-port', 'a1', '2', 'down'])
    ]
    calls = await call(linux, 'qdisc.set', switch='f2', interface='f2-eth1', delay_ms=50)
    assert calls == [  # never replace, which would keep settings of an earlier netem
        ('switch', 'f2', ['tc', 'qdisc', 'del', 'dev', 'f2-eth1', 'root']),
        ('switch', 'f2', ['tc', 'qdisc', 'add', 'dev', 'f2-eth1', 'root', 'netem', 'delay', '50.0ms']),
    ]
    flow = {'priority': 100, 'match': {'protocol': 'ip'}, 'actions': ['drop'], 'cookie': '0x1'}
    assert {(kind, node) for kind, node, _ in await call(linux, 'flow.add', switch='f1', flow=flow)} == {
        ('switch', 'f1')
    }
    assert {(kind, node) for kind, node, _ in await call(linux, 'switch.ports', switch='a1')} == {('switch', 'a1')}


async def test_host_operations_run_inside_the_host(linux):
    rule = {'action': 'DROP', 'protocol': 'tcp', 'dport': 80}
    kind, node, argv = (await call(linux, 'firewall.add', host='web', rule=rule))[0]
    assert (kind, node, argv[:2]) == ('host', 'web', ['iptables', '-I'])
    assert await call(linux, 'probe.ping', host='client', destination='172.16.1.10', count=1) == [
        ('host', 'client', ['ping', '-c', '1', '-i', '0.2', '-W', '2', '172.16.1.10'])
    ]


async def test_exec_and_files_go_to_the_node_named(linux):
    shell = linux.shell
    await linux.exec('web', 'echo hi')
    await linux.exec('a1', 'echo hi')
    await linux.write_file('web', '/tmp/x/y.txt', 'hello')
    assert [(kind, node) for kind, node, _ in shell.calls] == [('host', 'web'), ('switch', 'a1'), ('host', 'web')]
    assert shell.calls[-1][2] == ['sh', '-c', 'mkdir -p /tmp/x && cat > /tmp/x/y.txt']


class TwoBridges(RecordingShell):
    """A machine with bridges a1 and a2 on one controller target: only a2's connection is up."""

    def switch(self, switch: str, argv: list[str], timeout: float = COMMAND_TIMEOUT, input: bytes | None = None) -> Run:
        self.calls.append(('switch', switch, argv))
        if argv[1:] == ['get-controller', switch]:
            return Run('tcp:10.0.0.1:6653\n', False, 0)
        if argv[-2:-1] == ['Bridge']:
            return Run(json.dumps({'data': [[['uuid', f'u-{argv[-1]}']]], 'headings': ['controller']}), False, 0)
        if argv[-1] == 'Controller':
            rows = [[['uuid', 'u-a1'], False], [['uuid', 'u-a2'], True]]
            return Run(json.dumps({'data': rows, 'headings': ['_uuid', 'is_connected']}), False, 0)
        return Run('secure', False, 0)


async def test_switch_config_reads_whether_its_own_controller_is_connected(linux):
    linux.shell = TwoBridges()
    a1 = await linux.apply('switch.config', OnSwitch(switch='a1'))
    a2 = await linux.apply('switch.config', OnSwitch(switch='a2'))
    assert a1.data == {'controller': 'tcp:10.0.0.1:6653', 'fail_mode': 'secure', 'connected': False}
    assert a2.data['connected'] is True and 'connected: true' in a2.output


async def test_a_jitter_only_impairment_sets_netem_with_zero_delay(linux):
    calls = await call(linux, 'qdisc.set', switch='f2', interface='f2-eth1', jitter_ms=50)
    assert calls[-1][2][-3:] == ['delay', '0ms', '50.0ms']


async def test_shell_host_commands_run_in_a_sandbox_in_the_hosts_private_directory(linux):
    calls = await call(linux, 'shell.host', host='web', command='ls')
    assert calls == [('host', 'web', sandboxed('ls', ('/srv/org', '/var/lib/orders')))]
    argv = calls[0][2]
    assert argv[:3] == ['env', '-i', SANDBOX_PATH] and 'unshare' in argv
    assert argv[-3:] == ['cd /srv/org && ls', '/srv/org', '/var/lib/orders']
    assert await call(linux, 'shell.host', host='web', command='ps aux') == []


@pytest.mark.parametrize(
    'command',
    [
        'ps aux',
        'cat x; ip link set web-eth0 down',
        'cat x>y',
        'ip a &',
        'ls $(pwd)',
        'ls `pwd`',
        'ip a\nreboot',
        'echo x#;cat /etc/shadow',  # sh reads x# as a word, not as a comment
        'echo a#|sh',
        'cat a |',
        'curl file:///etc/passwd',
    ],
)
def test_shell_host_runs_only_allowed_programs(command):
    assert host_command_violation(command) is not None


@pytest.mark.parametrize(
    'command',
    [
        'ip route',
        'cat http-access.log | sort | uniq -c',
        'cut -d/ -f2 http-access.log',
        'sort -t/ -k2 http-access.log',
        'ip -6 route show ::/0',
        'grep "GET /orders" http-access.log',
        "curl -s -o /dev/null -w '%{http_code}' http://172.16.250.20/",
        'cat /home/someone/nasma/README.md',  # allowed here; the sandbox has no /home
        'ip link set web-eth0 down',
    ],
)
def test_shell_host_leaves_files_to_the_sandbox(command):
    assert host_command_violation(command) is None


# ---- probes -----------------------------------------------------------------------------------
async def test_http_probes_let_curl_speak_only_http_and_never_expand_globs(linux):
    url = 'http://172.16.250.20:8080/feed'
    for method in ('GET', 'HEAD'):
        ((_, node, argv),) = await call(linux, 'probe.http', host='amon', url=url, method=method)
        assert node == 'amon' and argv[0] == 'curl'
        assert argv[argv.index('--proto') + 1] == '=http,https' and '--globoff' in argv
        assert argv[-2:] == ['--url', url]  # never a bare operand that could read as an option
        assert '-X' not in argv and ('--head' in argv) == (method == 'HEAD')  # -X HEAD waits for a body
    await linux.http('client', 'GET', url)
    argv = linux.shell.calls[-1][2]
    assert '=http,https' in argv and '--globoff' in argv and argv[-2:] == ['--url', url]


async def test_refused_probes_never_reach_a_linux_host(small):
    backend = Linux()
    backend.shell = RecordingShell()
    await backend.up(small, backend.control)
    backend.capabilities = lambda: Capabilities(operations=backend.implemented())
    view = Gateway(backend, small, EventBus('t')).org_view('access')
    for operation, arguments in (
        ('probe.http', {'url': 'gopher://172.16.250.20:80/_x'}),
        ('probe.http', {'url': 'http://172.16.250.20/[1-9]'}),
        ('probe.ping', {'destination': '-f'}),
        ('probe.traceroute', {'destination': 'web'}),
    ):
        assert (await view.call(operation, {'host': 'amon', **arguments})).denied_by == 'invalid'
    assert backend.shell.calls == []


# ---- link shaping -------------------------------------------------------------------------------
class TcShell(RecordingShell):
    """A shell whose tc keeps each interface's root netem as the kernel does.

    ``replace`` on an existing netem changes it in place: settings the command does not name keep
    their values. ``add`` fails when a root qdisc is there. Each new netem gets a new seed, which
    ``show`` prints, as some kernels and iproute2 versions do.
    """

    def __init__(self) -> None:
        super().__init__()
        self.root: dict[str, dict[str, tuple[str, ...]]] = {}
        self.seed = 0

    def settings(self, interface: str) -> dict[str, tuple[str, ...]]:
        return self.root[interface]

    def _new(self, interface: str, words: list[str]) -> None:
        self.seed += 1
        self.root[interface] = {'limit': ('1000',)}
        self._change(interface, words)

    def _change(self, interface: str, words: list[str]) -> None:
        key = None
        for word in words:
            if word in NETEM_KEYS:
                key = word
                self.root[interface][key] = ()
            elif key:
                self.root[interface][key] += (word,)

    def _run(self, argv: list[str]) -> Run:
        verb, interface, words = argv[2], argv[4] if len(argv) > 4 else '', argv[7:]
        if argv[:2] != ['tc', 'qdisc']:
            return Run('', False, 0)
        if verb == 'add':
            if interface in self.root:
                return Run('Error: Exclusivity flag on, cannot modify.', False, 2)
            self._new(interface, words)
        elif verb == 'replace':
            if interface in self.root:
                self._change(interface, words)
            else:
                self._new(interface, words)
        elif verb == 'del':
            if self.root.pop(interface, None) is None:
                return Run('Error: Cannot delete qdisc with handle of zero.', False, 2)
        elif verb == 'show':
            if interface not in self.root:
                return Run('qdisc noqueue 0: root refcnt 2\n', False, 0)
            shown = ' '.join(f'{k} {" ".join(v)}'.strip() for k, v in self.root[interface].items())
            return Run(f'qdisc netem 80{self.seed:02x}: root refcnt 2 {shown} seed {1000 + self.seed}\n', False, 0)
        return Run('', False, 0)

    def switch(self, switch, argv, timeout=COMMAND_TIMEOUT, input=None):
        super().switch(switch, argv, timeout, input)
        return self._run(argv)

    def host(self, host, argv, timeout=COMMAND_TIMEOUT, input=None):
        super().host(host, argv, timeout, input)
        return self._run(argv)


@pytest.fixture
async def shaped(small):
    raw = small.model_dump()
    link = next(link for link in raw['links'] if {link['a']['node'], link['b']['node']} == {'f1', 'f2'})
    link.update(rate_mbit=100, delay_ms=5)
    topology = Topology.model_validate(raw)
    backend = Linux()
    backend.shell = TcShell()
    await backend.up(topology, backend.control)
    backend.shape_links()
    return backend


BASELINE = {'limit': ('1000',), 'delay': ('5.0ms',), 'rate': ('100000kbit',)}


async def test_a_shaped_link_gets_its_rate_and_delay_on_both_ends(shaped):
    shell = shaped.shell
    sides = {(node, argv[4]) for _, node, argv in shell.calls if argv[:3] == ['tc', 'qdisc', 'add']}
    assert sides == {('f1', 'f1-eth3'), ('f2', 'f2-eth1')}
    assert shell.settings('f1-eth3') == shell.settings('f2-eth1') == BASELINE


async def test_impairments_keep_the_links_own_shaping(shaped):
    shell = shaped.shell
    before = await shaped.apply('switch.qdiscs', OnSwitch(switch='f2'))
    assert before.data['qdiscs'] == {} and 'delay 5.0ms' in before.output  # shaping by design, not an impairment
    await call(shaped, 'qdisc.set', switch='f2', interface='f2-eth1', delay_ms=50, corrupt_pct=1, rate_kbit=500)
    assert shell.settings('f2-eth1') == {
        'limit': ('1000',),
        'delay': ('55.0ms',),
        'corrupt': ('1.0%',),
        'rate': ('500kbit',),
    }
    impaired = await shaped.apply('switch.qdiscs', OnSwitch(switch='f2'))
    assert set(impaired.data['qdiscs']) == {'f2-eth1'}
    # set then set: nothing of the first impairment survives (replace would keep its corruption)
    await call(shaped, 'qdisc.set', switch='f2', interface='f2-eth1', loss_pct=2)
    assert shell.settings('f2-eth1') == {**BASELINE, 'loss': ('2.0%',)}
    # set then clear: back to exactly the link's own shaping, though its seed is new
    await call(shaped, 'qdisc.set', switch='f2', interface='f2-eth1', corrupt_pct=5, rate_kbit=100)
    await call(shaped, 'qdisc.clear', switch='f2', interface='f2-eth1')
    assert shell.settings('f2-eth1') == BASELINE
    assert (await shaped.apply('switch.qdiscs', OnSwitch(switch='f2'))).data['qdiscs'] == {}


async def test_an_unshaped_interface_is_cleared_completely(shaped):
    await call(shaped, 'qdisc.set', switch='a1', interface='a1-eth3', delay_ms=20, corrupt_pct=3)
    await call(shaped, 'qdisc.set', switch='a1', interface='a1-eth3', delay_ms=10)
    assert shaped.shell.settings('a1-eth3') == {'limit': ('1000',), 'delay': ('10.0ms',)}
    assert (await shaped.apply('switch.qdiscs', OnSwitch(switch='a1'))).data['qdiscs'].keys() == {'a1-eth3'}
    assert (await call(shaped, 'qdisc.clear', switch='a1', interface='a1-eth3'))[0][2][:3] == ['tc', 'qdisc', 'del']
    assert 'a1-eth3' not in shaped.shell.root
    assert await call(shaped, 'qdisc.clear', switch='a1', interface='a1-eth3')  # nothing to remove is fine


def test_readbacks_that_differ_only_by_seed_are_the_same_settings():
    a = 'qdisc netem 8001: root refcnt 2 limit 1000 delay 5ms rate 100Mbit seed 4207'
    b = 'qdisc netem 8002: root refcnt 2 limit 1000 delay 5ms rate 100Mbit seed 99'
    assert netem_settings(a) == netem_settings(b) and qdisc_text(a) == qdisc_text(b)
    assert netem_settings(a) != netem_settings(b.replace('rate 100Mbit', 'rate 100Mbit corrupt 1%'))
    assert netem_settings('qdisc noqueue 0: root refcnt 2') is None


# ---- what Mininet advertises, and what it leaves behind -------------------------------------------
def test_mininet_advertises_only_operations_it_implements(monkeypatch):
    monkeypatch.setitem(OPERATIONS, 'switch.reboot', OPERATIONS['switch.ports'])
    for backend in (MininetBackend(), SimBackend()):
        backend._features = (set(), {})
        assert 'switch.reboot' not in backend.capabilities().operations
        assert 'switch.ports' in backend.capabilities().operations


def test_teardown_stops_what_the_episode_started_and_nothing_that_merely_names_its_workdir(monkeypatch, tmp_path):
    monkeypatch.setattr(mininet, 'run', lambda argv, timeout=0: Run('', False, 0))
    monkeypatch.setattr(mininet, 'STATE', tmp_path / 'nasma-mininet.json')
    workdir = tmp_path / 'nasma-abcd1234'
    workdir.mkdir()
    (workdir / 'k6-load.log').write_text('')
    # a workload's server runs from a file in the workdir and writes its pid file there
    server = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', f'{workdir}/k6-load.js'])
    (workdir / 'k6-load.pid').write_text(str(server.pid))
    reader = subprocess.Popen(['tail', '-f', str(workdir / 'k6-load.log')])  # an operator watching the log
    try:
        # wait until tail has the log open, or a teardown that wins the race leaves it nothing to open
        for _ in range(100):
            with contextlib.suppress(OSError):
                if any(
                    os.readlink(f) == str(workdir / 'k6-load.log') for f in Path(f'/proc/{reader.pid}/fd').iterdir()
                ):
                    break
            time.sleep(0.05)
        backend = MininetBackend()
        backend.workdir = str(workdir)
        assert backend._down() == {}
        assert server.wait(5) is not None
        assert reader.poll() is None, 'teardown stopped a process the episode did not start'
        assert not workdir.exists()
    finally:
        for proc in (server, reader):
            proc.kill()
            proc.wait(5)


def test_a_reused_pid_is_not_stopped(tmp_path):
    other = subprocess.Popen(['sleep', '60'])  # its command line does not name the workdir
    (tmp_path / 'old.pid').write_text(str(other.pid))
    try:
        assert mininet.started(str(tmp_path)) == []
    finally:
        other.kill()
        other.wait(5)


@pytest.fixture
def tmp_dir(monkeypatch, tmp_path):
    """/tmp for Mininet's cleanup: its own state file, the NetFaultBed journal, and another tool's file."""
    monkeypatch.setattr(mininet, 'run', lambda argv, timeout=0: Run('', False, 0))
    monkeypatch.setattr(mininet, 'STATE', tmp_path / 'nasma-mininet.json')
    monkeypatch.setattr(mininet.tempfile, 'gettempdir', lambda: str(tmp_path))
    (tmp_path / 'nasma-netfaultbed.json').write_text('{"steps": []}')  # another backend's undo journal
    (tmp_path / 'nasma-abcd9999').mkdir()  # another episode's workdir
    (tmp_path / 'other.txt').write_text('x')
    for legacy in ('nasma-k6-load.js', 'nasma-k6-load.json', 'nasma-k6-load.log'):
        (tmp_path / legacy).write_text('x')
    (tmp_path / 'nasma-social').mkdir()
    return tmp_path


def test_clean_removes_its_own_workdir_and_legacy_files_only(tmp_dir):
    workdir = tmp_dir / 'nasma-abcd1234'
    workdir.mkdir()
    (tmp_dir / 'nasma-mininet.json').write_text(json.dumps({'bridges': [], 'interfaces': [], 'workdir': str(workdir)}))
    assert MininetBackend()._clean() == {}
    assert sorted(p.name for p in tmp_dir.iterdir()) == ['nasma-abcd9999', 'nasma-netfaultbed.json', 'other.txt']


def test_clean_removes_legacy_files_without_a_state_file(tmp_dir):
    assert MininetBackend()._clean() == {}
    assert sorted(p.name for p in tmp_dir.iterdir()) == ['nasma-abcd9999', 'nasma-netfaultbed.json', 'other.txt']


def test_curl_says_refused_only_when_it_was():
    assert curl_error(7, 'curl: (7) Failed to connect to 10.0.0.1 port 80: Connection refused') == 'connection refused'
    assert curl_error(7, "curl: (7) Failed to connect to 10.0.0.1 port 80 after 3 ms: Couldn't connect to server") == (
        'could not connect'
    )
    assert curl_error(28, '') == 'timed out'


async def test_raw_switch_commands_take_no_options_that_could_write_files(linux):
    refused = await linux.apply(
        'shell.switch',
        OPERATIONS['shell.switch'].params(switch='a1', program='ovs-ofctl', args='dump-flows --log-file=/x'),
    )
    assert not refused.ok and refused.denied_by == 'scope' and not linux.shell.calls
    calls = await call(linux, 'shell.switch', switch='a1', program='ovs-ofctl', args='dump-flows --names')
    assert calls[0][2][-2:] == ['a1', '--names']
    calls = await call(linux, 'shell.switch', switch='a1', program='ovs-ofctl', args='dump-flows --sort=priority')
    assert calls[-1][2][-2:] == ['a1', '--sort=priority']
    calls = await call(linux, 'shell.switch', switch='a1', program='ovs-ofctl', args='del-flows --strict priority=9,ip')
    assert calls[-1][2][-3:] == ['a1', '--strict', 'priority=9,ip']


async def test_cookies_are_hex_numbers_before_they_reach_ovs_ofctl(linux):
    flow = {'priority': 100, 'match': {'protocol': 'ip'}, 'actions': ['drop'], 'cookie': '0x05E0'}
    assert (await call(linux, 'flow.add', switch='f1', flow=flow))[0][2][-1].startswith('cookie=0x5e0,')
    assert (await call(linux, 'flow.delete', switch='f1', cookie='5e0'))[0][2][-1] == 'cookie=0x5e0/-1'
    # A flow's own cookie is refused when the call is validated. The read and delete filters are free, so the
    # backend refuses those.
    with pytest.raises(ValidationError, match='not a 64-bit hex number'):
        OPERATIONS['flow.add'].params.model_validate({'switch': 'f1', 'flow': {**flow, 'cookie': '0/0,metadata=0'}})
    for operation, arguments in (
        ('flow.delete', {'cookie': '0/0'}),
        ('switch.flows', {'cookie': '0x1,priority=1'}),
    ):
        params = OPERATIONS[operation].params.model_validate({'switch': 'f1', **arguments})
        linux.shell.calls.clear()
        result = await linux.apply(operation, params)
        assert not result.ok and 'bad cookie' in result.output and not linux.shell.calls, operation


class Scripted(RecordingShell):
    """Answers each command whose argv contains a key with that key's output."""

    def __init__(self, answers: dict[str, str], timed_out: bool = False) -> None:
        super().__init__()
        self.answers, self.timed_out = answers, timed_out

    def _answer(self, argv: list[str]) -> Run:
        text = ' '.join(argv)
        return Run(next((out for key, out in self.answers.items() if key in text), ''), self.timed_out, 0)

    def switch(self, switch: str, argv: list[str], timeout: float = COMMAND_TIMEOUT, input: bytes | None = None) -> Run:
        super().switch(switch, argv, timeout, input)
        return self._answer(argv)

    def host(self, host: str, argv: list[str], timeout: float = COMMAND_TIMEOUT, input: bytes | None = None) -> Run:
        super().host(host, argv, timeout, input)
        return self._answer(argv)


async def test_snapshots_keep_flows_with_an_idle_timeout_and_read_the_hosts_own_interfaces(linux):
    dump = 'OFPST_FLOW reply (OF1.3):\n cookie=0x7, idle_timeout=60, priority=900,ip actions=drop\n'
    linux.shell = Scripted({'dump-flows': dump})
    assert 'cookie=0x7, idle_timeout=60, priority=900,ip actions=drop' in await linux.snapshot('f1')
    await linux.snapshot('web')
    command = linux.shell.calls[-1][2][-1]
    assert '/sys/class/net' not in command and 'ip -o link show' in command


async def test_reads_say_what_the_simulator_says(linux):
    links = (
        '1: lo: <LOOPBACK,UP> mtu 65536 qdisc noqueue state UNKNOWN\\    link/loopback 00:00:00:00:00:00\n'
        '2: web-eth0@if7: <BROADCAST,UP> mtu 1500 qdisc noqueue state UP\\    link/ether 00:00:00:00:00:0a brd ff\n'
    )
    linux.shell = Scripted(
        {
            'link show': links,
            'addr show': '2: web-eth0    inet 172.16.1.10/24 brd 172.16.1.255 scope global web-eth0\n',
            'ping': '5 packets transmitted, 4 received, 20% packet loss',
        }
    )
    (row,) = (await linux.apply('host.interfaces', OPERATIONS['host.interfaces'].params(host='web'))).data['interfaces']
    assert row['mac'] == '00:00:00:00:00:0a'
    ping = OPERATIONS['probe.ping'].params(host='web', destination='172.16.1.1', count=5)
    assert (await linux.apply('probe.ping', ping)).data == {'sent': 5, 'received': 4, 'loss_pct': 20}
    assert (await linux.apply('switch.qdiscs', OnSwitch(switch='a1'))).output == 'no queueing disciplines'


async def test_a_timeout_names_the_limit_the_command_had(linux):
    linux.shell = Scripted({}, timed_out=True)
    trace = OPERATIONS['probe.traceroute'].params(host='web', destination='172.16.1.1')
    assert (await linux.apply('probe.traceroute', trace)).output.endswith('[stopped after 20 s]')
