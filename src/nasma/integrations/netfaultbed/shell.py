"""Commands on the testbed's Linux machines, over SSH.

Each node's ``ref`` in the topology names its machine (``m1:s11``). A ref
without a machine (``S3``) is a physical switch, reached through ONOS. Hosts
and routers run in their own network namespace, entered through the PID of a
process named ``mininet:<node>``.
"""

import atexit
import re
import shlex
import shutil
import tempfile
from collections.abc import Callable

from ...environment.backends.linux.shell import COMMAND_TIMEOUT, Run, run
from ...environment.topology import Topology
from .settings import Ssh

Runner = Callable[[list[str], float, bytes | None], Run]
_control_dir: str | None = None


def control_dir() -> str:
    """One directory per process for the SSH control sockets, removed when the process exits."""
    global _control_dir
    if _control_dir is None:
        # short on purpose: macOS's own temporary directory pushes the socket past the 104-character limit
        _control_dir = tempfile.mkdtemp(prefix='nasma-ssh-', dir='/tmp')
        atexit.register(shutil.rmtree, _control_dir, ignore_errors=True)
    return _control_dir


class SshShell:
    def __init__(self, ssh: Ssh, topology: Topology | None = None, runner: Runner = run):
        self.ssh, self.runner = ssh, runner
        self.machine: dict[str, str] = {}  # node -> its machine
        self.pids: dict[str, int] = {}
        self.control_dir = control_dir()
        for name, node in [
            *(topology.switches.items() if topology else []),
            *(topology.hosts.items() if topology else []),
            *(topology.routers.items() if topology else []),
        ]:
            machine, _, there = node.ref.partition(':')
            if not there:
                continue  # a physical switch
            if there != name:
                raise ValueError(f'{name} is {there} on {machine}: imported topologies keep the testbed names')
            self.machine[name] = machine

    @property
    def machines(self) -> list[str]:
        return sorted(set(self.machine.values()) | set(self.ssh.machines))

    def machine_of(self, node: str) -> str:
        if node not in self.machine:
            raise ValueError(f'{node} has no shell: it is a physical switch, reached through ONOS')
        return self.machine[node]

    def ssh_argv(self, machine: str) -> list[str]:
        if machine not in self.ssh.machines:
            raise ValueError(f'no address for {machine}: add it to ssh.machines in the settings')
        argv = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', '-o', 'ControlMaster=auto']
        argv += ['-o', f'ControlPath={self.control_dir}/%C', '-o', 'ControlPersist=120']
        if self.ssh.jump:
            argv += ['-J', self.ssh.jump]
        if self.ssh.key:
            argv += ['-i', self.ssh.key]
        return [*argv, f'{self.ssh.user}@{self.ssh.machines[machine]}']

    def on(self, machine: str, argv: list[str], timeout: float = COMMAND_TIMEOUT, input: bytes | None = None) -> Run:
        """Run *argv* as root on *machine*."""
        return self.runner([*self.ssh_argv(machine), shlex.join(['sudo', '-n', *argv])], timeout, input)

    # ---- the Shell interface of the Linux operations ------------------------------------------------
    def switch(self, switch: str, argv: list[str], timeout: float = COMMAND_TIMEOUT, input: bytes | None = None) -> Run:
        return self.on(self.machine_of(switch), argv, timeout, input)

    def host(self, host: str, argv: list[str], timeout: float = COMMAND_TIMEOUT, input: bytes | None = None) -> Run:
        machine, full = self.host_argv(host, argv)
        return self.on(machine, full, timeout, input)

    def host_argv(self, host: str, argv: list[str]) -> tuple[str, list[str]]:
        """Where and how *argv* runs inside *host*: (machine, the command on that machine)."""
        return self.machine_of(host), ['mnexec', '-a', str(self.pid(host)), *argv]

    def pid(self, host: str) -> int:
        if host not in self.pids:
            if not re.fullmatch(r'[\w.-]+', host):
                raise ValueError(f'bad host name {host!r}')
            machine = self.machine_of(host)
            out = self.on(machine, ['pgrep', '-o', '-f', f'mininet:{host}$'], 15).output.strip()
            if not out.isdigit():
                raise RuntimeError(f'{host} is not running on {machine} (no Mininet shell mininet:{host})')
            # a process in the machine's own namespace would turn every command "on the host" into one on the machine
            spaces = self.on(machine, ['readlink', f'/proc/{out}/ns/net', '/proc/1/ns/net'], 15).output.split()
            if len(spaces) != 2 or spaces[0] == spaces[1]:
                raise RuntimeError(f'{host} on {machine} (PID {out}) is not in a network namespace of its own')
            self.pids[host] = int(out)
        return self.pids[host]
