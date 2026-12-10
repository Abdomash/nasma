"""Treatments: who the agents are, what they may touch, and how they talk.

A treatment is configuration, not code::

    treatments:
      - native                                   # presets
      - independent
      - a2a
      - {name: direct, agents: per_org, channel: direct}
      - {name: a2a-shell, agents: per_org, channel: a2a, toolset: shell}
      - {name: a2a-claude-code, agents: per_org, channel: a2a, agent: external, command: [...]}
      - {name: a2a-teams, agents: teams, channel: a2a}

``agents: single`` is one agent with every organization's authority (native);
``per_org`` is one agent per operating organization; ``teams`` gives each
organization the team the experiment describes::

    teams:
      ran:                                       # ran's own agent manages the agents below
        agents:
          - {name: cluster-a, nodes: [g1, b1]}
          - name: east
            agents:
              - {name: cluster-b, nodes: [g2, b2]}

An agent operates the nodes listed for it. To learn about or change a node of an
agent under it, it asks that agent (``access: read`` lets it read those nodes
itself, ``access: write`` change them too). Nodes nobody lists stay with the
organization's own agent, and an organization without an entry has one agent.
"""

import re
import string
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer, model_validator

from ..telemetry.metrics import cli_model
from .models.base import Prices

# What an external agent's command can name in braces (see external.ExternalAgent).
PLACEHOLDERS = ('brief', 'system', 'system_file', 'mcp_url', 'mcp_config', 'workdir', 'org', 'agent')
TWICE = '{{ or }}'
Access = Literal['read', 'write', 'none']
ACCESS = 'what it may do on the nodes of the agents under it: read, write or none'
# A treatment env name with a credential word as a part (between underscores): its literal value is left
# out of what is recorded. Whole parts, so settings such as MAX_THINKING_TOKENS stay recorded.
CREDENTIAL = re.compile(r'(?:^|_)(?:KEY|APIKEY|TOKEN|SECRET|PASSWORD|CREDENTIALS?)(?:_|$)', re.I)
UNRECORDED = '(literal, not recorded)'


def recorded_env(env: dict[str, str]) -> dict[str, str]:
    """*env* as recorded: a literal value under a credential name is replaced by a note."""
    return {
        k: UNRECORDED if isinstance(v, str) and v and not v.startswith('env:') and CREDENTIAL.search(k) else v
        for k, v in env.items()
    }


def _distinct(agents: list['TeamAgent']) -> None:
    names = [a.name for a in agents]
    if repeated := sorted({n for n in names if names.count(n) > 1}):
        raise ValueError(f'two agents named {", ".join(repeated)} next to each other')


class TeamAgent(BaseModel):
    """One agent of a team, under the organization's own agent or under another agent."""

    model_config = ConfigDict(extra='forbid')
    name: str = Field(pattern=r'^[A-Za-z0-9_.-]+$', description='its name, unlike those of the agents beside it')
    nodes: list[str] = Field(default_factory=list, description='the nodes it operates')
    access: Access = Field(default='none', description=ACCESS + '; only for an agent that has agents')
    agents: list['TeamAgent'] = Field(default_factory=list, description='the agents under it')

    @model_validator(mode='after')
    def _check(self) -> 'TeamAgent':
        if self.name == 'manager':
            raise ValueError('manager is how an agent addresses the one above it, so no agent can have that name')
        if not self.nodes and not self.agents:
            raise ValueError(f'{self.name}: give it nodes, agents or both')
        if self.access != 'none' and not self.agents:
            raise ValueError(f'{self.name}: access is about the agents under it, and it has none')
        _distinct(self.agents)
        return self


class Team(BaseModel):
    """An organization's team: the agents under the organization's own agent."""

    model_config = ConfigDict(extra='forbid')
    access: Access = Field(default='none', description="the organization's own agent: " + ACCESS)
    agents: list[TeamAgent] = Field(min_length=1, description="the agents under the organization's own agent")

    @model_validator(mode='after')
    def _check(self) -> 'Team':
        _distinct(self.agents)
        return self


class Treatment(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str
    agents: Literal['single', 'per_org', 'teams'] = Field(
        default='per_org',
        description="single: one agent with every organization's authority; per_org: one each; "
        "teams: each organization's team, from the experiment's teams",
    )
    channel: str = Field(default='none', description='none, direct, a2a, or a registered channel')
    toolset: Literal['typed', 'shell'] = Field(
        default='typed', description='typed operations, or raw commands (Mininet)'
    )
    agent: Literal['harness', 'external'] = Field(
        default='harness', description='our loop, or an outside agent over MCP'
    )
    command: list[str] = Field(
        default_factory=list,
        description='external agents: argv, with {brief}, {system}, {system_file}, {mcp_url}, {mcp_config}, '
        '{workdir}, {org} and {agent}; a literal brace is written twice',
    )
    commands: dict[str, list[str]] = Field(
        default_factory=dict,
        description='external agents: the command of each organization named here, in place of command',
    )
    env: dict[str, str] = Field(
        default_factory=dict,
        description='external agents: variables for the command; a value env:NAME is read from the environment '
        'or .env when the agent starts, and any other value is recorded with the plan unless a part of its name '
        'is KEY, TOKEN, SECRET, PASSWORD or CREDENTIAL',
    )
    price_usd_per_million_tokens: dict[str, Prices | Literal['openrouter']] = Field(
        default_factory=dict,
        description='external agents: prices by the model the commands name with --model or -m (Claude Code, '
        "Codex), in place of the cost the CLI reports; openrouter: OpenRouter's, fetched when the run starts",
    )

    @field_serializer('env', when_used='json')
    def _recorded_env(self, env: dict[str, str]) -> dict[str, str]:
        # only in JSON (plan.json, events, experiment.json): the episode id hashes the env as written
        return recorded_env(env)

    @model_validator(mode='after')
    def _check(self) -> 'Treatment':
        external = {'command': self.command, 'commands': self.commands, 'env': self.env}
        if self.agent != 'external' and (given := [k for k, v in external.items() if v]):
            raise ValueError(f'{self.name}: {", ".join(given)} only for agent: external')
        if self.agent != 'external' and self.price_usd_per_million_tokens:
            raise ValueError(f'{self.name}: price_usd_per_million_tokens only for agent: external')
        if self.agent == 'external' and not self.command and not self.commands:
            raise ValueError(f'{self.name}: an external agent needs a command (or commands)')
        commands = [c for c in [self.command, *self.commands.values()] if c]
        for part in (p for c in commands for p in c):
            _placeholders(self.name, part)
        if prices := self.price_usd_per_million_tokens:
            named = {m for c in commands if (m := cli_model(c))}
            if unknown := sorted(set(prices) - named):
                raise ValueError(f'{self.name}: prices for {", ".join(unknown)}, which no command names')
            if unpriced := sorted(named - set(prices)):
                raise ValueError(f'{self.name}: no prices for {", ".join(unpriced)}, which a command names')
        return self


def _placeholders(treatment: str, part: str) -> None:
    """Refuse a command part that str.format cannot fill: an unknown name in braces, or a lone brace."""
    try:
        names = [name for _, name, _, _ in string.Formatter().parse(part) if name is not None]
    except ValueError as exc:
        raise ValueError(f'{treatment}: command part {part!r}: {exc}; write a literal brace twice ({TWICE})') from None
    if unknown := [n for n in names if n not in PLACEHOLDERS]:
        raise ValueError(
            f'{treatment}: command part {part!r} has {{{unknown[0]}}}, which is no placeholder '
            f'({", ".join(PLACEHOLDERS)}); write a literal brace twice ({TWICE})'
        )


PRESETS = {
    'native': Treatment(name='native', agents='single', channel='none'),
    'independent': Treatment(name='independent', agents='per_org', channel='none'),
    'a2a': Treatment(name='a2a', agents='per_org', channel='a2a'),
    'direct': Treatment(name='direct', agents='per_org', channel='direct'),
}


def resolve(value: str | dict | Treatment) -> Treatment:
    if isinstance(value, Treatment):
        return value
    if isinstance(value, str):
        if value not in PRESETS:
            raise ValueError(f'unknown treatment preset {value!r}; presets: {", ".join(PRESETS)}')
        return PRESETS[value]
    return Treatment.model_validate(value)
