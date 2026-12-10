"""The app_metrics sensor: an organization's own application, read on its own host."""

import json
from types import SimpleNamespace
from typing import Any, cast

import pytest

from nasma.environment.sensors import create as sensor


# ---- app metrics: an organization's own app only ---------------------------------------------------
class View:
    def __init__(self, bodies):
        self.bodies, self.calls = list(bodies), []

    async def call(self, operation, arguments):
        self.calls.append((operation, arguments))
        body = self.bodies.pop(0)
        if body is None:
            return SimpleNamespace(ok=True, output='GET x: timed out', data={'status': None})
        return SimpleNamespace(ok=True, output=f'GET x: HTTP 200 in 0.01 s\n{json.dumps(body)}', data={'status': 200})


async def test_app_metrics_turns_totals_into_rates():
    view = View([{'requests': 10, 'errors': 0}, {'requests': 40, 'errors': 3}, None])
    s = sensor('app_metrics', {'host': 'web'})
    first = await s.read(cast(Any, view), 0.0)
    second = await s.read(cast(Any, view), 3.0)
    third = await s.read(cast(Any, view), 6.0)
    assert [m.name for m in first] == ['app_up']
    rates = {m.name: m.value for m in second}
    assert rates == {'app_up': 1.0, 'requests_ps': 10.0, 'errors_ps': 1.0}
    assert [(m.name, m.value) for m in third] == [('app_up', 0.0)]
    assert view.calls[0] == ('probe.http', {'host': 'web', 'url': 'http://127.0.0.1:8080/metrics'})


async def test_app_metrics_gives_a_rate_for_every_total_the_app_reports():
    view = View([{'orders': 5}, {'orders': 7}])  # the order service's /stats
    s = sensor('app_metrics', {'host': 'web', 'url': 'http://127.0.0.1:80/stats'})
    await s.read(cast(Any, view), 0.0)
    rates = {m.name: m.value for m in await s.read(cast(Any, view), 2.0)}
    assert rates == {'app_up': 1.0, 'requests_ps': 0.0, 'errors_ps': 0.0, 'orders_ps': 1.0}


def test_app_metrics_needs_a_host():
    with pytest.raises(ValueError, match='host'):
        sensor('app_metrics', {})


async def test_a_monitor_cannot_read_another_organizations_app(sim):
    view = sim.org_view('access', kind='monitor')  # access does not operate web
    metrics = await sensor('app_metrics', {'host': 'web'}).read(view, 0)
    assert [(m.name, m.value) for m in metrics] == [('app_up', 0.0)]
    (call,) = [e for e in sim.bus.history if e.kind == 'operation']
    assert call.data['denied_by'] == 'scope'  # refused for its scope, not a reading that failed
    own = sim.org_view('hosting', kind='monitor')  # hosting operates web, so the same reading works there
    stats = sensor('app_metrics', {'host': 'web', 'url': 'http://127.0.0.1:80/stats'})
    assert [(m.name, m.value) for m in await stats.read(own, 0)] == [('app_up', 1.0)]
