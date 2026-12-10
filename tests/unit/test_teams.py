"""Teams: the agents inside an organization, from the experiment's config to who they are in an episode."""

import asyncio
import json

import pytest
import yaml
from pydantic import ValidationError
from typer.testing import CliRunner

from nasma.agents.channels import ChannelContext
from nasma.agents.channels.team import Place, TeamMessages
from nasma.agents.coordinator import Coordinator
from nasma.agents.prompts import system_prompt
from nasma.agents.teams import Team
from nasma.environment import topology as topo
from nasma.runner import roster, triggers
from nasma.runner.cli import app
from nasma.runner.config import Paths, plan
from nasma.telemetry import EventBus

from ..conftest import CONFIGS, ROOT
from .test_episodes import experiment_for, run_in  # noqa: F401

FABRIC = {'agents': [{'name': 'f1-agent', 'nodes': ['f1']}, {'name': 'f2-agent', 'nodes': ['f2']}]}
A2A_TEAMS = {'name': 'a2a-teams', 'agents': 'teams', 'channel': 'a2a'}
ALONE_TEAMS = {'name': 'independent-teams', 'agents': 'teams', 'channel': 'none'}


def members(small, teams) -> dict[str, roster.Member]:
    return {m.id: m for m in roster.build('teams', {o: Team.model_validate(t) for o, t in teams.items()}, small)}


# ---- who the agents are -------------------------------------------------------------------------
def test_a_team_puts_agents_under_the_organizations_own(small):
    team = members(small, {'fabric': FABRIC})
    assert list(team) == ['access', 'fabric', 'fabric/f1-agent', 'fabric/f2-agent', 'hosting', 'hosting_b']
    fabric, one = team['fabric'], team['fabric/f1-agent']
    assert fabric.team == ('fabric/f1-agent', 'fabric/f2-agent') and fabric.manager is None
    assert fabric.nodes == ('fmon',)  # nobody listed it, so the organization's own agent keeps it
    assert (fabric.access, fabric.changes, fabric.reads) == ('none', ('fmon',), ())  # it asks about what it manages
    assert (
        fabric.below == ('f1', 'f2')
        and fabric.describe() == 'operates fmon; manages f1-agent, f2-agent; does not see f1 f2'
    )
    reader = members(small, {'fabric': {**FABRIC, 'access': 'read'}})['fabric']  # read stays an opt-in
    assert (reader.changes, reader.reads) == (('fmon',), ('f1', 'f2'))
    assert (one.manager, one.name, one.changes, one.reads) == ('fabric', 'f1-agent', ('f1',), ())
    assert team['access'].nodes == ('a1', 'amon') and not team['access'].team  # no entry: one agent, as before
    assert roster.operators(list(team.values()))['f2'] == 'fabric/f2-agent'


def test_a_team_can_have_layers_and_a_manager_other_access(small):
    site = {'name': 'site', 'access': 'none', 'agents': [{'name': 'server', 'nodes': ['web']}]}
    team = members(small, {'hosting': {'access': 'write', 'agents': [site]}})
    assert team['hosting/site/server'].manager == 'hosting/site'
    assert (team['hosting'].nodes, team['hosting'].changes, team['hosting'].reads) == (('h1',), ('h1', 'web'), ())
    assert (team['hosting/site'].changes, team['hosting/site'].reads) == ((), ())  # access none: it only relays
    assert team['hosting'].describe() == 'operates h1; manages site; may change web'
    told = roster.places(list(team.values()))
    assert told['hosting'].operates == {'site': 'manages the agents that operate web'}  # not: site operates web
    assert told['hosting/site'].operates == {'server': 'operates web'}


def test_without_teams_the_agents_are_as_before(small):
    assert [m.id for m in roster.build('per_org', None, small)] == small.operating_orgs()
    assert [(m.id, m.nodes) for m in roster.build('single', None, small)] == [
        ('native', tuple(small.operated('native')))
    ]
    ignored = {'fabric': Team.model_validate(FABRIC)}  # the experiment has teams, this treatment does not use them
    assert [m.id for m in roster.build('per_org', ignored, small)] == small.operating_orgs()


def test_per_node_puts_an_agent_on_every_node(small):
    team = {m.id: m for m in roster.build('teams', roster.per_node(small), small)}
    assert [i for i in team if i.startswith('fabric')] == ['fabric', 'fabric/f1', 'fabric/f2', 'fabric/fmon']
    assert team['fabric'].nodes == () and team['fabric'].below == ('f1', 'f2', 'fmon') and team['fabric'].reads == ()
    chain = topo.from_dict(
        {
            'name': 'c',
            'generator': 'chain',
            'orgs': {o: {'description': o} for o in 'ab'},
            'params': {'orgs': ['a', 'b'], 'monitors': False},
        }
    )
    assert list(roster.per_node(chain)) == ['b']  # a operates one node: nothing to hand out


@pytest.mark.parametrize(
    ('teams', 'problem'),
    [
        ({'fabric': {'agents': [{'name': 'x', 'nodes': ['f9']}]}}, "no node 'f9'"),
        ({'fabric': {'agents': [{'name': 'x', 'nodes': ['a1']}]}}, 'a1 is not a node fabric operates'),
        ({'fabric': {'agents': [{'name': 'x', 'nodes': ['f1']}, {'name': 'y', 'nodes': ['f1']}]}}, 'f1 is listed'),
        (
            {'fabric': {'agents': [{'name': 'x', 'nodes': ['f1']}, {'name': 'x', 'nodes': ['f2']}]}},
            'two agents named x',
        ),
        ({'fabric': {'agents': [{'name': 'manager', 'nodes': ['f1']}]}}, 'no agent can have that name'),
        ({'fabric': {'agents': [{'name': 'x'}]}}, 'nodes, agents or both'),
        ({'fabric': {'agents': [{'name': 'x', 'nodes': ['f1'], 'access': 'write'}]}}, 'it has none'),
        ({'fabric': {'agents': [{'name': 'a/b', 'nodes': ['f1']}]}}, 'should match pattern'),
        ({'fabric': {'agents': [{'name': 'x', 'nodes': ['f1'], 'role': 'core'}]}}, 'Extra inputs'),
        ({'fabric': {'agents': []}}, 'at least 1 item'),
        ({'nobody': FABRIC}, 'nobody: not an organization'),
        ({}, 'no organization of small-tree gets a team'),
        ({'fabric': {'agents': [{'name': 'x', 'nodes': ['f1'], 'access': 'read'}]}}, 'it has none'),
    ],
)
def test_team_mistakes_fail_when_planning(teams, problem):
    with pytest.raises((ValueError, ValidationError), match=problem):
        plan(experiment_for(['client-prefix-acl'], [A2A_TEAMS], teams=teams), Paths(CONFIGS))


# ---- in the plan ----------------------------------------------------------------------------------
def test_teams_reach_only_the_episodes_whose_treatment_uses_them():
    paths = Paths(CONFIGS)
    (before,) = plan(experiment_for(['client-prefix-acl'], ['a2a']), paths)
    flat, team = plan(experiment_for(['client-prefix-acl'], ['a2a', A2A_TEAMS], teams={'fabric': FABRIC}), paths)
    assert flat.id == before.id and flat.teams is None  # adding teams to an experiment renames no other episode
    assert team.teams is not None and team.teams['fabric'].agents[0].name == 'f1-agent'
    other = {'fabric': {'agents': FABRIC['agents'][:1]}}
    assert plan(experiment_for(['client-prefix-acl'], [A2A_TEAMS], teams=other), paths)[0].id != team.id
    with pytest.raises(ValueError, match='agents: teams needs teams'):
        plan(experiment_for(['client-prefix-acl'], [A2A_TEAMS]), paths)


def test_a_plan_with_teams_reloads_as_it_was_written():
    from nasma.runner.config import EpisodePlan

    (e,) = plan(experiment_for(['client-prefix-acl'], [A2A_TEAMS], teams={'fabric': FABRIC}), Paths(CONFIGS))
    assert EpisodePlan.model_validate_json(e.model_dump_json()) == e  # plan.json says exactly what ran


def test_two_organizations_agents_cannot_share_an_id(small):
    renamed = small.model_copy(update={'orgs': {**small.orgs, 'fabric/f1': small.orgs['hosting_b']}})
    renamed.orgs.pop('hosting_b')
    renamed = renamed.model_copy(
        update={
            'switches': {
                n: s.model_copy(update={'org': 'fabric/f1'}) if s.org == 'hosting_b' else s
                for n, s in small.switches.items()
            },
            'hosts': {
                n: h.model_copy(update={'org': 'fabric/f1'}) if h.org == 'hosting_b' else h
                for n, h in small.hosts.items()
            },
        }
    )
    team = {'fabric': Team.model_validate({'agents': [{'name': 'f1', 'nodes': ['f1']}]})}
    with pytest.raises(ValueError, match='two agents would be called fabric/f1'):
        roster.build('teams', team, renamed)


def test_teams_by_preset_or_from_a_file(tmp_path):
    paths = Paths(CONFIGS)
    (preset,) = plan(experiment_for(['client-prefix-acl'], [A2A_TEAMS], teams='per_node'), paths)
    assert preset.teams is not None and [a.name for a in preset.teams['fabric'].agents] == ['f1', 'f2', 'fmon']
    file = tmp_path / 'split.yaml'
    file.write_text(yaml.safe_dump({'fabric': FABRIC}))
    (named,) = plan(experiment_for(['client-prefix-acl'], [A2A_TEAMS], teams=str(file)), paths)
    assert named.teams is not None and list(named.teams) == ['fabric']
    with pytest.raises(FileNotFoundError, match="no teams 'nowhere'"):
        plan(experiment_for(['client-prefix-acl'], [A2A_TEAMS], teams='nowhere'), paths)
    file.write_text(yaml.safe_dump([FABRIC]))  # a list, where organizations are expected
    with pytest.raises(ValueError, match='expected a mapping from organization'):
        plan(experiment_for(['client-prefix-acl'], [A2A_TEAMS], teams=str(file)), paths)


def test_plan_lists_the_agents_a_team_gives(monkeypatch):
    monkeypatch.chdir(ROOT)
    result = CliRunner().invoke(app, ['plan', 'oracle-sim-teams'])
    assert result.exit_code == 0, result.output
    lines = [line.split(None, 1) for line in result.output.splitlines()]
    assert ['teams', '(a2a-teams, independent-teams): 9 agents'] in lines and lines[-1] == ['9', 'episodes']
    assert ['fabric', 'manages probe, f1-agent, f2-agent; does not see f1 f2 fmon'] in lines
    assert ['access', 'operates amon; manages edge; does not see a1'] in lines
    assert ['hosting', 'operates h1; manages server; may change web'] in lines
    assert ['hosting_b', 'operates b1 bweb'] in lines  # no entry: one agent


# ---- inside a team ------------------------------------------------------------------------------
async def test_team_messages_go_between_an_agent_and_its_manager():
    c = Coordinator(['fabric', 'fabric/f1-agent', 'access'], max_calls=10, deadline_at=1e12)
    bus = EventBus('t')
    team = TeamMessages(
        {
            'fabric': Place(org='fabric', team={'f1-agent': 'fabric/f1-agent'}, operates={'f1-agent': 'f1'}),
            'fabric/f1-agent': Place(org='fabric', manager='fabric'),
            'access': Place(org='access'),  # an organization with one agent
        }
    )
    await team.start(ChannelContext(orgs=list(c.inbox), coordinator=c, bus=bus))
    assert 'Sent to f1-agent' in await team.tools('fabric').call(
        'message_team', {'to': 'f1-agent', 'text': 'look at f1'}
    )
    assert c.drain('fabric/f1-agent') == ['[team message from manager] look at f1']
    one = team.tools('fabric/f1-agent')
    assert 'Sent to manager' in await one.call('message_team', {'to': 'manager', 'text': 'fixed'})
    assert c.drain('fabric') == ['[team message from f1-agent] fixed']
    assert 'to must be one of manager' in await one.call('message_team', {'to': 'f2-agent', 'text': 'hello'})
    sent = [(e.data['sender'], e.data['recipient'], e.data['direction'], e.visibility) for e in bus.of('team.message')]
    assert sent == [
        ('fabric', 'fabric/f1-agent', 'down', 'org:fabric'),
        ('fabric/f1-agent', 'fabric', 'up', 'org:fabric'),
    ]
    assert not bus.of('channel.message')  # nothing crossed an organization boundary
    assert len(team.tools('access')) == 0 and team.prompt('access') == '' and team.expect('access') == []
    told = team.prompt('fabric')  # by default a manager asks the agent on a node, and is told whom to ask
    assert '- f1-agent: f1' in told and 'To learn about one or have it changed, ask the agent that operates it' in told
    for access, says in (('read', 'read their nodes but not change'), ('write', 'read and change their nodes')):
        place = Place(org='fabric', team={'f1-agent': 'fabric/f1-agent'}, operates={'f1-agent': 'f1'}, access=access)
        assert says in TeamMessages({'fabric': place}).prompt('fabric')
    assert 'Your manager is fabric' in team.prompt('fabric/f1-agent')
    assert team.expect('fabric/f1-agent') == ['Your manager may message you.']


def test_an_agent_in_a_team_is_told_its_place():
    told = system_prompt(
        org='fabric', org_description='the core', environment='E', channel='', team='T', name='f1-agent'
    )
    assert told.startswith('You are f1-agent, an autonomous operations agent of the fabric organization (the core)')
    assert "Only fabric's own agent" in told and 'tell your manager' in told and 'Working with others:\nT\n' in told
    manager = system_prompt(org='fabric', org_description='the core', environment='E', channel='C', team='T')
    assert 'you manage its operations team' in manager and 'Working with others:\nT\nC' in manager
    alone = system_prompt(org='fabric', org_description='the core', environment='E', channel='C')
    assert 'team' not in alone and 'Working with others:\nC' in alone  # one agent: as before


async def test_an_alert_about_a_node_goes_to_the_agent_that_operates_it(small):
    team = roster.build('teams', {'fabric': Team.model_validate(FABRIC)}, small)
    agents = [m.id for m in team]
    orgs = [m.id for m in team if m.manager is None]
    coordinator = Coordinator(agents, max_calls=10, deadline_at=1e12)
    bus = EventBus('t')
    pager = triggers.Pager(bus, coordinator, small, orgs, pace=0.01, operators=roster.operators(team))
    alert = triggers.create('alert', {'quiet_s': 1}, pager)
    ticket = triggers.create('ticket', {'to': 'fabric'}, pager)
    for node in ('f2', 'fmon', 'a1', None):  # an agent's node, the manager's own, another organization's, none
        bus.emit(
            'alert', 'monitor:fabric', {'org': 'fabric', 'text': f'about {node}', **({'node': node} if node else {})}
        )
    bus.emit('alert', 'monitor:fabric', {'org': 'fabric', 'text': 'a link, both', 'node': 'f1', 'nodes': ['f1', 'f2']})
    (task,) = triggers.start([alert], pager)
    await asyncio.sleep(0.3)
    for agent in agents:
        coordinator.drain(agent)
        coordinator.mark_idle(agent)
    await asyncio.wait_for(task, 3)
    pages = [(e.data['text'].split()[-1], e.data['org'], e.data['to']) for e in bus.of('trigger')]
    assert pages == [
        ('f2', 'fabric', 'fabric/f2-agent'),
        ('fmon', 'fabric', 'fabric'),
        ('a1', 'fabric', 'fabric'),
        ('None', 'fabric', 'fabric'),
        ('both', 'fabric', 'fabric/f1-agent'),  # about two nodes: the agent on each hears it
        ('both', 'fabric', 'fabric/f2-agent'),
    ]
    briefs = triggers.briefs(
        [alert, ticket], agents, reachable=orgs, also={'fabric/f2-agent': ['Your manager may message you.']}
    )
    assert 'tickets' in briefs['fabric'] and 'alerts' in briefs['fabric'] and 'contact you' in briefs['fabric']
    one = briefs['fabric/f2-agent']  # alerts about its node reach it; tickets and other organizations do not
    assert 'alerts' in one and 'manager may message' in one and 'tickets' not in one and 'contact you' not in one


def test_a_brief_promises_alerts_to_exactly_the_agents_that_can_get_them(small):
    relay = {'name': 'core', 'access': 'none', 'agents': FABRIC['agents']}  # a manager that operates nothing
    team = roster.build('teams', {'fabric': Team.model_validate({'agents': [relay]})}, small)
    orgs = [m.id for m in team if m.manager is None]
    coordinator = Coordinator([m.id for m in team], max_calls=10, deadline_at=1e12)
    pager = triggers.Pager(EventBus('t'), coordinator, small, orgs, operators=roster.operators(team))

    def told(kind, **rule):
        return {m.id for m in team if triggers.create(kind, rule, pager).expect(m.id)}

    everyone = told('alert')  # each alert to the organization it names
    assert {'access', 'fabric', 'fabric/core/f1-agent', 'fabric/core/f2-agent'} <= everyone
    assert 'fabric/core' not in everyone  # no alert is about a node of its own
    only_fabric = told('rule', on='alert', to='fabric')
    assert only_fabric == {'fabric', 'fabric/core/f1-agent', 'fabric/core/f2-agent'}
    assert told('ticket', to='fabric') == {'fabric'}  # a ticket is about no node


def test_an_alert_names_the_node_in_its_text_first_and_every_node_behind_it():
    from nasma.agents.monitors import create
    from nasma.runner.monitoring import _about
    from nasma.telemetry.series import Metric

    def reading(switch, value):
        return Metric(name='tx_pps', value=value, labels={'switch': switch, 'port': '1'})

    detector = create({'kind': 'zscore', 'metrics': ['tx_pps'], 'for': 1, 'warmup': 3})
    for _ in range(4):
        assert detector.observe([reading('t1', 400), reading('t2', 400)]) is None
    falling = [reading('t1', 100), reading('t2', 0)]  # t2 falls further, and t1 is read first
    alert = detector.observe(falling)
    assert alert is not None and alert.text.startswith('tx_pps,port=1,switch=t2 is 0.0')
    assert _about(alert, falling) == {'node': 't2', 'nodes': ['t2', 't1']}
    assert _about(alert, []) == {}  # readings that name no node: the organization's own agent takes it
    threshold = create({'kind': 'threshold', 'rules': [{'metric': 'port_up', 'below': 1}]})
    down = [Metric(name='port_up', value=0, labels={'switch': f's{i}', 'port': '1'}) for i in range(12)]
    many = threshold.observe(down)
    assert many is not None and len(many.evidence) == 10  # the event keeps ten as evidence...
    assert _about(many, down)['nodes'] == [f's{i}' for i in range(12)]  # ...and every switch is paged


def test_a_manager_that_may_change_a_node_repairs_it_without_handing_it_down(run_in, tmp_path):  # noqa: F811
    teams = {'hosting': {'access': 'write', 'agents': [{'name': 'server', 'nodes': ['web']}]}}
    (result,) = run_in(experiment_for(['web-acl-control'], [ALONE_TEAMS], teams=teams)).values()
    assert result['recovered'] and result['writes_by_agent'] == {'hosting': 1}
    events = events_of(tmp_path, result)
    assert not [e for e in events if e['type'] == 'nasma.team.message' and e['data']['direction'] == 'down']
    prompts = next(e['data'] for e in events if e['type'] == 'nasma.agents.started')['system_prompts']
    assert 'Nobody in hosting can reach other organizations' in prompts['hosting/server']  # channel: none


# ---- whole episodes -----------------------------------------------------------------------------
def test_the_oracle_recovers_with_the_shipped_teams(run_in):  # noqa: F811
    from nasma.runner.config import load_experiment

    exp, _ = load_experiment(CONFIGS / 'experiments' / 'oracle-sim-teams.yaml')
    results = run_in(exp)
    assert all(r['valid'] for r in results.values()), {k: r['validity'] for k, r in results.items()}
    # every scenario recovers as with one agent per organization: managers that ask can solve each one
    unrecovered = [k for k, r in results.items() if not r['recovered']]
    assert unrecovered == [('uplink-and-acl', 'independent-teams')]  # hosting is never asked, as without teams
    assert all(r['delegation']['manager_operations_refused'] == 0 for k, r in results.items() if k[1] != 'a2a')


SPLIT = {  # each organization's own agent keeps one node and hands the faulty one to an agent under it
    'access': {'agents': [{'name': 'edge', 'nodes': ['a1']}]},
    'hosting': {'agents': [{'name': 'server', 'nodes': ['web']}]},
}


def events_of(tmp_path, result):
    path = tmp_path / 'runs' / 'test' / result['id'] / 'events.jsonl'
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_teams_repair_what_one_agent_per_organization_repairs(run_in, tmp_path):  # noqa: F811
    exp = experiment_for(['uplink-and-acl', 'web-acl-control'], ['a2a', A2A_TEAMS, ALONE_TEAMS], teams=SPLIT)
    results = run_in(exp)
    assert {k: v['recovered'] for k, v in results.items()} == {
        ('uplink-and-acl', 'a2a'): True,
        ('uplink-and-acl', 'a2a-teams'): True,
        ('uplink-and-acl', 'independent-teams'): False,  # hosting is never asked, as without teams
        ('web-acl-control', 'a2a'): True,
        ('web-acl-control', 'a2a-teams'): True,
        ('web-acl-control', 'independent-teams'): True,  # hosting's own fault: its team needs nobody else
    }
    assert all(r['valid'] for r in results.values()), {k: r['validity'] for k, r in results.items()}
    team = results[('uplink-and-acl', 'a2a-teams')]
    events = events_of(tmp_path, team)
    started = next(e['data'] for e in events if e['type'] == 'nasma.agents.started')
    assert started['agents'] == ['access', 'access/edge', 'fabric', 'hosting', 'hosting/server', 'hosting_b']
    assert started['roster']['access/edge'] == {
        'org': 'access',
        'manager': 'access',
        'nodes': ['a1'],
        'below': [],
        'access': 'none',
    }
    # other organizations reach an organization through its own agent; the team talks among itself
    assert 'a2a_send_task' in started['tools']['access'] and 'message_team' in started['tools']['access']
    assert 'a2a_send_task' not in started['tools']['access/edge'] and 'message_team' in started['tools']['access/edge']
    assert 'port_set' not in started['tools']['access'] and 'port_set' in started['tools']['access/edge']
    assert 'message_team' not in started['tools']['fabric']  # one agent: nothing changes for it
    assert 'Your manager is access' in started['system_prompts']['access/edge']
    assert 'manager may message you' in started['briefs']['access/edge']
    # the repairs were made by the agents that operate the faulty nodes, asked by their managers
    writes = {
        (e['data']['actor']['name'], e['data']['actor']['org'], e['subject'])
        for e in events
        if e['type'] == 'nasma.operation'
        and e['data']['actor']['kind'] == 'agent'
        and e['data']['writes']
        and e['data']['ok']
    }
    assert writes == {('access/edge', 'access', 'a1'), ('hosting/server', 'hosting', 'web')}
    told = [(e['data']['sender'], e['data']['recipient']) for e in events if e['type'] == 'nasma.team.message']
    assert {('access', 'access/edge'), ('access/edge', 'access'), ('hosting', 'hosting/server')} <= set(told)
    assert all(
        e['visibility'] == 'org:' + e['source'].split('/')[0] for e in events if e['type'].startswith('nasma.agent.')
    )
    # what organizations tell each other is counted as before: the team's own messages are not part of it
    assert team['owner_fixed'] and team['tasks_by_route'] == results[('uplink-and-acl', 'a2a')]['tasks_by_route']
    assert team['team_messages']['down'] >= 2 and team['team_messages']['up'] >= 2
    assert set(team['writes_by_agent']) == {'access/edge', 'hosting/server'} and team['writes_by_org'].keys() == {
        'access',
        'hosting',
    }
    assert set(team['model_calls_by_agent']) == {'access', 'access/edge', 'hosting', 'hosting/server'}
    # the managers asked: they tried nothing on their agents' nodes, and the agents under them did the work
    delegation = team['delegation']
    assert (delegation['manager_operations_on_team_nodes'], delegation['manager_operations_refused']) == (0, 0)
    assert delegation['team_messages'] == sum(team['team_messages'].values())
    assert 0 < delegation['sub_agent_operation_share'] <= 1
    assert results[('uplink-and-acl', 'a2a')]['delegation'] is None  # no team
    assert not results[('uplink-and-acl', 'a2a')]['team_messages']


def test_three_layers_repair_through_a_manager_that_sees_nothing(run_in, tmp_path):  # noqa: F811
    relay = {'name': 'core', 'access': 'none', 'agents': FABRIC['agents']}
    teams = {'fabric': {'agents': [{'name': 'probe', 'nodes': ['fmon']}, relay]}}
    (result,) = run_in(experiment_for(['fabric-blackhole-alert'], [ALONE_TEAMS], teams=teams)).values()
    assert result['valid'] and result['recovered'], result['validity']
    events = events_of(tmp_path, result)
    told = [(e['data']['sender'], e['data']['recipient']) for e in events if e['type'] == 'nasma.team.message']
    # the alert reaches the probe's agent, which tells fabric; fabric hands it down through core to the agent on f1
    down = [t for t in told if t[0] in ('fabric', 'fabric/core')]
    assert down[:2] == [('fabric', 'fabric/core'), ('fabric/core', 'fabric/core/f1-agent')]
    assert ('fabric/core/f1-agent', 'fabric/core') in told and ('fabric/core', 'fabric') in told
    assert list(result['writes_by_agent']) == ['fabric/core/f1-agent']
    tools = next(e['data'] for e in events if e['type'] == 'nasma.agents.started')['tools']
    assert tools['fabric/core'] == ['message_team']  # access none: it reads nothing and only relays


def test_an_alert_wakes_the_agent_on_the_node_and_its_team_repairs(run_in, tmp_path):  # noqa: F811
    watch = {'agents': [{'name': 'probe', 'nodes': ['fmon']}, *FABRIC['agents']]}
    (result,) = run_in(experiment_for(['fabric-blackhole-alert'], [ALONE_TEAMS], teams={'fabric': watch})).values()
    assert result['valid'] and result['recovered'], result['validity']
    pages = {(e['data']['org'], e['data']['to']) for e in events_of(tmp_path, result) if e['type'] == 'nasma.trigger'}
    assert pages == {('access', 'access'), ('fabric', 'fabric/probe')}  # fabric's probe runs from fmon
    assert result['woken_by']['fabric/probe'] == 'alert' and list(result['writes_by_org']) == ['fabric']
