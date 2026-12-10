# Design decisions

What the code keeps on purpose, and why, for anyone changing it. The docs say how each part behaves.
These are the reasons that aren't visible from the behaviour. Undoing one is fine when its reason no
longer holds: say so in the change, and update this file in the same commit.

- **Agents act only through typed operations.** Don't give agents a backend-specific tool. Typed
  operations can be scoped, audited and validated on their fields, which a command string can't.
  They also let a scenario run unchanged on every backend, and let admission prove a fault is
  repairable through its owner's own tools. Keep the vocabulary near `ovs-ofctl` and ONOS REST, so
  that real repairs and real mistakes stay possible. Raw `shell.*` exists on Mininet only, to compare
  against.
- **Isolation is by construction.** Agents and monitors get an `OrgView` and nothing else. Ground
  truth (`EvaluatorView`, events with `evaluator` visibility) never reaches them, and a fact the
  runner knows reaches an agent as text, not as a shared object. A reviewer of the results checks
  exactly this.
- **Limits live in the gateway, not the prompt.** A rule a model must keep, such as a manager's access
  to its team's nodes or what may change on a shared switch, is enforced where operations pass. A
  model can't talk its way around the gateway, and the prompts stay general guidance.
- **Every metric comes from events.** Keep no number that `nasma report --rescore` can't recompute
  from `events.jsonl`. Metric definitions change during a study, and old episodes must be rescored,
  not rerun.
- **One asyncio loop, one exit stack.** Blocking work runs in threads behind async methods. Every
  resource an episode creates registers its cleanup on the episode's `AsyncExitStack`, and the
  backend reports leftovers, which make the episode invalid. Reliable teardown is what makes the
  next episode trustworthy.
- **Integrations are plugins.** The core never imports `nasma.integrations.*`, and plugins register
  through the `nasma.plugins` entry point. A plugin reads only its own `integrations:` block and
  turns on by it, never by another setting such as the backend's kind. Each translation to an outside
  system's vocabulary stays in that system's folder.
- **The event bus is in-process.** An episode runs on one machine and must reproduce on a laptop and
  in tests, so there is no broker. Kafka is a sink and an alert source from the `agennet` plugin.
  Revisit only if agents become long-lived services on several machines. The bus interface allows a
  new transport without changing producers.
- **Episode ids fingerprint the resolved configuration.** A new field that enters the fingerprint
  renames every finished episode and breaks resume. Keep a new field out of the id while it has its
  default, as `carries_other_traffic` and the router operations do. When a rename can't be avoided,
  say so in the commit message.
- **Parallel workers share only `flock` on episode folders.** There is no coordinator. Docker gives the
  isolation: each worker has its own container and its own ONOS answering to the same name, so the
  experiment and every id are the same in every worker. Static shards would fix the worker count for
  a whole study. A shared ONOS would see every worker's hosts at the same addresses. A controller
  address per worker would change the experiment rather than where it runs.
- **On the testbed, depend on what changes least.** Reach the network through the switches, the
  machines and ONOS directly. Take from the testbed's own service only what nothing else offers, and
  keep all of it in `integrations/netfaultbed/orchestrator.py`. Never rebuild the testbed: journal
  each change's undo before making it, replay the journal at teardown, and compare snapshots. Don't
  offer operations whose effects can't be journaled.
- **Organizations are flat, and teams live in the experiment.** The organization is the unit of
  ownership, tickets, cards and disclosure. Writing teams in the topology would rename every episode
  on it, so a team enters an id only when its treatment uses it. Messages inside a team are
  `team.message`, so `channel.message` keeps meaning a message that crossed an organization boundary.
- **The simulator's BGP follows FRR.** The simulator forwards by a small model of what FRR settles on,
  checked against FRR at every Mininet setup, and an episode doesn't start where they disagree. A
  fault that needs more (iBGP, route maps, communities, MEDs) extends the model and the pinned FRR
  configuration together.
- **The shared-switch mark is on the topology.** `carries_other_traffic` is on the topology, not in
  the testbed's settings and not inferred from `ref`, so the Mininet twin refuses exactly what the
  testbed does. The rule never uses the topology's `subnet`, which is a default and can cover the
  other traffic's hosts too.
- **An episode ends when the incident is over.** The runner stops early only when it can see that
  nothing more will happen. A new detector or trigger has to say whether it is quiet or settled, and
  one that doesn't keeps the old waits.
- **A monitor's `notify` stays, but only as its own organization.** Each organization watches only
  what it owns, and its alerts go only to itself. The key is part of every scenario's monitors, which
  are in its episode ids, so removing it would rename episodes. Plan refuses any other organization.
