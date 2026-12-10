"""Detectors by kind."""

from typing import Any

from pydantic import ValidationError

from .base import Alert, Detector
from .threshold import Threshold
from .zscore import ZScore

KINDS: dict[str, type[Detector]] = {Threshold.kind: Threshold, ZScore.kind: ZScore}


def register(cls: type[Detector]) -> type[Detector]:
    KINDS[cls.kind] = cls
    return cls


def create(spec: dict[str, Any]) -> Detector:
    kind = spec.get('kind', 'threshold')
    if kind not in KINDS:
        raise ValueError(f'unknown detector {kind!r}; known: {", ".join(KINDS)}')
    try:
        return KINDS[kind]({k: v for k, v in spec.items() if k != 'kind' and v is not None})  # null: the default
    except ValidationError as exc:  # one line, for nasma plan
        wrong = '; '.join(f'{".".join(map(str, e["loc"])) or "(top level)"}: {e["msg"]}' for e in exc.errors())
        raise ValueError(f'{kind} detector: {wrong}') from None


__all__ = ['KINDS', 'Alert', 'Detector', 'create', 'register']
