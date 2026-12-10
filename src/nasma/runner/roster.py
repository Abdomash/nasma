"""The agents of an episode: who they are, where each sits in its team, and what it may touch.

A treatment says how the agents are made (``agents: single``, ``per_org`` or ``teams``). ``build``
turns that, the experiment's teams and the topology into one ``Member`` per agent. An organization's
own agent keeps the organization's name; the agents under it are paths (``ran/west/cluster-1``).

Three rules make a team: a node is listed under one agent, which operates it; nodes nobody lists
stay with the organization's own agent; and an agent asks the agents under it about their nodes,
unless its ``access`` lets it ``read`` them or ``write`` them itself. So every node has an agent that
can change it, and a scenario its owner can repair, the owner's team can repair.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from ..agents.channels.team import Place
from ..agents.teams import Team, TeamAgent
from ..environment.topology import NATIVE, Topology


@dataclass(frozen=True)
class Member:
    id: str
    org: str  # its organization (native: every organization)
    manager: str | None = None  # the agent above it
    team: tuple[str, ...] = ()  # the agents directly under it
    nodes: tuple[str, ...] = ()  # the nodes it operates itself
    below: tuple[str, ...] = ()  # the nodes of every agent under it
    access: str = 'none'  # what it may do on those: none, read or write

    @property
    def name(self) -> str:
        """What its manager calls it."""
        return self.id.rsplit('/', 1)[-1]

    @property
    def changes(self) -> tuple[str, ...]:
        """Every node it may change."""
        return self.nodes + (self.below if self.access == 'write' else ())

    @property
    def reads(self) -> tuple[str, ...]:
        """The nodes it may read but not change."""
        return self.below if self.access == 'read' else ()

    def describe(self) -> str:
        """One line for a person: what it operates, whom it manages and what it may do there."""
        parts = [f'operates {" ".join(self.nodes)}'] if self.nodes else []
        if self.team:
            verb = {'read': 'reads', 'write': 'may change', 'none': 'does not see'}[self.access]
            parts.append(f'manages {", ".join(t.rsplit("/", 1)[-1] for t in self.team)}; {verb} {" ".join(self.below)}')
        return '; '.join(parts)


def build(agents: str, teams: Mapping[str, Team] | None, topology: Topology) -> list[Member]:
    """Every agent of an episode, each manager before the agents under it; ValueError for a team that does not fit."""
    if agents == 'single':
        return [Member(id=NATIVE, org=NATIVE, nodes=tuple(topology.operated(NATIVE)))]
    teams = teams or {} if agents == 'teams' else {}
    operating = topology.operating_orgs()
    if unknown := sorted(set(teams) - set(operating)):
        raise ValueError(f'{", ".join(unknown)}: not an organization that operates nodes in {topology.name}')
    out: list[Member] = []
    for org in operating:
        out += _team(org, teams[org], topology) if org in teams else [Member(org, org, nodes=_nodes(topology, org))]
    ids = [m.id for m in out]
    if repeated := sorted({i for i in ids if ids.count(i) > 1}):
        raise ValueError(f'two agents would be called {", ".join(repeated)}; rename an organization or an agent')
    return out


def per_node(topology: Topology) -> dict[str, Team]:
    """The team that puts an agent on every node, in each organization with more than one."""
    return {
        org: Team(agents=[TeamAgent(name=n, nodes=[n]) for n in topology.operated(org)])
        for org in topology.operating_orgs()
        if len(topology.operated(org)) > 1
    }


def places(members: list[Member]) -> dict[str, Place]:
    """Where each agent sits in its team, as the team's messages need it."""
    by_id = {m.id: m for m in members}
    return {
        m.id: Place(
            org=m.org,
            manager=m.manager,
            team={by_id[t].name: t for t in m.team},
            operates={by_id[t].name: _duties(by_id[t]) for t in m.team},
            access=m.access,
        )
        for m in members
    }


def _duties(m: Member) -> str:
    """What an agent answers for, as its manager is told: the nodes it operates, and those of its own team."""
    parts = [f'operates {", ".join(m.nodes)}'] if m.nodes else []
    if m.below:
        parts.append(f'manages the agents that operate {", ".join(m.below)}')
    return '; '.join(parts)


def operators(members: list[Member]) -> dict[str, str]:
    """For each node, the agent that operates it."""
    return {n: m.id for m in members for n in m.nodes}


def _nodes(topology: Topology, org: str) -> tuple[str, ...]:
    return tuple(topology.operated(org))


def _team(org: str, team: Team, topology: Topology) -> list[Member]:
    mine = topology.operated(org)
    listed: dict[str, str] = {}  # node -> the agent it is listed under
    out: dict[str, Member] = {org: Member(org, org)}  # the organization's own agent first, filled in at the end

    def add(agent: TeamAgent, manager: str) -> tuple[str, ...]:
        """Add *agent* and everyone under it; return the nodes they operate."""
        id_ = f'{manager}/{agent.name}'
        for n in agent.nodes:
            if n not in topology.nodes:
                raise ValueError(f'{id_}: no node {n!r} in {topology.name}')
            if n not in mine:
                raise ValueError(f'{id_}: {n} is not a node {org} operates')
            if n in listed:
                raise ValueError(f'{n} is listed under {listed[n]} and under {id_}; one agent operates a node')
            listed[n] = id_
        out[id_] = Member(id_, org)  # holds its place, before the agents under it
        below = tuple(n for a in agent.agents for n in add(a, id_))
        team_ids = tuple(f'{id_}/{a.name}' for a in agent.agents)
        out[id_] = Member(id_, org, manager, team_ids, tuple(agent.nodes), _ordered(below, mine), agent.access)
        return (*agent.nodes, *below)

    below = tuple(n for a in team.agents for n in add(a, org))
    kept = tuple(n for n in mine if n not in listed)  # nobody listed these: the organization's own agent keeps them
    out[org] = Member(
        org, org, None, tuple(f'{org}/{a.name}' for a in team.agents), kept, _ordered(below, mine), team.access
    )
    return list(out.values())


def _ordered(nodes: tuple[str, ...], order: list[str]) -> tuple[str, ...]:
    return tuple(n for n in order if n in nodes)
