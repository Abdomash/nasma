"""The common rules by name: ``{kind: ticket, to: ran}`` instead of ``{on: break, to: ran, say: ticket}``."""

from typing import Any

from pydantic import AliasChoices, Field

from ...environment.faults import substitute, variables
from .base import TriggerParams
from .rule import Rule, RuleParams, When
from .sources import Fields


class TicketParams(TriggerParams):
    to: str = Field(
        validation_alias=AliasChoices('to', 'org'),
        description='the organization the customer complains to, e.g. access or @customer-edge',
    )
    observation: str | None = Field(
        default=None, description="what the customer reports; ${variables} allowed (default: the workload's own words)"
    )


class Ticket(Rule):
    """A customer files a ticket with one organization once the faults break the service.

    The rule `{on: break, to: <to>, say: ticket}`.
    """

    kind = 'ticket'
    Params = TicketParams
    params: TicketParams

    @classmethod
    def as_rule(cls, params: Any) -> RuleParams:
        return RuleParams(on='break', to=params.to, say='ticket', name='ticket')

    def adjust(self, fields: Fields) -> Fields:
        if self.params.observation:
            return {**fields, 'observation': substitute(self.params.observation, variables(self.pager.topology))}
        return fields


class AlertParams(TriggerParams):
    quiet_s: float = Field(default=120, description='stop waiting once agents are idle and no alert came for this long')


class Alert(Rule):
    """Alerts (from our monitors or an integration's detectors) go to the organization they name as they fire.

    The rule `{on: alert, to: '{org}'}`.
    """

    kind = 'alert'
    Params = AlertParams

    @classmethod
    def as_rule(cls, params: Any) -> RuleParams:
        return RuleParams(on='alert', to='{org}', quiet_s=params.quiet_s, name='alert')


class EscalateParams(TriggerParams):
    to: str = Field(description='the organization paged, e.g. core or @service')
    delay_s: float = Field(gt=0, description='seconds after the first fault')
    text: str = Field(
        default='Escalation: customers are still affected. Investigate and fix problems within your domain.',
        description='what the page says',
    )


class Escalate(Rule):
    """If customers are still affected some time after the first fault, page another organization.

    The rule `{on: fault, to: <to>, when: {delay_s: <delay_s>, unless: recovered, once: true}, say: <text>}`.
    """

    kind = 'escalate'
    Params = EscalateParams

    @classmethod
    def as_rule(cls, params: Any) -> RuleParams:
        when = When(delay_s=params.delay_s, unless='recovered', once=True)
        return RuleParams(on='fault', to=params.to, when=when, say=params.text, name='escalate')

    def expect(self, agent: str) -> str | None:
        return 'Unresolved problems may be escalated to you.' if super().expect(agent) else None
