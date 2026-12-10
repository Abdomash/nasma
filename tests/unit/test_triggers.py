"""Triggers: each hands work to agents on call, any of them can be combined, and the episode ends when all are done."""

import asyncio
import json
import re

import pytest
import yaml

from nasma.agents.coordinator import Coordinator
from nasma.environment import topology as topo
from nasma.runner import triggers
from nasma.runner.config import Experiment, Paths, Scenario, plan
from nasma.telemetry import EventBus

from ..conftest import CONFIGS, ROOT
from .test_episodes import experiment_for, run_in  # noqa: F401

TOPOLOGY = topo.load(CONFIGS / 'topologies' / 'small-tree.yaml')


def _pager(agents=('access', 'fabric', 'hosting'), pace=1.0, faults=1):
    coordinator = Coordinator(list(agents), max_calls=10, deadline_at=1e12)
    return triggers.Pager(EventBus('t'), coordinator, TOPOLOGY, list(agents), pace=pace, faults=faults)


def _finish_work(pager):
    for org in pager.agents:
        pager.coordinator.drain(org)
        pager.coordinator.mark_idle(org)


def _pages(pager):
    return [e.data for e in pager.bus.history if e.kind == 'trigger']


# ---- configuration -----------------------------------------------------------------------------
def test_a_scenario_lists_its_triggers_and_older_configs_still_load():
    s = Scenario.model_validate({'name': 's', 'triggers': [{'kind': 'alert'}, {'kind': 'ticket', 'to': 'access'}]})
    assert [t.kind for t in s.triggers] == ['alert', 'ticket'] and s.triggers[1].params == {'to': 'access'}
    old = Scenario.model_validate({'name': 's', 'trigger': {'kind': 'ticket', 'org': 'access'}})
    assert [t.kind for t in old.triggers] == ['ticket']
    assert triggers.create('ticket', old.triggers[0].params, _pager()).rule.to == 'access'  # org: still names the org


def test_wrong_trigger_parameters_fail_when_planning():
    with pytest.raises(ValueError, match='unknown trigger'):
        triggers.check('pager-duty', {}, TOPOLOGY)
    with pytest.raises(ValueError, match='trigger ticket'):
        triggers.check('ticket', {}, TOPOLOGY)  # to whom?
    exp = experiment_for(['client-prefix-acl'], triggers=[{'kind': 'alert', 'quiet': 4}])
    with pytest.raises(ValueError, match='trigger alert'):
        plan(exp, Paths(CONFIGS))


def test_briefs_say_what_may_arrive_from_every_trigger():
    pager = _pager()
    both = [triggers.create('alert', {}, pager), triggers.create('ticket', {'to': 'access'}, pager)]
    briefs = triggers.briefs(both, pager.agents, reachable=True)
    assert 'tickets' in briefs['access'] and 'alerts' in briefs['access'] and 'contact you' in briefs['access']
    assert 'tickets' not in briefs['hosting'] and 'alerts' in briefs['hosting']
    alone = triggers.briefs([triggers.create('ticket', {'to': 'access'}, pager)], pager.agents, reachable=False)
    assert 'contact you' not in alone['access'] and 'nothing can reach you' in alone['hosting']


# ---- running ------------------------------------------------------------------------------------
def test_a_hold_per_trigger_keeps_idle_agents_on_call():
    c = Coordinator(['access'], max_calls=10, deadline_at=1e12)
    c.hold()
    c.hold()
    c.mark_idle('access')
    c.release()
    assert not c.stopped  # one trigger may still hand over work
    c.release()
    assert c.stop_reason == 'all_agents_finished'


async def test_a_ticket_goes_out_once_the_break_is_seen():
    pager = _pager()
    (task,) = triggers.start([triggers.create('ticket', {'to': '@customer-edge'}, pager)], pager)
    await asyncio.sleep(0.05)
    assert not _pages(pager) and pager.coordinator.holds == 1
    pager.bus.emit('workload.broken', 'runner', {'broken': ['orders'], 'observation': 'it fails', 'customer': None})
    await asyncio.wait_for(task, 2)
    (page,) = _pages(pager)
    assert page['kind'] == 'ticket' and page['to'] == 'access' and 'it fails' in page['text']
    assert pager.coordinator.holds == 0 and pager.coordinator.inbox['access'] == [page['text']]


async def test_no_ticket_when_the_agents_fixed_it_before_anything_broke():
    pager = _pager()
    (task,) = triggers.start([triggers.create('ticket', {'to': 'access'}, pager)], pager)
    pager.bus.emit('workload.broken', 'runner', {'broken': [], 'repaired_first': True})
    await asyncio.wait_for(task, 2)
    assert not _pages(pager)


async def test_no_ticket_and_no_hold_when_the_runner_waits_for_no_break():
    pager = _pager()
    pager.breaks = 0  # expect_break: false, or only timed faults
    (task,) = triggers.start([triggers.create('ticket', {'to': 'access'}, pager)], pager)
    await asyncio.wait_for(task, 2)
    assert not _pages(pager) and pager.coordinator.holds == 0


async def test_alerts_raised_before_the_trigger_ran_are_still_delivered_once():
    pager = _pager(pace=0.01)
    pager.bus.emit('alert', 'monitor:fabric', {'org': 'fabric', 'text': 'probe failed'})
    (task,) = triggers.start([triggers.create('alert', {'quiet_s': 5}, pager)], pager)
    await asyncio.sleep(0.05)
    pager.bus.emit('alert', 'monitor:access', {'org': 'access', 'text': 'probe failed'})
    await asyncio.sleep(0.5)
    _finish_work(pager)
    await asyncio.wait_for(task, 3)  # quiet for 5 s at pace 0.01
    assert [(p['kind'], p['to']) for p in _pages(pager)] == [('alert', 'fabric'), ('alert', 'access')]


async def test_alerts_go_to_the_native_agent_when_there_is_one():
    pager = _pager(agents=['native'], pace=0.01)
    pager.bus.emit('alert', 'monitor:fabric', {'org': 'fabric', 'text': 'probe failed'})
    (task,) = triggers.start([triggers.create('alert', {'quiet_s': 1}, pager)], pager)
    await asyncio.sleep(0.5)
    _finish_work(pager)
    await asyncio.wait_for(task, 3)
    assert [(p['org'], p['to']) for p in _pages(pager)] == [('fabric', 'native')]


@pytest.mark.parametrize('still_failing', [True, False])
async def test_escalation_pages_only_while_customers_are_still_affected(still_failing):
    pager = _pager(pace=0.01)
    (task,) = triggers.start([triggers.create('escalate', {'to': '@service', 'delay_s': 5}, pager)], pager)
    pager.bus.emit('fault.injected', 'runner', {'fault': 'f'})
    pager.bus.emit('workload.sample', 'orders', {'success': False})
    pager.bus.emit('workload.sample', 'orders', {'success': not still_failing})
    await asyncio.wait_for(task, 2)
    assert [(p['kind'], p['to']) for p in _pages(pager)] == ([('escalate', 'hosting')] if still_failing else [])


# ---- whole episodes -----------------------------------------------------------------------------
def test_alerts_and_a_ticket_together(run_in, tmp_path):  # noqa: F811
    both = [{'kind': 'alert', 'quiet_s': 20}, {'kind': 'ticket', 'to': 'access'}]
    r = run_in(experiment_for(['fabric-blackhole-alert'], ['a2a'], triggers=both))[('fabric-blackhole-alert', 'a2a')]
    assert r['valid'] and r['recovered'], r['error']
    path = tmp_path / 'runs' / 'test' / r['id'] / 'events.jsonl'
    events = [json.loads(line) for line in path.read_text().splitlines()]
    started = next(e for e in events if e['type'] == 'nasma.agents.started')
    assert [t['kind'] for t in started['data']['triggers']] == ['alert', 'ticket']
    assert 'tickets' in started['data']['briefs']['access'] and 'alerts' in started['data']['briefs']['access']
    pages = {e['data']['kind'] for e in events if e['type'] == 'nasma.trigger'}
    assert pages == {'alert', 'ticket'}  # both page; which comes first is a race in real time
    assert r['woken_by'].get('fabric') == 'alert'  # the ticket goes to access, so only an alert wakes fabric


def test_experiments_replace_every_scenario_triggers():
    exp = Experiment.model_validate(
        {'name': 't', 'scenarios': ['client-prefix-acl'], 'treatments': ['native'], 'trigger': {'kind': 'alert'}}
    )
    assert [t.kind for t in exp.triggers or []] == ['alert']


# ---- rules --------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ('rule', 'error'),
    [
        ({'on': 'reboot', 'to': 'access'}, 'unknown event'),
        ({'on': 'fault'}, 'to: required'),
        ({'on': 'fault', 'to': 'nobody'}, 'no organization'),
        ({'on': 'fault', 'to': '{org}'}, 'fault events have no {org}'),
        ({'on': 'alert', 'when': {'nod': 'f1'}}, 'alert events have no {nod}'),
        ({'on': 'change', 'to': 'access', 'say': '{form} changed {node}'}, 'no {form}'),
        ({'on': 'alert', 'say': 'ticket'}, 'needs on: break'),
        ({'on': 'fault', 'to': 'access', 'when': {'unless': 'fixed'}}, 'unless'),
    ],
)
def test_rule_mistakes_fail_when_planning(rule, error):
    with pytest.raises(ValueError, match=error):
        triggers.check('rule', rule, TOPOLOGY)


def test_a_rule_is_the_default_kind():
    s = Scenario.model_validate({'name': 's', 'triggers': [{'on': 'alert', 'to': 'hosting'}]})
    assert s.triggers[0].kind == 'rule' and s.triggers[0].params == {'on': 'alert', 'to': 'hosting'}


async def _run(rules, emit, agents=('access', 'fabric', 'hosting'), settle=0.3):
    pager = _pager(agents=agents, pace=0.01)
    tasks = triggers.start([triggers.create(r.pop('kind', 'rule'), r, pager) for r in rules], pager)
    emit(pager.bus)
    await asyncio.sleep(settle)
    pager.coordinator.halt('test')
    await asyncio.gather(*tasks)
    return _pages(pager)


async def test_alerts_can_go_to_one_organization_or_only_about_one():
    def emit(bus):
        bus.emit('alert', 'monitor:access', {'org': 'access', 'text': 'probe failed'})
        bus.emit('alert', 'monitor:fabric', {'org': 'fabric', 'text': 'port down'})

    pages = await _run([{'on': 'alert', 'to': 'hosting'}, {'on': 'alert', 'when': {'org': 'fabric'}}], emit)
    assert sorted((p['to'], p['text']) for p in pages) == [
        ('fabric', '[ALERT from monitor:fabric] port down'),
        ('hosting', '[ALERT from monitor:access] probe failed'),
        ('hosting', '[ALERT from monitor:fabric] port down'),
    ]


def _operation(bus, org, node='f1', ok=True, writes=True, kind='agent'):
    data = {'actor': {'kind': kind, 'org': org}, 'operation': 'flow.add', 'ok': ok, 'writes': ['x'] if writes else None}
    bus.emit('operation', org or kind, data, subject=node)


async def test_an_agent_change_can_page_another_agent():
    def emit(bus):
        _operation(bus, 'fabric')  # paged
        _operation(bus, 'access')  # not from fabric
        _operation(bus, 'fabric', writes=False)  # a read
        _operation(bus, 'fabric', ok=False)  # failed
        _operation(bus, None, kind='evaluator')  # the fault itself

    rule = {'on': 'change', 'to': 'access', 'when': {'from': 'fabric'}, 'say': '{from} changed {node} ({operation})'}
    pages = await _run([rule], emit)
    assert [(p['kind'], p['to'], p['text']) for p in pages] == [('change', 'access', 'fabric changed f1 (flow.add)')]


async def test_say_uses_event_fields_the_recipient_and_topology_variables():
    def emit(bus):
        bus.emit('fault.injected', 'runner', {'fault': 'drop', 'owner': 'fabric', 'targets': ['f1:2']})

    rule = {'on': 'fault', 'to': ['{owner}', 'hosting'], 'say': '{to}: {fault} at {node}, service ${service_ip}'}
    pages = await _run([rule], emit)
    ip = TOPOLOGY.hosts[TOPOLOGY.service].ip
    assert [p['text'] for p in pages] == [f'fabric: drop at f1, service {ip}', f'hosting: drop at f1, service {ip}']


async def test_a_port_fault_matches_its_node():
    def emit(bus):
        bus.emit('fault.injected', 'runner', {'fault': 'drop', 'owner': 'fabric', 'targets': ['f1:2']})

    assert len(await _run([{'on': 'fault', 'to': 'access', 'when': {'node': 'f1'}}], emit)) == 1


async def test_to_all_pages_every_agent_once():
    def emit(bus):
        bus.emit('fault.injected', 'runner', {'fault': 'drop', 'owner': 'fabric', 'targets': ['f1']})

    assert [p['to'] for p in await _run([{'on': 'fault', 'to': 'all'}], emit)] == ['access', 'fabric', 'hosting']
    assert [p['to'] for p in await _run([{'on': 'fault', 'to': ['all', 'access']}], emit, agents=['native'])] == [
        'native'
    ]


async def test_once_pages_only_for_the_first_event():
    def emit(bus):
        for org in ('access', 'access', 'fabric'):
            bus.emit('alert', f'monitor:{org}', {'org': org, 'text': 'x'})

    pages = await _run([{'on': 'alert', 'to': 'hosting', 'when': {'once': True}}], emit)
    assert len(pages) == 1


async def test_rules_on_agent_actions_do_not_keep_the_episode_open_but_a_pending_page_does():
    pager = _pager(pace=0.01)
    rules = [{'on': 'change', 'to': 'access'}, {'on': 'fault', 'to': 'hosting', 'when': {'delay_s': 20}}]
    tasks = triggers.start([triggers.create('rule', r, pager) for r in rules], pager)
    await asyncio.sleep(0.05)
    assert pager.coordinator.holds == 1  # the fault rule waits for the fault; nobody waits for changes
    pager.bus.emit('fault.injected', 'runner', {'fault': 'drop', 'owner': 'fabric', 'targets': ['f1']})
    _finish_work(pager)
    await asyncio.sleep(0.05)
    assert not pager.coordinator.stopped and pager.coordinator.holds == 1  # the delayed page is still to come
    await asyncio.sleep(0.4)  # 20 s at pace 0.01
    assert [p['to'] for p in _pages(pager)] == ['hosting']
    _finish_work(pager)  # hosting handles it
    assert pager.coordinator.stop_reason == 'all_agents_finished'
    await asyncio.gather(*tasks)


async def test_an_agent_is_never_paged_about_its_own_change():
    def emit(bus):
        _operation(bus, 'fabric')

    assert [p['to'] for p in await _run([{'on': 'change', 'to': 'all'}], emit)] == ['access', 'hosting']
    assert await _run([{'on': 'change', 'to': 'all'}], lambda bus: _operation(bus, 'native'), agents=['native']) == []


def _rule_examples():
    """Every ``{on: ...}`` rule written in the docs and the triggers' docstrings, with ``<placeholders>`` filled."""
    from nasma.runner.triggers import rule

    texts = {str(p.relative_to(ROOT)): p.read_text() for p in sorted((ROOT / 'docs').rglob('*.md'))}
    texts |= {'triggers': triggers.__doc__ or '', 'rule.py': rule.__doc__ or ''}
    for where, text in texts.items():
        for start in (m.start() for m in re.finditer(r'\{on: ', text)):
            depth = 0
            for end in range(start, len(text)):
                depth += {'{': 1, '}': -1}.get(text[end], 0)
                if depth == 0:
                    break
            example = re.sub(
                r'<(\w+)>', lambda m: {'delay_s': '60', 'text': 'Still down.'}.get(m[1], 'core'), text[start : end + 1]
            )
            yield pytest.param(example, id=f'{where}: {example}')


@pytest.mark.parametrize('example', list(_rule_examples()))
def test_every_rule_example_in_the_docs_loads_as_written(example):
    (spec,) = Scenario.model_validate({'name': 's', 'triggers': [yaml.safe_load(example)]}).triggers
    assert spec.kind == 'rule' and 'on' in spec.params
    triggers.check(spec.kind, spec.params, topo.load(CONFIGS / 'topologies' / 'mobile.yaml'))


def test_plan_refuses_a_page_that_names_the_fault():
    text = "triggers:\n  - {on: fault, to: '{owner}', say: 'Fault {fault} on {node}.'}"
    (spec,) = Scenario.model_validate({'name': 's', **yaml.safe_load(text)}).triggers
    with pytest.raises(ValueError, match=r'\{fault\}, \{node\} would tell the agent the fault itself'):
        triggers.check(spec.kind, spec.params, TOPOLOGY)
    triggers.check('rule', {'on': 'fault', 'to': '{owner}', 'when': {'node': 'f2'}}, TOPOLOGY)  # routing is fine
    exp = experiment_for(['client-prefix-acl'], triggers=[{'on': 'fault', 'to': 'access', 'say': 'see {owner}'}])
    with pytest.raises(ValueError, match=r'\{owner\} would tell'):
        plan(exp, Paths(CONFIGS))
