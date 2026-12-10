"""What a workload is: customer traffic the evaluator runs and measures throughout an episode.

A workload deploys what it needs (``setup``), runs one transaction at a time
(``probe``) from a customer's host, and publishes every result as a
``workload.sample`` event visible only to the evaluator. It defines what
healthy means for itself (``policy``, used by sustained-recovery scoring), the
invariants it can check at the end, and how a customer would describe the
problem in a ticket (``observation``).
"""

import asyncio
import re
from abc import ABC, abstractmethod
from typing import Any, ClassVar, cast

from pydantic import BaseModel, ConfigDict, Field

from ...telemetry.scoring import RecoveryPolicy
from ..access import EvaluatorView
from ..topology import Topology


class WorkloadSpec(BaseModel):
    """A workload as written in a scenario: ``kind`` plus that kind's parameters."""

    model_config = ConfigDict(extra='allow')
    kind: str = Field(description='orders, k6, flows, social, or a registered workload')
    name: str | None = Field(default=None, description='how events and results refer to it (default: the kind)')

    @property
    def params(self) -> dict[str, Any]:
        return dict(self.model_extra or {})


class WorkloadParams(BaseModel):
    """What every workload takes. A workload kind lists its own parameters in a subclass that forbids others."""

    model_config = ConfigDict(extra='allow')
    interval_s: float = Field(default=2.0, gt=0, description='seconds between transactions')
    tag: str | None = Field(default=None, description='prefix of the ids it creates (default: one per episode)')
    seed: int = Field(default=0, description='default: one per scenario and repeat, the same for every treatment')


class Strict(WorkloadParams):
    model_config = ConfigDict(extra='forbid')


class Sample(BaseModel):
    workload: str
    started_at: float
    completed_at: float
    success: bool
    content_correct: bool = True
    detail: str = ''


def check_hosts(kind: str, topology: Topology, *hosts: str) -> None:
    """Raise ValueError for a host the topology lacks, as a configuration error rather than a failed sample."""
    for host in hosts:
        if host not in topology.hosts:
            raise ValueError(f'{kind}: no host {host!r} in topology {topology.name}')


def file_id(name: str) -> str:
    """*name* as a file name that needs no quoting in a shell command."""
    return re.sub(r'[^A-Za-z0-9_.-]', '_', name) or 'workload'


class Workload[P: WorkloadParams](ABC):
    kind: ClassVar[str]
    requires: ClassVar[frozenset[str]] = frozenset()
    Params: ClassVar[type[WorkloadParams]] = WorkloadParams
    policy: RecoveryPolicy = RecoveryPolicy(
        window_seconds=10, max_latency_seconds=3, min_success_fraction=1, max_probe_gap_seconds=5, min_samples=4
    )

    def __init__(self, name: str, params: dict[str, Any], topology: Topology):
        params = dict(params)
        # < 1 compresses all timing (simulator runs), the latency it models too; set by the runner
        self.pace = float(params.pop('pace', 1.0))
        self.name, self.topology = name, topology
        self.params = cast(P, self.Params.model_validate(params))
        self.interval = self.params.interval_s * self.pace
        base = type(self).policy
        self.policy = base.model_copy(
            update={
                'window_seconds': base.window_seconds * self.pace,
                'max_latency_seconds': base.max_latency_seconds * self.pace,
                'max_probe_gap_seconds': base.max_probe_gap_seconds * self.pace,
            }
        )
        self.samples: list[Sample] = []

    @abstractmethod
    async def setup(self, ev: EvaluatorView) -> None:
        """Deploy what the workload needs; raise ``RuntimeError('setup: ...')`` on failure."""

    @abstractmethod
    async def probe(self, ev: EvaluatorView) -> Sample:
        """One transaction, timed in episode seconds."""

    async def invariants(self, ev: EvaluatorView) -> dict[str, bool]:
        return {}

    @abstractmethod
    def observation(self, healthy: bool) -> str:
        """What a customer would report."""

    def endpoints(self) -> list[tuple[str | None, str]]:
        """What this workload's customers use and it scores, as (host, what): address, port and protocol,
        and the host None for what no one host serves. Every agent's prompt lists them."""
        return []

    def summary(self) -> dict[str, Any]:
        return {'samples': len(self.samples), 'successful': sum(s.success for s in self.samples)}

    async def measure(self, ev: EvaluatorView) -> Sample:
        sample = await self.probe(ev)
        self.samples.append(sample)
        ev.bus.emit('workload.sample', self.name, sample.model_dump())
        return sample

    async def run(self, ev: EvaluatorView, stop: asyncio.Event) -> None:
        """Probe every ``interval_s`` until *stop* is set."""
        loop = asyncio.get_running_loop()
        while not stop.is_set():
            began = loop.time()
            sample = await self.measure(ev)
            # one transaction at a time, as a customer makes them: the next starts once this one is over,
            # which on a backend that models time is when its modelled seconds have passed
            remaining = max(self.interval, sample.completed_at - sample.started_at) - (loop.time() - began)
            if remaining <= 0:
                # a probe slower than the interval that never waits (the simulator at time_scale 0) would
                # otherwise hold the event loop, and nothing could ever set *stop*
                await asyncio.sleep(0)
                continue
            try:
                await asyncio.wait_for(stop.wait(), remaining)
            except TimeoutError:
                pass

    async def wait_until(
        self, ev: EvaluatorView, want: bool, *, attempts: int = 15, consecutive: int = 3, pause: float = 2.0
    ) -> bool:
        """Probe until *consecutive* results in a row have outcome *want* (warm-up, convergence)."""
        streak = 0
        for _ in range(attempts):
            sample = await self.measure(ev)
            streak = streak + 1 if sample.success == want else 0
            if streak >= consecutive:
                return True
            await asyncio.sleep(pause * self.pace)
        return False
