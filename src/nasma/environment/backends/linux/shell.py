"""Where a Linux backend's commands run.

Every operation of a Linux backend comes down to one of two things: a command
where a switch's Open vSwitch lives (``switch``), or a command inside a host's
network and mount namespaces (``host``). A ``Shell`` does both; a backend picks
the shell that fits where its network runs: ``LocalShell`` for Mininet on this
machine, an SSH shell for machines elsewhere (an integration).
"""

import os
import signal
import subprocess
from collections.abc import Callable
from typing import NamedTuple, Protocol

COMMAND_TIMEOUT = 30


class Run(NamedTuple):
    output: str  # stdout and stderr together
    timed_out: bool
    code: int


class Shell(Protocol):
    def switch(self, switch: str, argv: list[str], timeout: float = COMMAND_TIMEOUT, input: bytes | None = None) -> Run:
        """Run *argv* on the machine of *switch*, in the namespace where Open vSwitch runs."""
        ...

    def host(self, host: str, argv: list[str], timeout: float = COMMAND_TIMEOUT, input: bytes | None = None) -> Run:
        """Run *argv* inside *host*'s network and mount namespaces."""
        ...


def run(argv: list[str], timeout: float = COMMAND_TIMEOUT, input: bytes | None = None) -> Run:
    """Run *argv* on this machine. Kills the whole process group on timeout."""
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        out, _ = proc.communicate(input, timeout=timeout)
        return Run(out.decode(errors='replace'), False, proc.returncode)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, _ = proc.communicate()
        return Run(out.decode(errors='replace'), True, -9)


class LocalShell:
    """Switches and hosts on this machine: switch commands run here, host commands through ``mnexec``."""

    def __init__(self, pid: Callable[[str], int]):
        self.pid = pid  # host name -> the process id of its shell (Mininet's)

    def switch(self, switch: str, argv: list[str], timeout: float = COMMAND_TIMEOUT, input: bytes | None = None) -> Run:
        return run(argv, timeout, input)

    def host(self, host: str, argv: list[str], timeout: float = COMMAND_TIMEOUT, input: bytes | None = None) -> Run:
        return run(['mnexec', '-a', str(self.pid(host)), *argv], timeout, input)
