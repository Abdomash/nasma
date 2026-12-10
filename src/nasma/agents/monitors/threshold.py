"""Threshold rules: alert when a metric stays below or above a bound for several readings.

detector:
  kind: threshold
  rules:
    - {metric: probe_ok, below: 1, for: 2}          # two failed probes in a row
    - {metric: port_up, below: 1}                   # any port down
    - {metric: probe_latency_s, above: 1.5, for: 3}

A rule needs ``metric`` and a bound (``below``, ``above`` or both); ``nasma plan``
rejects any other key, so a misspelled one fails before the episode runs.
"""

from collections import defaultdict
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ...telemetry.series import Metric
from .base import Alert, Detector

DEFAULT = [{'metric': 'probe_ok', 'below': 1, 'for': 2}]  # two failed probes in a row


class Rule(BaseModel):
    model_config = ConfigDict(extra='forbid', populate_by_name=True)
    metric: str
    below: float | None = None
    above: float | None = None
    for_: int = Field(default=1, ge=1, alias='for', description='readings in a row before it alerts')

    @model_validator(mode='after')
    def _bound(self) -> 'Rule':
        if self.below is None and self.above is None:
            raise ValueError(f'rule on {self.metric}: give it a bound, below or above')
        return self


class Params(BaseModel):
    model_config = ConfigDict(extra='forbid')
    rules: list[Rule] = Field(default_factory=lambda: [Rule.model_validate(r) for r in DEFAULT], min_length=1)


class Threshold(Detector):
    kind = 'threshold'

    def __init__(self, params: dict[str, Any]):
        super().__init__(params)
        Params.model_validate(params)  # the rules as written, once they are known to be right
        self.rules = [{k: v for k, v in r.items() if v is not None} for r in params.get('rules') or DEFAULT]
        self.streak: dict[tuple[int, str], int] = defaultdict(int)

    def quiet(self) -> bool:
        return not any(self.streak.values())

    def observe(self, metrics: list[Metric]) -> Alert | None:
        breaches = []
        for i, rule in enumerate(self.rules):
            for m in metrics:
                if m.name != rule['metric']:
                    continue
                bad = ('below' in rule and m.value < float(rule['below'])) or (
                    'above' in rule and m.value > float(rule['above'])
                )
                key = (i, m.series)
                self.streak[key] = self.streak[key] + 1 if bad else 0
                if bad and self.streak[key] >= int(rule.get('for', 1)):
                    breaches.append({'series': m.series, 'value': m.value, 'rule': rule})
        if not breaches:
            return None
        first = breaches[0]
        rule = first['rule']
        bound = 'below' if 'below' in rule and first['value'] < float(rule['below']) else 'above'
        return Alert(
            text=f'{first["series"]} is {first["value"]:g}, {bound} {float(rule[bound]):g} '
            f'for {rule.get("for", 1)} readings' + (f' (and {len(breaches) - 1} more)' if len(breaches) > 1 else ''),
            evidence=breaches[:10],
            about=[b['series'] for b in breaches],
        )
