"""What a backend is: where a topology runs and how operations reach it.

A backend builds a topology (``up``), runs operations from the vocabulary
(``apply``), gives the evaluator a few primitives the workloads and
measurements need (``http``, ``exec``, services, ``snapshot``), and tears
everything down (``down``), reporting anything left behind.

``capabilities()`` is the contract with the rest of the system: which
operations and features this backend can provide *on this machine*, and why the
others are missing. Scenarios are checked against it before an episode starts.
"""

import socket
from abc import ABC, abstractmethod
from functools import cached_property
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..operations import OPERATIONS, Params, Result
from ..topology import Topology


class Control(BaseModel):
    """How switches are controlled."""

    model_config = ConfigDict(extra='forbid')
    kind: Literal['standalone', 'onos'] = Field(
        default='standalone', description='standalone learning switches, or ONOS'
    )
    address: str | None = Field(default=None, description='ONOS address as the switches reach it')
    openflow_port: int = 6653
    rest_url: str | None = Field(default=None, description='ONOS REST base (default http://<address>:8181/onos/v1)')
    user: str = 'onos'
    password: str = Field(default='rocks', description="ONOS REST password (ONOS's default)")

    @cached_property
    def ip(self) -> str | None:
        """The controller's address resolved to an IP (switches and flows name controllers by IP), once:
        the simulator asks at every switch a packet crosses, and the answer must not change mid-run."""
        if not self.address:
            return None
        try:
            return socket.gethostbyname(self.address)
        except OSError:
            return self.address

    @property
    def target(self) -> str | None:
        return f'tcp:{self.ip}:{self.openflow_port}' if self.kind == 'onos' and self.address else None

    def describe(self) -> str:
        if self.kind == 'onos':
            return (
                f'controlled by the ONOS SDN controller at {self.ip}:{self.openflow_port} '
                '(reactive forwarding: ONOS installs short-lived forwarding flows on demand; flows '
                'you add directly are kept)'
            )
        return (
            'running as standalone learning switches: with no controller, each forwards like an '
            'ordinary Ethernet switch'
        )


class Capabilities(BaseModel):
    operations: set[str] = Field(default_factory=set)
    features: set[str] = Field(default_factory=set)  # exec, http, netem, onos, service:orders, k6, ...
    missing: dict[str, str] = Field(default_factory=dict)  # operation or feature -> why it is unavailable

    def has(self, name: str) -> bool:
        return name in self.operations or name in self.features

    def why_not(self, name: str) -> str:
        return self.missing.get(name, f'{name} is not provided by this backend')


class ExecResult(BaseModel):
    output: str
    timed_out: bool = False
    exit_code: int | None = None


class HttpResult(BaseModel):
    status: int | None  # None: no response
    body: str = ''
    seconds: float = 0.0
    error: str | None = None


class Check(BaseModel):
    """One readiness check reported by ``doctor``."""

    name: str
    ok: bool
    detail: str = ''
    required: bool = True


class Backend(ABC):
    name: str = 'backend'
    # Whether results report the seconds the backend modelled rather than waited (the simulator): a
    # workload then times its samples by them, so a verdict does not depend on how long the run took.
    modelled_time: ClassVar[bool] = False
    workdir: str | None = None  # a directory for files on the hosts, removed with the network (``down``)

    def __init__(self, control: Control | None = None) -> None:
        self.topology: Topology | None = None
        self.control = control or Control()
        self.pace = 1.0  # the episode's, set by the runner: a backend that models time waits its seconds paced

    # ---- lifecycle ---------------------------------------------------------------------
    @abstractmethod
    async def up(self, topology: Topology, control: Control) -> None:
        """Build *topology*; raise ``RuntimeError('setup: ...')`` if that fails."""

    @abstractmethod
    async def down(self) -> dict[str, Any]:
        """Tear everything down; return what was left behind (empty when clean)."""

    async def leftovers(self) -> dict[str, Any]:
        """Anything a crashed earlier run left behind (checked before ``up``)."""
        return {}

    async def clean(self) -> dict[str, Any]:
        """Remove whatever ``leftovers`` reports; return what remains."""
        return await self.leftovers()

    @abstractmethod
    def capabilities(self) -> Capabilities: ...

    def implemented(self) -> set[str]:
        """The operations this backend has a handler for (``_op_<name>``, as ``apply`` finds them).

        ``capabilities().operations`` is built from this, so a new operation is not advertised before
        someone writes it.
        """
        return {n for n in OPERATIONS if callable(getattr(self, '_op_' + n.replace('.', '_'), None))}

    async def doctor(self) -> list[Check]:
        return []

    # ---- operations ------------------------------------------------------------------------
    @abstractmethod
    async def apply(self, operation: str, params: Params) -> Result:
        """Run one operation. Scope, limits and validation were already checked by the gateway."""

    # ---- evaluator primitives -----------------------------------------------------------------
    async def http(
        self, host: str, method: str, url: str, body: dict[str, Any] | None = None, timeout: float = 3.0
    ) -> HttpResult:
        raise NotImplementedError(f'{self.name} cannot make HTTP requests from hosts')

    async def exec(self, node: str, command: str, timeout: float = 30.0) -> ExecResult:
        raise NotImplementedError(f'{self.name} cannot run commands on nodes')

    async def start_service(self, host: str, service: str) -> None:
        raise NotImplementedError(f'{self.name} cannot run service {service!r}')

    async def service_state(self, host: str, service: str) -> dict[str, Any]:
        raise NotImplementedError(f'{self.name} cannot read service {service!r}')

    async def write_file(self, host: str, path: str, content: str) -> None:
        raise NotImplementedError(f'{self.name} cannot write files on hosts')

    async def snapshot(self, node: str) -> str:
        """Configuration of *node* that agents can change, as stable text for before/after diffs."""
        raise NotImplementedError
