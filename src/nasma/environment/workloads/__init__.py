"""Workloads by kind."""

from typing import Any

from ..topology import Topology
from .base import Sample, Workload, WorkloadSpec
from .flows import Flows
from .k6 import K6
from .orders import Orders
from .social import Social

KINDS: dict[str, type[Workload]] = {Orders.kind: Orders, K6.kind: K6, Flows.kind: Flows, Social.kind: Social}


def register(cls: type[Workload]) -> type[Workload]:
    KINDS[cls.kind] = cls
    return cls


def check(spec: WorkloadSpec, topology: Topology) -> None:
    """Raise ValueError if *spec* names an unknown kind, or parameters or hosts its kind would refuse."""
    if spec.kind not in KINDS:
        raise ValueError(f'unknown workload {spec.kind!r}; known: {", ".join(KINDS)}')
    try:
        create(spec, topology)
    except ValueError as exc:
        raise ValueError(f'workload {spec.name or spec.kind}: {exc}') from exc


def create(spec: WorkloadSpec, topology: Topology, **extra: Any) -> Workload:
    if spec.kind not in KINDS:
        raise ValueError(f'unknown workload {spec.kind!r}; known: {", ".join(KINDS)}')
    return KINDS[spec.kind](spec.name or spec.kind, {**spec.params, **extra}, topology)


__all__ = ['KINDS', 'Sample', 'Workload', 'WorkloadSpec', 'check', 'create', 'register']
