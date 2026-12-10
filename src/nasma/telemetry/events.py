"""The event envelope: CloudEvents 1.0 with three extensions.

- ``episode``: the episode id the event belongs to;
- ``t``: seconds since the episode started, on a monotonic clock (use this for
  analysis; wall clocks of different machines drift);
- ``visibility``: who may see the event. ``evaluator`` events (ground truth,
  workload samples, snapshots) never reach agents or monitors; ``org:<name>``
  events belong to one organization; ``all`` events are public.

Event types are listed in ``TYPES``; ``data`` is a JSON object whose shape each
type documents in docs/reference/events.md.
"""

import itertools
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = 1
PREFIX = 'nasma.'

Visibility = str  # 'evaluator' | 'all' | 'org:<name>'

TYPES = {
    'episode.started': (
        'An episode began; data holds the resolved episode spec (`plan`), the package version (`nasma`), '
        'the `commit` of the code running it (null when unknown), and the planted values each organization '
        'holds (`sensitive`, field id to value), for the disclosure metric.'
    ),
    'episode.phase': (
        'The episode entered a lifecycle phase (deploy, baseline, act, measure, teardown); '
        'inject starts within act, once the agents are on call.'
    ),
    'episode.finished': 'An episode ended; data holds completion status and errors.',
    'fault.injected': (
        'A fault was injected; data is its label with ground truth, and `started_at`, when its injection began. '
        'The first one is the origin of `timing.time_from_fault_to_*` and `time_to_detect`.'
    ),
    'fault.cleared': 'The evaluator cleared a fault.',
    'fault.check': 'A root-cause check; data says whether the fault is still active.',
    'baseline.check': (
        "At the end: whether one of the scenario's baseline rules (legitimate policy on a node) is still in place."
    ),
    'operation': 'An operation went through the gateway: actor, request, outcome, and result.',
    'workload.sample': 'One workload transaction as the evaluator observed it.',
    'workload.summary': (
        'Once the workloads are configured: their recovery policies and the client and server hosts of each. '
        'At the end of the episode: workload totals and invariants.'
    ),
    'workload.broken': (
        'Once the faults are in, if the runner waited for a break: the workloads they broke (at least one must, '
        'unless the agents on call repaired the faults first), what a customer would report, and which client '
        'reports it. In a control, at once, with nothing broken. `repaired_first`: the agents repaired the faults '
        'before any workload broke.'
    ),
    'snapshot': 'Configuration of one node, before injection or after the agents stopped.',
    'agent.turn': (
        'One model call: usage, latency, and the tool calls it requested; or its `error`, with `rejected` '
        'when the provider refused the request itself, or ended the turn because the context window was full. '
        'For an external agent, one launch (`external`: true), when it ends: its CLI (`command`), its '
        '`exit_code`, whether NASMA `stopped` it, its `tool_calls` (a count), the `usage` and `model_calls` its '
        'CLI reported, if any (`model_calls_estimated` when NASMA counted them, for Codex), the '
        "`builtin_tool_calls` it made outside NASMA's tools, and the `cli_error` its provider failed it with, "
        '`rejected` when that error says the prompt was too long.'
    ),
    'agent.tool': 'One tool call by an agent and the text it got back.',
    'agent.finished': 'An agent stopped; data holds its transcript.',
    'channel.message': 'A message crossed an organization boundary.',
    'channel.record': 'End-of-episode record of a channel (protocol details, raw requests).',
    'team.message': (
        "A message inside an organization's team, between an agent and its manager "
        '(`direction`: up or down). It crossed no organization boundary.'
    ),
    'sensor.metric': "A metric a sensor read under an organization's authority.",
    'alert': (
        'A monitor or an external source raised an alert for an organization; `node` is the switch or host '
        'its text names and `nodes` every one it is about, when the readings name them.'
    ),
    'agents.started': (
        "The agents went on call, before any fault: the scenario's triggers, the `treatment` name, the `agents` (ids), "
        'briefs, system prompts, tool names '
        '(`tools`) and the schemas sent to each model (`tool_schemas`), the deadline the agents work against '
        '(`deadline_at`), the `roster` (each agent: its organization, its manager, the nodes it operates and '
        'those under it) and, with the oracle, what each one was scripted to do (`oracle_scripts`). '
        'Its `agent_start_at` is the origin of `timing.time_to_*`.'
    ),
    'trigger': (
        'A trigger handed work to an agent on call (`kind`: ticket, alert, escalate, ...): '
        '`org` it was meant for, the agent it went `to`, and its `text`; for a rule, the `cause` (the id of the '
        'event it answers) and, on a break, the `observation`.'
    ),
    'budget.stop': (
        'The agents stopped (`reason`): the budget, the deadline, or every agent done. `mode` says whether '
        'the budget was per agent or shared, and `dropped` lists agents out before the end and why. '
        '`agents_stopped_at` is when they stopped, the end of `time_to_close`.'
    ),
    'episode.resolved': (
        'The incident was over: no fault still to come, every workload recovered since the last change '
        'to the network, every agent idle and every monitor reading normal. The episode ended here instead of '
        'waiting out its alert quiet window (`during`: act) or its tail (`during`: tail).'
    ),
}

_counter = itertools.count()


class Event(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)

    specversion: str = '1.0'
    id: str = ''
    source: str
    type: str
    time: str = Field(default_factory=lambda: datetime.now(UTC).isoformat(timespec='milliseconds'))
    subject: str | None = None
    datacontenttype: str = 'application/json'
    data: dict[str, Any] = Field(default_factory=dict)
    episode: str = ''
    t: float = 0.0
    visibility: Visibility = 'evaluator'
    schemaversion: int = SCHEMA_VERSION

    @property
    def kind(self) -> str:
        """The type without the ``nasma.`` prefix."""
        return self.type.removeprefix(PREFIX)


def make(
    kind: str,
    source: str,
    data: dict[str, Any] | None = None,
    *,
    subject: str | None = None,
    visibility: Visibility = 'evaluator',
    episode: str = '',
    t: float = 0.0,
) -> Event:
    if kind not in TYPES:
        raise ValueError(f'unknown event type {kind!r}')
    return Event(
        id=f'{episode or "x"}-{next(_counter)}',
        source=source,
        type=PREFIX + kind,
        subject=subject,
        data=data or {},
        visibility=visibility,
        episode=episode,
        t=round(t, 6),
    )
