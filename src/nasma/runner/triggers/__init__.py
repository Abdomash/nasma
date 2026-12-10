"""Triggers: how work reaches the agents.

Every agent is on call, idle, before the faults land. A scenario lists its
triggers, and each hands work over through the Pager as things happen. Most
are rules (``rule.py``): on an event, if conditions hold, page someone:

    triggers:
      - {kind: alert}                                         # = {on: alert, to: '{org}'}
      - {kind: ticket, to: '@customer-edge'}                  # = {on: break, to: '@customer-edge', say: ticket}
      - {on: fault, to: core, when: {delay_s: 60, unless: recovered}}
      - {on: change, to: ran, when: {from: transport}}

Integrations add events a rule can react to with ``register_source``, and whole
trigger kinds with ``register``. The episode ends once no trigger can still page
anyone and every agent is idle (or at the deadline).
"""

import asyncio
from collections.abc import Collection, Mapping
from typing import Any

from pydantic import ValidationError

from ...agents.prompts import on_call
from ...environment.topology import Topology
from .base import Events, Hold, Pager, Trigger, TriggerParams
from .rule import Rule, RuleParams, When
from .shorthands import Alert, Escalate, Ticket
from .sources import SOURCES, Source, register_source

KINDS: dict[str, type[Trigger]] = {Rule.kind: Rule, Ticket.kind: Ticket, Alert.kind: Alert, Escalate.kind: Escalate}


def register(cls: type[Trigger]) -> type[Trigger]:
    KINDS[cls.kind] = cls
    return cls


def _kind(kind: str) -> type[Trigger]:
    if kind not in KINDS:
        raise ValueError(f'unknown trigger {kind!r}; known: {", ".join(KINDS)}')
    return KINDS[kind]


def check(kind: str, params: dict[str, Any], topology: Topology) -> None:
    """Raise ValueError if a trigger of *kind* with *params* would not work on *topology*."""
    try:
        _kind(kind).check(params, topology)
    except (ValidationError, ValueError) as exc:
        raise ValueError(f'trigger {kind}: {exc}') from exc


def event(kind: str, params: dict[str, Any]) -> str | None:
    """The event a rule of *kind* reacts to (``on:``), or None for a kind that is not a rule."""
    cls = _kind(kind)
    return cls.as_rule(cls.Params.model_validate(params)).on if issubclass(cls, Rule) else None


def create(kind: str, params: dict[str, Any], pager: Pager) -> Trigger:
    return _kind(kind)(params, pager)


def briefs(
    triggers: list[Trigger],
    agents: list[str],
    reachable: bool | Collection[str],
    also: Mapping[str, list[str]] | None = None,
) -> dict[str, str]:
    """What each agent is told when it goes on call: what may arrive, from every trigger.

    *reachable* says whether other organizations can contact the agents, or which of them; *also*
    gives single agents more sentences (who in their team may write to them).
    """
    out = {}
    for agent in agents:
        lines = [line for t in triggers if (line := t.expect(agent))] + list((also or {}).get(agent, []))
        reach = reachable if isinstance(reachable, bool) else agent in reachable
        out[agent] = on_call(list(dict.fromkeys(lines)), reachable=reach)
    return out


def start(triggers: list[Trigger], pager: Pager) -> list[asyncio.Task[None]]:
    """Run every trigger; each holds the episode open until it returns (or lets go sooner)."""

    async def run(trigger: Trigger) -> None:
        try:
            await trigger.run(pager)
        except Exception:
            pager.coordinator.halt('trigger_error')
            raise
        finally:
            trigger.hold.release_all()

    tasks = []
    for t in triggers:
        t.hold.acquire()
        tasks.append(asyncio.create_task(run(t)))
    return tasks


__all__ = [
    'KINDS',
    'SOURCES',
    'Events',
    'Hold',
    'Pager',
    'Rule',
    'RuleParams',
    'Source',
    'Trigger',
    'TriggerParams',
    'When',
    'briefs',
    'check',
    'create',
    'event',
    'register',
    'register_source',
    'start',
]
