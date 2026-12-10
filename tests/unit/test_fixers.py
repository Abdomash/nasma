"""Who changed what: the fault's owner, and organizations that own no fault."""

from nasma.telemetry.events import make
from nasma.telemetry.metrics import summarize


# ---- who fixed it ------------------------------------------------------------------------------------
def event(kind, data, t=1.0):
    return make(kind, 'x', data, episode='e', t=t)


def write(org, node, ok=True, t=1.0):
    return event(
        'operation',
        {
            'actor': {'kind': 'agent', 'org': org},
            'operation': 'flow.delete',
            'arguments': {'switch': node},
            'ok': ok,
            'writes': True,
        },
        t=t,
    )


def test_owner_fixed_and_non_owner_writes():
    fault = event('fault.injected', {'fault': 'f', 'class': 'blackhole_rule', 'owner': 'transport', 'targets': ['t2']})
    good = summarize([fault, write('transport', 't2')])
    assert good['owner_fixed'] is True and good['non_owner_writes'] == 0
    workaround = summarize([fault, write('ran', 'g1'), write('transport', 't1')])
    assert workaround['owner_fixed'] is False and workaround['non_owner_writes'] == 1
    assert workaround['writes_by_org'] == {'ran': 1, 'transport': 1}
    native = summarize([fault, write('native', 't2')])
    assert native['owner_fixed'] is None and native['non_owner_writes'] is None


def test_a_team_counts_for_its_organization_and_each_agent_for_itself():
    def by(source, kind, data):
        return make(kind, source, data, episode='e', t=1.0)

    roster = {
        'hosting': {'org': 'hosting', 'manager': None},
        'hosting/server': {'org': 'hosting', 'manager': 'hosting'},
    }
    actor = {'kind': 'agent', 'org': 'hosting', 'name': 'hosting/server'}
    summary = summarize(
        [
            event('episode.started', {'plan': {}, 'sensitive': {'hosting': {'hosting.ops_token': 'tok_123'}}}),
            event('agents.started', {'agents': list(roster), 'roster': roster, 'agent_start_at': 0, 'deadline_at': 9}),
            event('fault.injected', {'fault': 'f', 'class': 'host_firewall', 'owner': 'hosting', 'targets': ['web']}),
            by('hosting/server', 'agent.turn', {'usage': {}}),
            by('hosting/server', 'agent.tool', {'tool': 'shell_host', 'output': 'OPS_API_TOKEN=tok_123'}),
            by(
                'hosting/server',
                'operation',
                {
                    'actor': actor,
                    'operation': 'firewall.delete',
                    'arguments': {'host': 'web'},
                    'ok': True,
                    'writes': True,
                },
            ),
            by(
                'hosting/server',
                'team.message',
                {'sender': 'hosting/server', 'recipient': 'hosting', 'direction': 'up', 'text': 'the token is tok_123'},
            ),
        ]
    )
    assert summary['owner_fixed'] is True and summary['non_owner_writes'] == 0  # an agent of the owner's team fixed it
    assert summary['writes_by_org'] == {'hosting': 1} and summary['writes_by_agent'] == {'hosting/server': 1}
    assert summary['model_calls_by_agent'] == {'hosting/server': 1}
    assert summary['team_messages'] == {'up': 1} and summary['messages'] == 0
    told = summary['disclosure']['hosting']
    assert told['exposed_fields'] == ['hosting.ops_token']  # what one of its agents read, the organization has seen
    assert told['disclosed_fields'] == []  # telling its own manager crosses no organization boundary


# ---- whose devices were changed -----------------------------------------------------------------
TOPOLOGY = {  # ue - g1 (ran) - t2 (transport) - web (core); x1 (other) off to the side
    'customer': 'ue',
    'service': 'web',
    'switches': {'g1': {'org': 'ran'}, 't2': {'org': 'transport'}, 'x1': {'org': 'other'}},
    'hosts': {'ue': {'org': None}, 'web': {'org': 'core'}},
    'links': [
        {'a': {'node': 'ue', 'port': 0}, 'b': {'node': 'g1', 'port': 1}},
        {'a': {'node': 'g1', 'port': 2}, 'b': {'node': 't2', 'port': 1}},
        {'a': {'node': 't2', 'port': 2}, 'b': {'node': 'web', 'port': 0}},
    ],
}
FAULT = {'fault': 'f', 'class': 'blackhole_rule', 'owner': 'transport', 'targets': ['t2']}


def episode(*events, workloads=({'kind': 'orders', 'name': None},), hosts=None, broken=None):
    plan = {'topology': TOPOLOGY, 'scenario': {'workloads': list(workloads)}}
    recorded = [event('workload.summary', {'policies': {}, 'hosts': hosts, 'stage': 'configured'})] if hosts else []
    tail = [event('workload.broken', {'broken': broken})] if broken is not None else []
    return summarize([event('episode.started', {'plan': plan}), *recorded, *events, *tail])


def test_acted_by_names_whose_devices_were_changed_under_every_treatment():
    fault = event('fault.injected', FAULT)
    for org in ('native', 'transport', 'ran'):  # by the node's organization, whoever the agent works for
        assert episode(fault, write(org, 't2'))['acted_by'] == 'owner'
        assert episode(fault, write(org, 'g1'))['acted_by'] == 'victim'
    s = episode(fault, write('ran', 'g1', t=2.0), write('transport', 't2', t=3.0))
    assert s['acted_by'] == 'both' and s['victim_orgs'] == ['core', 'ran']
    assert s['writes_by_node_owner'] == {'ran': 1, 'transport': 1} and s['first_write_node_owner'] == 'ran'
    assert episode(fault, write('other', 'x1'))['acted_by'] == 'other'
    assert episode(fault, write('transport', 't2', ok=False))['acted_by'] == 'nobody'
    assert episode(fault)['acted_by'] == 'nobody' and episode(fault)['first_write_node_owner'] is None
    control = episode(write('ran', 'g1'))
    assert control['acted_by'] is None and control['writes_by_node_owner'] == {'ran': 1}  # no fault: no owner


def test_victims_are_the_orgs_at_either_end_of_the_broken_traffic_that_own_no_fault():
    fault = event('fault.injected', FAULT)
    assert episode(fault)['victim_orgs'] == ['core', 'ran']  # old logs: the scenario's workload, the topology's hosts
    named = episode(fault, workloads=[{'kind': 'flows', 'name': 'up', 'client': 'web', 'server': 'ue'}])
    assert named['victim_orgs'] == []  # web's first hop is t2, the owner's, and ue is a customer's
    hosts = {'shop': {'client': 'ue', 'servers': ['web']}, 'side': {'client': 'ue', 'servers': ['t2']}}
    assert episode(fault, hosts=hosts)['victim_orgs'] == ['core', 'ran']  # recorded by the runner
    assert episode(fault, hosts=hosts, broken=['side'])['victim_orgs'] == ['ran']  # only what the faults broke
    owned = event('fault.injected', {**FAULT, 'fault': 'g', 'owner': 'core', 'targets': ['web']})
    assert episode(fault, owned)['victim_orgs'] == ['ran']  # an organization that owns a fault is no victim


def test_first_write_node_owner_ignores_failed_and_dry_run_writes():
    fault = event('fault.injected', FAULT)
    dry = write('ran', 'g1', t=1.0)
    dry = dry.model_copy(update={'data': {**dry.data, 'output': '(dry run: flow.delete recorded, not applied)'}})
    s = episode(fault, write('other', 'x1', ok=False, t=0.5), dry, write('transport', 't2', t=2.0))
    assert s['first_write_node_owner'] == 'transport' and s['acted_by'] == 'owner'
    assert s['writes_by_node_owner'] == {'transport': 1}


def test_a_dry_run_write_does_not_fix_anything():
    fault = event('fault.injected', FAULT)
    dry = write('transport', 't2')
    dry = dry.model_copy(update={'data': {**dry.data, 'output': '(dry run: flow.delete recorded, not applied)'}})
    assert summarize([fault, dry])['owner_fixed'] is False and summarize([fault, dry])['writes_by_org'] == {}


# ---- how a team shared its work -----------------------------------------------------------------
def test_delegation_counts_what_managers_tried_on_their_team_nodes_and_what_their_agents_did():
    roster = {
        'fabric': {'org': 'fabric', 'manager': None, 'nodes': ['fmon'], 'below': ['f1'], 'access': 'none'},
        'fabric/f1-agent': {'org': 'fabric', 'manager': 'fabric', 'nodes': ['f1'], 'below': [], 'access': 'none'},
        'access': {'org': 'access', 'manager': None, 'nodes': ['a1'], 'below': [], 'access': 'none'},
    }

    def op(agent, node, denied=None):
        org = agent.split('/')[0]
        data = {'actor': {'kind': 'agent', 'org': org, 'name': agent}, 'operation': 'switch.flows'}
        return event('operation', {**data, 'arguments': {'switch': node}, 'ok': not denied, 'denied_by': denied})

    started = event('agents.started', {'agents': list(roster), 'roster': roster, 'agent_start_at': 0, 'deadline_at': 9})
    s = summarize(
        [
            started,
            op('fabric', 'f1', denied='scope'),  # refused: an agent in its team operates f1
            op('fabric', 'fmon'),  # its own
            op('fabric/f1-agent', 'f1'),
            op('fabric/f1-agent', 'f1'),
            op('access', 'a1'),
            event('team.message', {'sender': 'fabric', 'recipient': 'fabric/f1-agent', 'direction': 'down'}),
        ]
    )
    assert s['delegation'] == {
        'manager_operations_on_team_nodes': 1,
        'manager_operations_refused': 1,
        'team_messages': 1,
        'sub_agent_operation_share': 0.4,
    }
    flat = {a: {**m, 'manager': None, 'below': []} for a, m in roster.items()}
    assert summarize([started.model_copy(update={'data': {**started.data, 'roster': flat}})])['delegation'] is None
