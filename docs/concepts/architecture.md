# Architecture

The code has four areas, a shared `tools` module, and one rule about how they depend on each other.

```
              runner           configuration, episodes, experiments, admission, CLI
             /      \
     environment    agents     the network side  |  the actor side (never import each other)
             \      /
            telemetry          events, bus, sinks, metrics
                |
              tools            the Tool type both sides share
```

`integrations/` sits outside this picture: plugins that implement the core's
interfaces for outside systems, loaded through an entry point and never
imported by the core. The import contracts in `pyproject.toml` enforce all of it (`uv run lint-imports`).

## The interfaces

Each extension point is a small protocol, so a new fault, workload, channel or
backend is one new file. A model provider also needs a few lines in the core
([extending](../guides/extending.md)).

![Each interface and its implementations. Dark blocks come from the NetFaultBed and AgenNet plugins; a dashed block is where a new implementation goes.](../figures/overview-blocks-ink.svg#gh-light-mode-only)
![Each interface and its implementations. Dark blocks come from the NetFaultBed and AgenNet plugins; a dashed block is where a new implementation goes.](../figures/overview-blocks-mist.svg#gh-dark-mode-only)

| Interface | Area | Implementations |
|---|---|---|
| `Backend` | environment | `mininet`, `sim`, `netfaultbed` (integration) |
| fault `Kind` | environment | `port_down`, `flow_rule`, `host_firewall`, `bgp_session_down`, ... ([all](../reference/operations-and-faults.md)) |
| `Workload` | environment | `orders`, `k6`, `flows`, `social` |
| `Sensor` | environment | `port_counters`, `probe`, `app_metrics` |
| `Model` | agents | OpenAI-compatible, Anthropic, oracle, noop; record and replay for tests |
| `Agent` | agents | `HarnessAgent` (our loop), `ExternalAgent` (MCP) |
| `Channel` | agents | `none`, `direct`, `a2a` |
| `Detector` | agents | `threshold`, `zscore` |
| `Trigger` | runner | `rule` (on `alert`, `break`, `fault`, `change`, `message`); `ticket`, `alert`, `escalate` |
| `Sink` | telemetry | JSONL, Kafka (integration) |

## An episode

`runner/episode.py` is the only place that knows every area. An episode moves
through phases, each announced with an `episode.phase` event:

1. **deploy**: check that the backend can run the scenario here
   (`Backend.capabilities()`), check for leftovers, build the topology.
2. **baseline**: start the workloads and wait until they succeed; write each
   host's private files; snapshot every operated node.
3. **act**: start the channel, give each agent its organization's tools, and
   put every agent on call, idle, before any fault. Then **inject**: apply the
   scenario's faults as the evaluator and wait until the workloads fail. The
   scenario's triggers hand work over as things happen: an alert as it fires,
   a ticket once the failure is observed. The agents run until they finish, their budget runs out or
   the deadline passes. The workloads keep sampling throughout and for a tail
   period afterwards. Once the incident is over (recovered since the last change,
   monitors normal, nothing more to come, nobody working), the episode stops
   waiting.
4. **measure**: check whether each fault's root cause is still there, snapshot
   again, and check the workloads' invariants.
5. **teardown**: always runs, from one exit stack; anything left behind
   invalidates the episode.

Everything that happens is an event. The summary is computed from the events
afterwards ([telemetry](telemetry.md)).

## Who sees what

The environment hands out two kinds of view:

- an **`OrgView`**: one organization's tools, scoped to the nodes it operates.
  Agents and monitors get only this, so ground truth never reaches them. An
  agent in a [team](agents.md#teams) gets part of it: the nodes it operates. By
  default, a manager asks the agents under it about theirs.
- an **`EvaluatorView`**: every operation on every node, fault injection,
  workloads and snapshots. Only the runner holds it.

Every operation, from either view, passes through the **gateway**, which
validates it, checks scope, safety and limits, runs it on the backend and
records it ([environment](environment.md#the-gateway)).
