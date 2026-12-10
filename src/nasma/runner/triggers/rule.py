"""A rule: on an event, if conditions hold, page someone with some text.

    {on: fault, to: core, when: {delay_s: 60, unless: recovered}, say: 'Still down after a minute.'}

- ``on``: the event (a source in ``SOURCES``);
- ``to``: organizations by name or position (``@customer-edge``), a field of the event
  (``{org}``: the organization an alert names), or ``all``;
- ``when``: ``delay_s`` (wait after the event, then check the rest), ``unless: recovered``,
  ``once``, and any of the event's fields (``node: t1``, ``from: transport``) to match;
- ``say``: a template over the event's fields, ``{to}`` and the topology's variables, or
  ``ticket``: the recipient's ticket template from the topology. A ``fault`` event's fields
  are ground truth: they may route and match a page, but ``nasma plan`` refuses a page that says them.
"""

import asyncio
from string import Formatter
from typing import Any, Literal

from pydantic import ConfigDict, Field

from ...environment.faults import variables
from ...environment.topology import Topology
from ...telemetry import Event
from .base import Events, Pager, Trigger, TriggerParams
from .sources import SOURCES, Fields, Source

ALL = 'all'


class When(TriggerParams):
    model_config = ConfigDict(extra='allow')  # the rest: event fields to match
    delay_s: float = Field(default=0, ge=0, description='wait this long after the event, then check the rest')
    unless: Literal['recovered'] | None = Field(
        default=None, description="recovered: skip if every workload's latest transaction since the event succeeded"
    )
    once: bool = Field(default=False, description='page at most once')

    @property
    def matches(self) -> dict[str, str | list[str]]:
        return dict(self.model_extra or {})


class RuleParams(TriggerParams):
    on: str = Field(description='the event: ' + ', '.join(SOURCES))
    to: str | list[str] | None = Field(
        default=None,
        description='organizations, @customer-edge, @service, an event field such as {org}, or all '
        '(default for alert: {org})',
    )
    when: When = Field(default_factory=When, description='conditions, all of which must hold')
    say: str | None = Field(
        default=None, description="template over the event's fields, {to} and topology variables; or ticket"
    )
    quiet_s: float = Field(
        default=120, description='alert: stop waiting once agents are idle and none came for this long'
    )
    name: str | None = Field(default=None, description='recorded as the trigger kind (default: ticket or the event)')


def placeholders(template: str) -> list[str]:
    return [f for _, f, _, _ in Formatter().parse(template.replace('${', '{')) if f is not None]


def render(template: str, values: dict[str, Any]) -> str:
    return template.replace('${', '{').format_map(values)


class Rule(Trigger):
    """On an event, if conditions hold, page someone. The default trigger kind, e.g. `{on: alert, to: core}`."""

    kind = 'rule'
    Params = RuleParams

    def __init__(self, params: dict[str, Any], pager: Pager):
        super().__init__(params, pager)
        self.rule = self.as_rule(self.params)
        self.source = _validate(self.rule, pager.topology)
        self.name = self.rule.name or ('ticket' if self.rule.say == 'ticket' else self.rule.on)
        self.pending: list[asyncio.Task[None]] = []  # pages on their way
        self.events: Events | None = None
        self.seen, self.expected = 0, 0

    @classmethod
    def as_rule(cls, params: Any) -> RuleParams:
        """The rule these parameters mean (shorthand kinds translate their own parameters)."""
        return params

    @classmethod
    def check(cls, params: dict[str, Any], topology: Topology) -> None:
        rule = cls.as_rule(cls.Params.model_validate(params))
        source = _validate(rule, topology)
        if rule.say != 'ticket' and (
            told := [n for n in placeholders(rule.say or source.say) if n in source.ground_truth]
        ):
            raise ValueError(
                f'say: {", ".join(f"{{{n}}}" for n in told)} would tell the agent the fault itself '
                '(its name, owner or node), which no operator is told; say what they would see instead'
            )

    def adjust(self, fields: Fields) -> Fields:
        """The event's fields, as this rule uses them."""
        return fields

    # ---- who and what -----------------------------------------------------------------------------
    def _routes(self) -> list[str]:
        to = self.rule.to if self.rule.to is not None else '{org}'
        return [to] if isinstance(to, str) else to

    def _recipients(self, fields: Fields) -> list[str]:
        orgs: list[str] = []
        for route in self._routes():
            if route == ALL:
                orgs += self.pager.agents
            elif route.startswith('{'):
                orgs.append(str(fields.get(route.strip('{}'), '')))
            else:
                orgs.append(self.pager.topology.resolve_org(route))
        seen = {self.pager.agent_for(str(fields['from']))} if fields.get('from') else set()  # never page oneself
        out = []
        for org in orgs:  # one page per agent: the native agent once, for every organization
            if (agent := self.pager.agent_for(org)) not in seen:
                seen.add(agent)
                out.append(org)
        return out

    def _text(self, fields: Fields, org: str) -> str:
        values = {**variables(self.pager.topology), **fields, 'to': org}
        if self.rule.say == 'ticket':
            return render(self.pager.topology.orgs[org].ticket, {**values, 'org': org})
        return render(self.rule.say or self.source.say, values)

    def expect(self, agent: str) -> str | None:
        pager, routes = self.pager, self._routes()
        anyone = any(r == ALL or r.startswith('{') for r in routes)
        orgs = set() if anyone else {pager.topology.resolve_org(r) for r in routes}
        if agent in pager.agents:  # an organization's own agent, or the one for all
            reached = anyone or agent in {pager.agent_for(o) for o in orgs}
        else:  # an agent in a team: only a page about a node it operates comes to it
            operates = agent in pager.operators.values()
            reached = self.source.to_operator and operates and (anyone or agent.split('/')[0] in orgs)
        if reached:
            return 'Customers may file tickets with you.' if self.rule.say == 'ticket' else self.source.expect
        return None

    def _matches(self, fields: Fields) -> bool:
        for key, want in self.rule.when.matches.items():
            if str(fields.get(key)) not in ([want] if isinstance(want, str) else [str(w) for w in want]):
                return False
        return True

    # ---- running ----------------------------------------------------------------------------------
    async def run(self, pager: Pager) -> None:
        source, rule = self.source, self.rule
        expected = self.expected = source.expected(pager) if source.waits == 'all' else 0
        waiting = not (source.waits == 'no' or (source.waits == 'all' and expected == 0))
        if not waiting:
            self.hold.release()  # only the agents cause these: the episode need not wait for them
        events = self.events = pager.events(source.event)
        pending = self.pending
        seen, paged, last = 0, False, pager.bus.now()
        try:
            while not pager.stopped and not (source.waits == 'all' and seen >= expected):
                event = await events.next(timeout=0.25)
                if event is None:
                    quiet = (
                        not pager.due
                        and pager.coordinator.quiet()
                        and pager.bus.now() - max(last, pager.landed) >= rule.quiet_s * pager.pace
                    )
                    if source.waits == 'quiet' and quiet:
                        break
                    continue
                seen, last = seen + 1, pager.bus.now()
                self.seen = seen
                fields = source.read(event, pager)
                if fields is None or not self._matches(fields) or (rule.when.once and paged):
                    continue
                paged = True
                self.hold.acquire()  # now, so the episode cannot end before the page goes out
                pending.append(asyncio.create_task(self._page(pager, event, self.adjust(fields))))
        finally:
            events.close()
            if waiting:
                self.hold.release()  # nothing more will come; pages still due hold the episode themselves
        await asyncio.gather(*pending)

    def settled(self) -> bool:
        if self.events is None or (self.source.waits == 'all' and self.seen < self.expected):
            return False  # not running yet, or the runner's events it waits for are still to come
        if self.source.waits == 'quiet' and (self.events.pending or not self.events.queue.empty()):
            return False  # an alert came that it has not handled yet
        return all(t.done() for t in self.pending)  # a page still due, even one a recovery may cancel

    async def _page(self, pager: Pager, event: Event, fields: Fields) -> None:
        try:
            delay = self.rule.when.delay_s - (pager.bus.now() - event.t) / pager.pace
            if delay > 0 and not await pager.sleep(delay):
                return
            if self.rule.when.unless == 'recovered' and _recovered(pager, since=event.t):
                return
            extra = {'cause': event.id, **({'observation': fields['observation']} if 'observation' in fields else {})}
            nodes = (fields.get('nodes') or []) if self.source.to_operator else []
            for org in self._recipients(fields):
                for to in pager.agents_about(org, nodes):
                    pager.page(self.name, org, self._text(fields, org), to=to, **extra)
        finally:
            self.hold.release()


def _recovered(pager: Pager, since: float) -> bool:
    """Every workload's latest transaction since *since* succeeded."""
    latest: dict[str, bool] = {}
    for e in pager.bus.history:
        if e.kind == 'workload.sample' and e.t >= since:
            latest[e.source] = bool(e.data.get('success')) and bool(e.data.get('content_correct', True))
    return bool(latest) and all(latest.values())


def _validate(rule: RuleParams, topology: Topology) -> Source:
    """The rule's source; ValueError for anything that would only fail mid-episode."""
    if rule.on not in SOURCES:
        raise ValueError(f'on: unknown event {rule.on!r}; known: {", ".join(SOURCES)}')
    source = SOURCES[rule.on]
    fields = set(source.fields)

    def field(name: str, where: str) -> None:
        if name not in fields:
            raise ValueError(f'{where}: {rule.on} events have no {{{name}}}; they have {", ".join(source.fields)}')

    if rule.to is None and 'org' not in fields:
        raise ValueError(f'to: required for on: {rule.on}')
    for route in [rule.to] if isinstance(rule.to, str) else rule.to or []:
        if route.startswith('{'):
            field(route.strip('{}'), 'to')
        elif route != ALL:
            topology.resolve_org(route)
    for key in rule.when.matches:
        field(key, 'when')
    if rule.say == 'ticket':
        if rule.on != 'break':
            raise ValueError('say: ticket needs on: break (a ticket reports what broke)')
        return source
    known = fields | {'to'} | set(variables(topology))
    for name in placeholders(rule.say or source.say):
        if name not in known:
            raise ValueError(f'say: no {{{name}}}; known: {", ".join(sorted(known))}')
    return source
