"""A fake testbed for the netfaultbed integration: its service's and ONOS's HTTP APIs, and machines over "SSH".

``FakeTestbed`` serves the orchestrator and ONOS calls the integration makes,
keeps port and flow state, and computes path probes from it: a path is down while
a physical port on it is disabled or a drop flow on one of its switches matches
traffic to its destination.

``FakeMachines`` stands in for ``ssh``: the backend's runner receives the full
``ssh ... user@address 'sudo -n <command>'`` command line, and this fake answers
the commands the Linux operations send (ports, MTUs, queueing, packet filters,
Mininet host shells) from state it keeps per machine, so undo and snapshots can
be checked.
"""

import json
import re
import shlex
import threading
import time
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from nasma.environment.backends.linux.shell import Run
from nasma.environment.topology import Topology

TOKEN = 'test-token'


def onos_links(topology: Topology) -> list[tuple[str, int, str, int]]:
    """The links ONOS sees on a testbed that matches *topology*: one per link between two of its switches."""
    sw = topology.switches
    return [
        (sw[link.a.node].device_id, link.a.port, sw[link.b.node].device_id, link.b.port)
        for link in topology.links
        if link.a.node in sw and link.b.node in sw
    ]


class FakeTestbed:
    def __init__(
        self,
        devices: dict[str, list[int]],
        paths: list[dict[str, Any]],
        topology: str = 'demo',
        links: list[tuple[str, int, str, int]] = (),
    ):
        self.devices = devices  # device id -> port numbers
        self.paths = paths  # {src, dst, dst_ip, ports: [(device, port)], devices: [device]}
        self.links = list(links)  # (device, port, device, port), one direction each, as ONOS lists them
        self.enabled = {(d, p): True for d, ports in devices.items() for p in ports}
        self.flows: dict[str, dict[str, dict[str, Any]]] = {d: {} for d in devices}
        self.faults: list[dict[str, Any]] = []
        self.topology = topology
        self.busy = 'idle'
        self.hold_supported = False
        self.holder: str | None = None
        self.release_fails = False
        self.next_id = 1000
        self.removal_reads = 0  # a deleted flow stays listed (PENDING_REMOVE) for this many reads, as on ONOS

    # ---- orchestrator ------------------------------------------------------------------------
    async def api_busy(self, request: Request) -> Response:
        return PlainTextResponse(f'hold by {self.holder}' if self.holder else self.busy)

    async def api_state(self, request: Request) -> Response:
        return JSONResponse({'version': '0.10.0', 'topology': {'name': self.topology}, 'faults': self.faults})

    async def api_hold(self, request: Request) -> Response:
        if not self.hold_supported:
            return JSONResponse({'detail': 'Not Found'}, 404)
        if request.headers.get('x-netfaultbed-token') != TOKEN:
            return JSONResponse({'detail': 'missing or wrong token'}, 401)
        if self.busy != 'idle' or self.holder:
            return JSONResponse({'detail': f'busy: {self.holder or self.busy}'}, 409)
        self.holder = (await request.json())['owner']
        return JSONResponse({'held': True})

    async def api_release(self, request: Request) -> Response:
        if not self.hold_supported:
            return JSONResponse({'detail': 'Not Found'}, 404)
        if self.release_fails:
            return JSONResponse({'detail': 'internal error'}, 500)
        self.holder = None
        return JSONResponse({'held': False})

    async def api_paths(self, request: Request) -> Response:
        rows = []
        for path in self.paths:
            down = any(not self.enabled[(d, p)] for d, p in path['ports'])
            down = down or any(self._drops(d, path['dst_ip']) for d in path['devices'])
            rows.append(
                {
                    'src': path['src'],
                    'dst': path['dst'],
                    'age_s': 0.5,
                    'loss_pct': 100.0 if down else 0.0,
                    'rtt_ms': None if down else 2.0,
                }
            )
        return JSONResponse({'time': time.time(), 'measured': True, 'paths': rows})

    def _drops(self, device: str, dst_ip: str) -> bool:
        for flow in self.flows[device].values():
            criteria = flow['selector']['criteria']
            dst = next((c['ip'] for c in criteria if c['type'] == 'IPV4_DST'), None)
            if not flow['treatment']['instructions'] and dst in (f'{dst_ip}/32', None):
                return True
        return False

    # ---- ONOS ---------------------------------------------------------------------------------
    async def onos_list(self, request: Request) -> Response:
        return JSONResponse({'devices': [{'id': d, 'available': True} for d in self.devices]})

    async def onos_links(self, request: Request) -> Response:
        rows = [
            {'src': {'device': a, 'port': str(pa)}, 'dst': {'device': b, 'port': str(pb)}, 'state': 'ACTIVE'}
            for a, pa, b, pb in self.links
        ]
        return JSONResponse({'links': rows})

    async def onos_device(self, request: Request) -> Response:
        device = request.path_params['device']
        return JSONResponse({'id': device, 'available': device in self.devices})

    async def onos_ports(self, request: Request) -> Response:
        device = request.path_params['device']
        ports = [
            {'port': str(p), 'isEnabled': self.enabled[(device, p)], 'annotations': {'portName': f'port{p}'}}
            for p in self.devices[device]
        ]
        return JSONResponse({'ports': ports})

    async def onos_portstate(self, request: Request) -> Response:
        device, port = request.path_params['device'], int(request.path_params['port'])
        self.enabled[(device, port)] = bool((await request.json())['enabled'])
        return Response(status_code=200)

    async def onos_stats(self, request: Request) -> Response:
        device = request.path_params['device']
        ports = [{'port': p, 'packetsReceived': 100, 'packetsSent': 100} for p in self.devices[device]]
        return JSONResponse({'statistics': [{'device': device, 'ports': ports}]})

    async def onos_flows(self, request: Request) -> Response:
        device = request.path_params['device']
        if request.method == 'POST':
            body = await request.json()
            self.next_id += 1
            flow_id = str(self.next_id)
            self.flows[device][flow_id] = {
                **body,
                'id': flow_id,
                'appId': request.query_params.get('appId'),
                'state': 'ADDED',
                'packets': 0,
            }
            return Response(status_code=201, headers={'location': f'/onos/v1/flows/{device}/{flow_id}'})
        listed = list(self.flows[device].values())
        for rule in listed:  # a pending removal finishes after its reads
            if 'reads_left' in rule:
                rule['reads_left'] -= 1
                if rule['reads_left'] <= 0:
                    self.flows[device].pop(rule['id'], None)
        return JSONResponse({'flows': [{k: v for k, v in r.items() if k != 'reads_left'} for r in listed]})

    async def onos_flow(self, request: Request) -> Response:
        flows, flow_id = self.flows[request.path_params['device']], request.path_params['flow']
        if self.removal_reads and flow_id in flows:
            flows[flow_id] |= {'state': 'PENDING_REMOVE', 'reads_left': self.removal_reads}
        else:
            flows.pop(flow_id, None)
        return Response(status_code=204)

    def app(self) -> Starlette:
        return Starlette(
            routes=[
                Route('/api/busy', self.api_busy),
                Route('/api/state', self.api_state),
                Route('/api/hold', self.api_hold, methods=['POST']),
                Route('/api/hold/release', self.api_release, methods=['POST']),
                Route('/api/telemetry/paths', self.api_paths),
                Route('/onos/v1/devices', self.onos_list),
                Route('/onos/v1/links', self.onos_links),
                Route('/onos/v1/devices/{device}', self.onos_device),
                Route('/onos/v1/devices/{device}/ports', self.onos_ports),
                Route('/onos/v1/devices/{device}/portstate/{port}', self.onos_portstate, methods=['POST']),
                Route('/onos/v1/statistics/ports/{device}', self.onos_stats),
                Route('/onos/v1/flows/{device}', self.onos_flows, methods=['GET', 'POST']),
                Route('/onos/v1/flows/{device}/{flow}', self.onos_flow, methods=['DELETE']),
            ]
        )


class FakeMachines:
    """Machines behind SSH, as the backend's command runner: ``runner(argv, timeout, input) -> Run``."""

    def __init__(self, topology: Topology, addresses: dict[str, str]):
        self.machine_at = {address: machine for machine, address in addresses.items()}
        self.bridges: dict[str, set[str]] = {m: set() for m in addresses}
        self.pids: dict[tuple[str, str], int] = {}  # (machine, host) -> pid
        self.host_of: dict[int, str] = {}
        self.admin: dict[tuple[str, int], str] = {}  # (switch, port) -> up | down
        self.mtu: dict[str, int] = {}  # interface -> MTU (switch and host interfaces)
        self.qdisc: dict[str, str] = {}  # interface -> root qdisc line
        self.rules: dict[str, list[list[str]]] = {}  # host -> iptables rules
        self.routes: dict[str, list[str]] = {}  # host -> the `ip route` lines its operator set
        self.commands: list[tuple[str, list[str]]] = []  # (machine, command) for every call
        self.gone: set[int] = set()  # PIDs whose process has exited
        self.root_namespace: set[int] = set()  # PIDs whose network namespace is the machine's own
        self.running: dict[str, str] = {}  # router -> what vtysh's show running-config prints
        self.files: dict[tuple[str, str], str] = {}  # (machine, path) -> what `sh -c '... cat > path'` wrote
        self.fail: dict[str, str] = {}  # words in a command -> the error it fails with, as a dropped SSH session
        pid = 4000
        for name, switch in topology.switches.items():
            machine, _, there = switch.ref.partition(':')
            if there:
                self.bridges[machine].add(there)
                for port in topology.ports(name):
                    self.admin[(there, port)] = 'up'
                    self.mtu[f'{there}-eth{port}'] = 1500
        for host in [*topology.hosts.values(), *topology.routers.values()]:
            machine, _, there = host.ref.partition(':')
            if there:
                pid += 1
                self.pids[(machine, there)] = pid
                self.host_of[pid] = there
                self.rules[there] = []
                self.routes[there] = []

    def __call__(self, argv: list[str], timeout: float = 30, input: bytes | None = None) -> Run:
        machine = self.machine_at[argv[-2].split('@', 1)[1]]
        command = shlex.split(argv[-1])
        assert command[:2] == ['sudo', '-n'], command
        command = command[2:]
        self.commands.append((machine, command))
        if failure := next((error for words, error in self.fail.items() if words in ' '.join(command)), None):
            return Run(failure, False, 255)
        script = command[-1]
        if input is not None and (written := re.search(r'cat > (\S+)$', script)):
            self.files[(machine, written.group(1).strip("'"))] = input.decode()
        for gone in re.findall(r'rm -rf ([^\s;]+)', script):
            self.files = {k: v for k, v in self.files.items() if not (k[0] == machine and k[1].startswith(gone))}
        answer = self._answer(machine, command)
        return answer if isinstance(answer, Run) else Run(answer, False, 0)

    def ran(self, *words: str) -> list[tuple[str, list[str]]]:
        """The commands that contained all of *words*, in order."""
        return [(m, c) for m, c in self.commands if all(w in c for w in words)]

    def _answer(self, machine: str, c: list[str]) -> str | Run:
        host = None
        if c[:2] == ['mnexec', '-a']:
            host, c = self.host_of[int(c[2])], c[3:]
        if c[:3] == ['pgrep', '-o', '-f']:
            name = c[3].removeprefix('mininet:').removesuffix('$')
            return str(self.pids.get((machine, name), ''))
        if c[:2] == ['sh', '-c'] and (alive := re.match(r'kill -0 (\d+) ', c[2])):
            return 'gone' if int(alive.group(1)) in self.gone else 'alive'
        if c[:2] == ['sh', '-c'] and (shown := re.match(r'cat (\S+) 2>/dev/null', c[2])):
            return self.files.get((machine, shown.group(1)), '')
        if host and c[:1] == ['vtysh'] and 'show running-config' in c:
            return self.running.get(host, '')
        if c[:1] == ['readlink']:  # a network namespace, then PID 1's
            pid = int(c[1].split('/')[2])
            return f'net:[{1 if pid in self.root_namespace else pid}]\nnet:[1]'
        if c[:2] == ['ovs-vsctl', '--timeout=10'] and c[2] == 'list-br':
            return '\n'.join(sorted(self.bridges[machine]))
        if c[:1] == ['ovs-vsctl'] and c[1] == 'get-controller':
            return 'tcp:192.0.2.1:6653'
        if c[:1] == ['ovs-vsctl'] and c[1] == 'get-fail-mode':
            return 'secure'
        if c[:2] == ['ovs-vsctl', '--format=json'] and c[-2:-1] == ['Bridge']:
            return json.dumps({'data': [[['uuid', f'ctl-{c[-1]}']]], 'headings': ['controller']})
        if c[:2] == ['ovs-vsctl', '--format=json'] and c[-1] == 'Controller':  # every bridge's, all connected
            rows = [[['uuid', f'ctl-{b}'], True] for b in sorted(self.bridges[machine])]
            return json.dumps({'data': rows, 'headings': ['_uuid', 'is_connected']})
        if c[:1] == ['ovs-ofctl'] and 'dump-ports-desc' in c:
            sw = c[-1]
            lines = []
            for (s, port), admin in sorted(self.admin.items()):
                if s == sw:
                    config = 'PORT_DOWN' if admin == 'down' else '0'
                    lines += [f' {port}({sw}-eth{port}): addr:00:00:00:00:00:{port:02x}', f'     config:     {config}']
            return '\n'.join(lines)
        if c[:1] == ['ovs-ofctl'] and 'mod-port' in c:
            sw, port, admin = c[-3], int(c[-2]), c[-1]
            self.admin[(sw, port)] = admin
            return ''
        if c[:3] == ['ip', '-o', 'link']:
            names = [c[-1]] if 'dev' in c else sorted(self.mtu)
            return '\n'.join(f'{i}: {n}: <BROADCAST,UP> mtu {self.mtu.get(n, 1500)}' for i, n in enumerate(names, 2))
        if c[:3] == ['ip', 'link', 'set'] and 'mtu' in c:
            self.mtu[c[4]] = int(c[c.index('mtu') + 1])
            return ''
        if c[:3] == ['tc', 'qdisc', 'show']:
            return self.qdisc.get(c[-1], '')
        if c[:3] in (['tc', 'qdisc', 'replace'], ['tc', 'qdisc', 'add']):
            if c[2] == 'add' and c[4] in self.qdisc:
                return 'Error: Exclusivity flag on, cannot modify.'
            shown = ['lat' if w == 'latency' else w for w in c[7:]]  # as tc prints a tbf
            self.qdisc[c[4]] = f'qdisc {c[6]} 8001: root refcnt 2 ' + ' '.join(shown)
            return ''
        if c[:3] == ['tc', 'qdisc', 'del']:
            self.qdisc.pop(c[4], None)
            return ''
        if host and c[:2] == ['sh', '-c'] and 'iptables -S' in c[2]:  # a host's snapshot
            return '\n'.join(' '.join(['-A', *r]) for r in self.rules[host])
        if host and c[:1] == ['iptables']:
            if c[1] == '-S':
                rules = [r for r in self.rules[host] if r[0] in c[2:] or len(c) == 2]
                return '\n'.join(['-P INPUT ACCEPT', *(' '.join(['-A', *r]) for r in rules)])
            rule, position = c[2:], 1
            if len(c) > 3 and c[3].isdigit():  # -I CHAIN POSITION RULE
                rule, position = [c[2], *c[4:]], int(c[3])
            if c[1] == '-I':
                self.rules[host].insert(position - 1, rule)
            elif c[1] == '-D' and rule in self.rules[host]:
                self.rules[host].remove(rule)
            elif c[1] == '-D':
                return Run('iptables: Bad rule (does a matching rule exist in that chain?).', False, 1)
            return ''
        if host and c[:2] == ['sh', '-c'] and c[2] == 'ip route':
            return '\n'.join(self.routes[host])
        words = shlex.split(c[2]) if c[:2] == ['sh', '-c'] else c
        if host and words[:3] == ['ip', 'route', 'show']:  # by device: the fake keeps no devices, so all of them
            return '\n'.join(self.routes[host])
        if host and words[:2] == ['ip', 'route'] and words[2] in ('replace', 'del'):
            line = words[3:]
            to = line[1] if line[0] == 'blackhole' else line[0]
            kept = [r for r in self.routes[host] if to not in r.split()[:2]]
            self.routes[host] = [*kept, ' '.join(line)] if words[2] == 'replace' else kept
            return ''
        return ''


class Server:
    """Serve a fake testbed on a free localhost port, in a thread."""

    def __init__(self, testbed: FakeTestbed):
        import socket

        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            self.port = s.getsockname()[1]
        self.server = uvicorn.Server(
            uvicorn.Config(testbed.app(), host='127.0.0.1', port=self.port, log_level='warning')
        )
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> str:
        self.thread.start()
        for _ in range(200):
            if self.server.started:
                break
            time.sleep(0.02)
        return f'http://127.0.0.1:{self.port}'

    def __exit__(self, *_: Any) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)
