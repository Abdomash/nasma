"""What a rule reacts to (``on:``): an event on the bus, and the fields a rule can use from it."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from ...telemetry import Event
from .base import Pager

Fields = dict[str, Any]


@dataclass(frozen=True)
class Source:
    name: str
    event: str  # the bus event kind
    fields: tuple[str, ...]  # what read() returns: usable in to:, when: and say:
    read: Callable[[Event, Pager], Fields | None]  # None: this event does not count
    say: str  # the default text
    expect: str  # the sentence for a paged agent's brief
    # Whether the episode waits for these events: until all have come (the runner causes them),
    # until quiet (outside sources), or not at all (the agents cause them, so they come only while one works).
    waits: Literal['all', 'quiet', 'no']
    expected: Callable[[Pager], int] = lambda pager: 1  # waits='all': how many will come
    # A page about this event goes to the agents that operate the event's nodes, where a team has them.
    to_operator: bool = False
    # Fields that are ground truth (what the fault is and where): no page may say them (``nasma plan`` refuses).
    ground_truth: tuple[str, ...] = ()


SOURCES: dict[str, Source] = {}


def register_source(source: Source) -> Source:
    SOURCES[source.name] = source
    return source


def _alert(e: Event, pager: Pager) -> Fields:
    node = str(e.data.get('node') or '')
    return {
        'org': str(e.data.get('org', '')),
        'text': str(e.data.get('text', '')),
        'source': e.source,
        'node': node,  # the one its text names
        'nodes': e.data.get('nodes') or ([node] if node else []),  # every node it is about; not for templates
    }


def _break(e: Event, pager: Pager) -> Fields | None:
    if e.data.get('repaired_first'):
        return None  # the agents fixed it before any customer noticed
    customer = e.data.get('customer') or pager.topology.customer
    return {
        'observation': str(e.data.get('observation') or ''),
        'customer': customer or '',
        'customer_ip': pager.topology.hosts[customer].ip if customer else '',
        'broken': ', '.join(e.data.get('broken') or []),
    }


def _fault(e: Event, pager: Pager) -> Fields:
    targets = e.data.get('targets') or ['']
    node = str(targets[0]).split(':')[0]  # a port or link fault's target is node:port
    return {'fault': str(e.data.get('fault', '')), 'owner': str(e.data.get('owner', '')), 'node': node}


def _change(e: Event, pager: Pager) -> Fields | None:
    actor = e.data.get('actor') or {}
    if actor.get('kind') != 'agent' or not e.data.get('ok') or not e.data.get('writes'):
        return None
    return {'from': str(actor.get('org', '')), 'node': e.subject or '', 'operation': str(e.data.get('operation', ''))}


def _message(e: Event, pager: Pager) -> Fields | None:
    if e.data.get('kind') not in ('request', 'message'):
        return None  # replies and receipts
    return {'from': str(e.data.get('sender', '')), 'text': str(e.data.get('text', ''))}


for _source in (
    Source(
        'alert',
        'alert',
        ('org', 'text', 'source', 'node'),
        _alert,
        '[ALERT from {source}] {text}',
        'Your monitoring may raise alerts.',
        'quiet',
        to_operator=True,
    ),
    Source(
        'break',
        'workload.broken',
        ('observation', 'customer', 'customer_ip', 'broken'),
        _break,
        'Customers report a problem: {observation}.',
        'You may be told when customers are affected.',
        'all',
        lambda pager: pager.breaks,
    ),
    Source(
        'fault',
        'fault.injected',
        ('fault', 'owner', 'node'),
        _fault,
        'A problem was reported in the network. Investigate and fix problems within your domain.',
        'You may be paged about problems in the network.',
        'all',
        lambda pager: pager.faults,
        ground_truth=('fault', 'owner', 'node'),
    ),
    Source(
        'change',
        'operation',
        ('from', 'node', 'operation'),
        _change,
        '{from} changed {node} ({operation}).',
        'You may be told when other organizations change their nodes.',
        'no',
    ),
    Source(
        'message',
        'channel.message',
        ('from', 'text'),
        _message,
        '{from} wrote to another organization: {text}',
        "You may be copied on other organizations' messages.",
        'no',
    ),
):
    register_source(_source)
