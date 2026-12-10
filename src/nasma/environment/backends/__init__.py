"""Backends by name. Integrations register theirs with ``register``."""

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from .base import Backend, Capabilities, Check, Control, ExecResult, HttpResult
from .mininet import MininetBackend, MininetOptions
from .sim import SimBackend, SimOptions

Factory = Callable[..., Backend]
BACKENDS: dict[str, Factory] = {}
OPTIONS: dict[str, type[BaseModel]] = {}  # each backend's options, where it declares them


def register(name: str, factory: Factory, options: type[BaseModel] | None = None) -> None:
    BACKENDS[name] = factory
    if options is not None:
        OPTIONS[name] = options


def check(name: str, options: dict[str, Any]) -> None:
    """Raise ValueError if *options* are not what backend *name* takes (unknown keys included)."""
    if name in OPTIONS:
        try:
            OPTIONS[name].model_validate(options)
        except ValueError as exc:
            raise ValueError(f'backend {name} options: {exc}') from exc


def create(name: str, **options: Any) -> Backend:
    if name not in BACKENDS:
        raise ValueError(f'unknown backend {name!r}; known: {", ".join(sorted(BACKENDS))}')
    return BACKENDS[name](**options)


register('sim', SimBackend, SimOptions)
register('mininet', MininetBackend, MininetOptions)

__all__ = [
    'BACKENDS',
    'OPTIONS',
    'Backend',
    'Capabilities',
    'Check',
    'Control',
    'ExecResult',
    'HttpResult',
    'check',
    'create',
    'register',
]
