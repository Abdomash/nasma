"""The AgenNet integration: its context bus and the plugin's own config block."""

import json
import queue

from nasma.integrations import agennet
from nasma.integrations.agennet.bus import to_alert

agennet.register()


def test_the_plugin_turns_on_only_by_its_own_block():
    from types import SimpleNamespace

    from nasma.integrations.agennet import _settings

    assert _settings(SimpleNamespace(integrations={})) is None
    on = _settings(SimpleNamespace(integrations={'agennet': {'settings': '/nonexistent.yaml', 'kafka': 'bus:9092'}}))
    assert on.kafka == 'bus:9092' and on.anomaly_topic == 'anomaly.transport'


def test_tier2_incidents_become_alerts_for_their_domain():
    seen: set[str] = set()
    event = {
        'type': 'agennet.anomaly.event',
        'data': {
            'incident_id': 'i-1',
            'phase': 'open',
            'agent': 'tier2-transport',
            'domain': 'transport',
            'site': 'ring',
            'affected_count': 1,
            'affected': [{'mo': 'urn:agennet:mo:transport:ring:S3:port:8'}],
            'class_hint': ['link_down'],
        },
    }
    alert = to_alert(json.dumps(event), {'transport', 'ran'}, seen)
    assert alert['org'] == 'transport' and 'possible: link_down' in alert['text']
    assert to_alert(json.dumps(event), {'transport'}, seen) is None  # one alert per incident
    assert (
        to_alert(
            json.dumps({**event, 'data': {**event['data'], 'incident_id': 'i-2', 'domain': 'x'}}), {'transport'}, seen
        )
        is None
    )


def test_the_bus_gets_no_evaluator_only_events_unless_asked():
    from nasma.integrations.agennet.bus import KafkaSink
    from nasma.telemetry.events import make

    events = [make('fault.injected', 'runner', {}), make('alert', 'm', {}, visibility='org:transport')]
    for everything, expected in ((False, ['alert']), (True, ['fault.injected', 'alert'])):
        sink = KafkaSink.__new__(KafkaSink)  # no broker thread
        sink.queue, sink.evaluator_events, sink.error = queue.Queue(), everything, None
        for event in events:
            sink.write(event)
        assert [sink.queue.get_nowait().kind for _ in range(sink.queue.qsize())] == expected


def test_messages_of_another_shape_are_skipped_or_read_as_far_as_they_go():
    for raw in (b'[1]', b'"x"', b'{"type": "agennet.anomaly.event", "data": [1]}'):
        assert to_alert(raw, {'transport'}, set()) is None
    event = {'type': 'agennet.anomaly.event', 'data': {'incident_id': 'i', 'domain': 'transport', 'affected': ['s1']}}
    assert '1 elements anomalous (s1)' in to_alert(json.dumps(event), {'transport'}, set())['text']


def test_a_broker_that_cannot_be_reached_is_reported_and_stops_the_queue(monkeypatch, caplog):
    from nasma.integrations.agennet.bus import KafkaSink
    from nasma.telemetry.events import make

    async def unreachable(self):
        raise ConnectionError('no broker')

    monkeypatch.setattr(KafkaSink, '_publish', unreachable)
    sink = KafkaSink('nowhere:9092', 'events')
    sink.thread.join(5)
    sink.write(make('alert', 'm', {}, visibility='org:transport'))
    assert sink.error == 'ConnectionError: no broker' and sink.queue.empty()
    sink.close()
    assert '1 events did not reach events (ConnectionError: no broker)' in caplog.text
