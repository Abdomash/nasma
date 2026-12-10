"""AgenNet, another agent system that shares a Kafka bus with NASMA.

Turned on per experiment with ``integrations: {agennet: {settings: ...}}``: our
episode events go to its bus, and its anomaly alerts become alerts for our
agents. It works with any backend, and never imports another integration.

Loaded by the CLI through the ``nasma.plugins`` entry point. The core never imports this package.
"""

from typing import Any

_registered = False


def register() -> None:
    global _registered
    if _registered:
        return
    _registered = True
    from ...runner import episode

    episode.SINK_FACTORIES.append(_sink)
    episode.SOURCE_FACTORIES.append(_alerts)


def _settings(plan: Any) -> Any:
    """The bus settings, when the experiment turns the plugin on (``integrations: {agennet: {...}}``)."""
    if 'agennet' not in plan.integrations:
        return None
    from .settings import Settings

    options = dict(plan.integrations['agennet'])
    return Settings.load(options.pop('settings', None), options)


def _sink(plan: Any, bus: Any) -> Any:
    settings = _settings(plan)
    if settings is None:
        return None
    from .bus import KafkaSink

    return KafkaSink(settings.kafka, settings.events_topic, evaluator_events=settings.publish_evaluator_events)


def _alerts(plan: Any, bus: Any, stop: Any) -> Any:
    settings = _settings(plan)
    if settings is None or not any('alert' in (t.kind, t.params.get('on')) for t in plan.scenario.triggers):
        return None
    from .bus import anomaly_alerts

    return anomaly_alerts(settings.kafka, settings.anomaly_topic, bus, stop, set(plan.topology.orgs))
