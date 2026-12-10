# Extending NASMA

Each extension is one class implementing one interface, plus one registration.
Built-in extensions register in their package's `__init__.py`; your own can live
in a plugin (below) and never touch the core. Model providers are the exception
(below the table). Fault kinds, workloads, sensors and backends declare their
parameters as a pydantic model, so a typo in a configuration fails when the
experiment is planned and the [reference](../reference/configuration.md) lists
them.

| To add | Implement | Register with |
|---|---|---|
| a fault kind | `environment.faults.Kind`: `inject`, `repair`, `check`, `active` (the first three return operations, and `active` reads `check`'s result; each gets the parameters as `p`, validated by its `Params` model) | the `@kind` decorator |
| a workload | `environment.workloads.Workload`: `setup`, `probe`, `observation` (optionally `run`, `invariants`), and `Params` (a subclass of `workloads.base.Strict`) | `environment.workloads.register` |
| a sensor | `environment.sensors.Sensor`: `read`, and `Params` (a subclass of `sensors.base.Strict`) | `environment.sensors.register` |
| a topology generator | a function returning switches, hosts and links | the `@generator('name')` decorator |
| a backend | `environment.backends.Backend`: `up`, `down`, `capabilities`, `apply`, plus the evaluator primitives it supports | `environment.backends.register(name, factory, options)`, with a model of its options |
| a channel | `agents.channels.Channel`: `prompt`, `tools`, `start`, `stop`, `record` | `agents.channels.register` |
| a detector | `agents.monitors.Detector`: `observe` | `agents.monitors.register` |
| an event sink | `telemetry.bus.Sink`: `write`, `close` | `runner.episode.SINK_FACTORIES` |

A model provider implements `agents.models.Model` (`complete`), but there is no
registry for it yet, so it cannot come from a plugin. Adding one changes four
places in the core: the `provider` choices of `ModelSpec`
(`agents/models/base.py`), `create` in `agents/models/__init__.py`, the key
lookup in `missing_key` (`runner/config.py`), and `Episode._agent`
(`runner/episode.py`). An OpenAI-compatible API needs none of this: give its
`base_url`.

## A fault kind

A kind expresses everything in operations, so it works on every backend that
supports them. The repair must use only operations the owner's agent has:
admission applies it through the owner's own view. This kind takes no
parameters; one that does sets `Params` to a subclass of `topology.Strict` (a
pydantic model that refuses unknown keys) and reads them from `p`.

Keep your files outside the repository, here in a folder `mine/` next to the
checkout. The kind and the command line it runs with go in `mine/web_drop.py`:

```python
from nasma.environment.faults import Call, Kind, kind, random_cookie, random_priority
from nasma.environment.operations import Flow
from nasma.runner.cli import app


@kind
class WebDrop(Kind):
    name = 'web_drop'
    description = 'A switch drops TCP traffic to the service port, as a stray ACL would.'
    targets = 'switch'

    def _cookie(self, ctx):  # drawn per scenario and repeat, so no fixed value gives the fault away
        return random_cookie(ctx.rng('cookie'))

    def inject(self, t, p, ctx):
        match = {'protocol': 'tcp', 'tcp_dst': ctx.topology.service_port}
        priority = random_priority(ctx.rng('priority'))
        flow = Flow(priority=priority, match=match, actions=['drop'], cookie=self._cookie(ctx))
        return [Call('flow.add', {'switch': t.node, 'flow': flow.model_dump(exclude_none=True)})]

    def repair(self, t, p, ctx):
        return [Call('flow.delete', {'switch': t.node, 'cookie': self._cookie(ctx)})]

    def check(self, t, p, ctx):
        return Call('switch.flows', {'switch': t.node, 'cookie': self._cookie(ctx)})

    def active(self, t, p, ctx, result):
        return bool(result.data.get('flows'))


if __name__ == '__main__':
    app()  # nasma's command line, with web_drop registered
```

A scenario that uses it, `mine/web-drop.yaml`, puts the rule on the ISP's edge
switch:

```yaml
description: The ISP edge switch drops the customer's web traffic.
topology: small-tree
triggers: [{kind: ticket, to: access}]
faults:
  - kind: web_drop
    target: {node: a1}
```

And an experiment that names it by path, `mine/web-drop-sim.yaml`:

```yaml
description: Admit web-drop on the simulator.
topology: small-tree
scenarios: [../mine/web-drop.yaml]
treatments: [native]
backend: {kind: sim, options: {time_scale: 0}}
```

Admit it from the repository root, which is where relative scenario paths start:

```sh
uv run python ../mine/web_drop.py admit ../mine/web-drop-sim.yaml
```

It prints `web-drop: admitted`. To use the kind with plain `nasma`, make it a
[plugin](#a-plugin) whose `register()` imports the module.
`tests/unit/test_docs.py` runs this example, so it stays correct.

## A backend

A backend implements the operations it can and says so in `capabilities()`,
with a reason for everything it cannot do; scenarios needing the missing parts
are skipped with that reason. Run the conformance suite against it
(`tests/conformance/test_backend.py` shows how a backend is plugged in).

If the network is Linux hosts and Open vSwitch switches, subclass
`environment.backends.linux.operations.LinuxBackend` instead of `Backend`: it
already implements every operation, the evaluator primitives and snapshots as
`ip`, `tc`, `iptables` and OVS commands. The subclass only builds or attaches to
the network (`up`, `down`) and sets `self.shell` to say where commands run
(`linux/shell.py`). `mininet` is the example: `LinuxBackend` plus a
`LocalShell` plus Mininet's own build and teardown.

## A plugin

A plugin is a Python package with a `register()` function, declared under the
`nasma.plugins` entry point. The CLI calls every declared plugin's `register()`
once at start, and the core never imports a plugin. Anything in the table above
can come from a plugin. The repository ships two,
`netfaultbed` and `agennet` (`src/nasma/integrations/`).

This one adds the `web_drop` kind above and an event sink. The files:

```
my-plugin/
  pyproject.toml
  my_plugin/__init__.py
  my_plugin/web_drop.py      # the fault kind above, as it is
```

`pyproject.toml` declares the entry point:

```toml
[project]
name = "my-plugin"
version = "0.1.0"
dependencies = ["nasma"]

[project.entry-points."nasma.plugins"]
my_plugin = "my_plugin:register"
```

`my_plugin/__init__.py` registers what it adds:

```python
class PrintSink:
    """An event sink: `write` gets every event of the episode, `close` comes at its end."""

    def write(self, event):
        print(event.type)

    def close(self):
        pass


def _sink(plan, bus):
    # on only when the experiment says `integrations: {my_plugin: {}}`
    return PrintSink() if 'my_plugin' in plan.integrations else None


def register():
    from nasma.runner import episode

    from . import web_drop  # noqa: F401 (the @kind decorator registers it on import)

    episode.SINK_FACTORIES.append(_sink)
```

Install it next to NASMA (`uv pip install -e ../my-plugin`), and plain `nasma`
knows `web_drop`. A plugin reads only its own `integrations:` block, never
another setting such as the backend's kind, so plugins stay independent of each
other and of the backend in use.

## Checks

`CONTRIBUTING.md`, at the root of the repository, lists the checks a change must
pass. If you changed the vocabulary or a configuration model, regenerate the
reference first: `uv run python scripts/reference.py`.
