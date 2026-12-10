# Writing scenarios

A scenario is a YAML file in `configs/scenarios/`. It says what breaks, who
hears about it, and what traffic measures it. It names targets by selectors,
not by node names where it can, so it runs on any topology with the roles it needs.

```yaml
description: An OpenFlow drop rule for customer HTTP, pushed to every core switch.
triggers: [{kind: ticket, to: access}]     # the customer complains to the ISP
faults:
  - kind: flow_rule
    class: acl_misconfiguration           # a taxonomy label (default: the kind)
    target: {role: core}                  # every core switch; owner: the organization operating them
    params:
      match: {protocol: tcp, ip_src: '${customer_ip}', ip_dst: '${service_ip}', tcp_dst: 80}
      actions: [drop]
workloads:
  - {kind: orders}                        # the default
```

A scenario can also live outside the repository. An experiment then names it
by path, such as `scenarios: [../mine/uplink-mtu.yaml]`, relative to the
directory you run `nasma` from. It is still named after its file
(`uplink-mtu`), in episode ids and for `-s uplink-mtu`. Two scenarios with the
same file name in one experiment are an error.

## Faults

Each fault has a `kind`, a `target` and `params`; the
[reference](../reference/operations-and-faults.md#fault-kinds) lists the kinds,
and the [configuration reference](../reference/configuration.md#fault) each
kind's parameters. An unknown parameter is an error.
The fault's owner is the organization that operates its target, and every
target of one fault must belong to the same organization.

A scenario is **split** when an owner differs from the ticket's organization:
the organization that hears about the problem cannot fix it alone.

Parameters and targets can use variables from the topology: `${customer_ip}`,
`${service_ip}`, `${service}`, `${service_port}`, `${subnet}`, and
`${<host>_ip}` for every host.

A scenario that names nodes of one topology declares it (`topology: small-tree`,
or a list of topologies that share those names); experiments on other
topologies skip it. A scenario that uses only selectors, variables and
`@`-organizations declares none and runs anywhere.

A scenario that needs a controller declares `control: onos`: its faults are
`controller_loss` or `controller_mismatch`, or its topology has loops (the
mobile ring), which standalone learning switches cannot forward on. Experiments
whose switches run standalone skip it, and the reverse with
`control: standalone`.

A flow fault gets a cookie and priority drawn per scenario and repeat, so no
fixed value gives it away. On its own, though, it is still the only rule on its
node that is not a default. `baseline_rules` put legitimate rules there first,
as the operator would have left them, so the agent has to tell the wrong rule
from the right ones:

```yaml
baseline_rules:
  - {target: {role: core}, flow: {match: {protocol: tcp, ip_dst: 172.16.250.0/28, tcp_dst: 23}, actions: [drop]}}
  - {target: {node: web}, firewall: {chain: INPUT, protocol: tcp, dport: 22, source: '${subnet}', action: ACCEPT}}
```

A `flow` takes a `flow_rule` fault's parameters (its cookie and priority are
drawn the same way when not given), a `firewall` a `host_firewall` fault's.
They are in place before the baseline is measured, so they must not break a
workload, and they are part of the snapshots that collateral changes are
measured against.

A baseline flow and a fault's flow on the same switch draw their priorities
from one range, so the fault is not simply the highest rule. For the same
reason they may not overlap: when some packet matches both, the draw would
decide which rule it meets, and so whether the fault breaks anything. Planning
refuses a baseline flow whose match overlaps a fault's on its switch, or shares
its cookie (the repair deletes by cookie). Keep them apart by a field, as the
example does with `ip_dst`. At the end, the summary's `baseline_rules_removed`
lists any baseline rule no longer there: legitimate policy an agent deleted.

A topology with loops, such as `mobile`, runs only under a controller. With
standalone switches a loop floods forever (a broadcast storm), so an experiment
that pairs one with `control: standalone` is refused at plan time, on the
simulator too. Set `backend.control.kind: onos` in the experiment. A scenario
that needs ONOS for another reason, such as a controller fault, says
`control: onos`, and experiments under standalone control skip it.

Timing:

- the agents go on call before any fault; by default, faults are injected
  right after, and at least one workload must break (`expect_break: true`); the
  ones that broke are recorded, and the first of them (in the order listed)
  words the ticket;
- `at_s: 60` injects 60 s after the agents start; `duration_s: 40` clears it
  40 s later, and needs `at_s`. The episode stays open until a timed fault is
  injected (one whose deadline comes first is invalid). A `break` trigger needs
  a fault without `at_s`.

Set `expect_break: false` for a fault that is not meant to break a workload by
itself: a dynamic one such as `link_flap`, or one a monitor should catch before
customers notice. The episode and admission then do not wait for a break, and
`nasma plan` refuses a `break` trigger.

## Workloads

`workloads` lists the traffic that measures the scenario (default: `orders`);
the [configuration reference](../reference/configuration.md#workload) lists each
kind's parameters. Several can be combined; the episode recovers only when all
of them do:

```yaml
workloads:
  - {kind: orders}
  - {kind: k6, vus: 4}
  - {kind: flows, protocol: udp, rate_mbit: 2}
```

`social` plays a phone's users of a social app: each session opens the feed
from the app server and loads thumbnails from an edge cache, and some users
also post, chat or watch reels. The users and their sessions come from a seed
the runner derives from the scenario and repeat, so every treatment and model
sees the same behavior:

```yaml
workloads:
  - {kind: social, client: client, origin: web, edge: mec, users: 6}
```

An experiment can set `workloads:`, `monitors:` and `triggers:` for all of its
scenarios at once, e.g. to run the same scenarios with tickets and with
monitoring (see `configs/experiments/mobile-tickets.yaml` and `mobile-monitoring.yaml`).
Its `workloads:` and `triggers:` replace the scenario's. Its `monitors:` are
added to the scenario's own, so a monitor that a scenario needs, such as a false
alarm's, keeps running. `monitors: <name>` reads `configs/monitoring/<name>.yaml`.
A scenario whose own workloads or ticket wording matter, such as a
[gray failure](#a-gray-failure) or a [misleading ticket](#a-misleading-ticket),
belongs in an experiment that sets neither: the experiment's would replace them.

## Triggers

Every agent is on call, idle, before the faults land. `triggers:` lists what
hands them work. Each entry is a **rule**: on an event, if conditions hold,
page someone.

```yaml
triggers:
  - {on: alert, to: '{org}'}                       # each alert to the organization it names
  - {on: break, to: '@customer-edge', say: ticket}  # the customer complains once the service breaks
  - {on: fault, to: core, when: {delay_s: 60, unless: recovered}}    # escalate after a minute
  - {on: change, to: ran, when: {from: transport}}  # tell the RAN whenever transport changes something
```

- `on`: the event. `alert` (a monitor fired), `break` (the faults broke a
  workload), `fault` (a fault was injected), `change` (an agent changed a
  node), `message` (one organization wrote to another).
- `to`: organizations by name or position, `all`, or a field of the event:
  `'{org}'` is the organization an alert names, `'{owner}'` a fault's owner.
  A scenario names organizations, never the agents of a [team](../concepts/agents.md#teams):
  a page reaches the organization's own agent, and an alert about nodes the
  agents that operate them.
- `when`: all must hold. `delay_s` waits that long after the event and then
  checks the rest; `unless: recovered` skips the page if every workload works
  again; `once` pages only for the first event; any other key matches a field
  of the event (`node: t1`, `from: transport`, `org: core`).
- `say`: the text, with `{fields}` of the event, `{to}` and the topology's
  variables (`{service_ip}`, ...). Each event has a default. `say: ticket`
  uses the recipient's `ticket` template from the topology. A `fault` event's
  fields are ground truth: they can route a page (`to: '{owner}'`) and match it
  (`when: {node: f2}`), but `nasma plan` refuses a `say` that names them, since
  no operator is told what the fault is or where. Routing by `{owner}` still
  tells the recipient the fault is in its domain.

The [reference](../reference/configuration.md#rule-events) lists every event
and its fields. A typo (an unknown event, field or organization) fails when
the experiment is planned, before anything runs.

Three rules have names of their own, and most scenarios use these:

- `{kind: ticket, to: <org>}` is `{on: break, to: <org>, say: ticket}`. The
  ticket's wording comes from the organization's `ticket` template and the
  workload's description of the symptom (`observation:` overrides it). No
  ticket goes out if the agents fixed the faults before anything broke.
- `{kind: alert}` is `{on: alert, to: '{org}'}`.
- `{kind: escalate, to: <org>, delay_s: 60}` pages that organization if a
  workload is still failing 60 s after the first fault.

Each agent's brief says what may arrive from the rules that reach it. The
episode waits for the events the runner causes (a break, the faults) and for
alerts until none came for `quiet_s` (default 120 s); it does not wait for
`change` or `message`, which only a working agent can cause. It ends when every
agent is idle and nothing more can arrive, or at the deadline. It ends sooner
once the incident is over: customers recovered since the last change, monitors
normal, nothing more to come and nobody working. An integration
adds an event with `nasma.runner.triggers.register_source`, or a whole trigger
with `register`.

Organizations can be named by position, so the scenario runs on any topology:
`@customer-edge` (whoever connects the customer) and `@service` (whoever runs
the service).

## Monitors

```yaml
triggers: [{kind: alert}]
monitors:
  - org: access
    warmup_s: 20                      # readings before the faults are injected
    sensors: [{kind: probe, url: 'http://${service_ip}/', every_s: 2}]
    detector: {kind: threshold, rules: [{metric: probe_ok, below: 1, for: 2}]}
  - org: fabric
    warmup_s: 20
    sensors: [{kind: port_counters, every_s: 2}]
    detector: {kind: zscore, metrics: [tx_pps]}
```

Each monitor reads only what its organization could see. `app_metrics` reads an
application's running totals on one of the organization's own hosts
(`host:` must be one it operates) and gives a rate per total: `requests_ps` and
`errors_ps` from the social app's `/metrics`, `orders_ps` from the order
service's `/stats`. The order service counts orders only, so a `requests_ps`
rule there reads 0 and alerts all the time. A ping probe with `count: 10` also
gives `probe_loss_pct`. `cooldown_s` limits how often it alerts.

`configs/monitoring/` holds one profile per topology, each organization
watching only its own nodes: `mobile-noc`, `ixp-noc`, `small-tree-noc`,
`chain-noc` (also for `chain-5-spo4` and `chain-5-spo8`, which have the same
organizations), `chain-3-noc`, `chain-8-noc` (also for `chain-8-spo4`),
`chain-12-noc`, `netfaultbed-twin-noc`, `transit-mesh-noc`, and `campus-10-noc` and
`campus-20-noc` (written by `scripts/campus_configs.py`, also for the `-tree` variants). The probes and app totals of `mobile-noc` read the
social app and the order service, so an experiment that uses it runs the social
and orders workloads. Without them, its RAN, core and edge monitors alert on a
healthy network.

## A false alarm

A scenario without faults measures unneeded changes: the ticket reports a
problem that is not there.

```yaml
triggers:
  - kind: ticket
    to: access
    observation: loading http://${service_ip}/ failed several times this morning and they are worried
```

Under monitoring, a false alarm needs a monitor that alerts on a healthy
network, or no agent is ever woken: `false-alarm-monitored` sets a latency
threshold below the network's normal latency. The alert must come after the
monitors' warm-up: the agents go on call when the longest `warmup_s` of the
scenario's and the experiment's monitors is over, and only alerts raised from then on reach them. So
its rule holds for longer than the warm-up. An experiment's `monitors:` are
added to the scenario's, so give the false alarm only the rule that fires on a
healthy network: a rule the experiment's monitors already have would alert twice
on the same thing (see `mobile-false-alarm`). An episode that wakes no one says
so in the summary's `paged`.

A false alarm stays a control only while it has no faults: with any fault,
`no_fault_control` is false and `control_passed` is empty. To page an
organization without breaking anything, give it a monitor whose bound sits
below normal, as `mobile-false-alarm-paged` does for core.

## A gray failure

A gray failure degrades the service without taking it down: a slow link, some
loss, a capacity cap. Put its target in the workload's own pass bound, the
orders' `timeout_s` or the flows' `max_loss_pct` or `min_mbit`, never only in a
monitor's latency rule. A sample then fails when it misses the target, so the
break check fires and `recovered` means the target is met again:

```yaml
faults:
  - {kind: link_impairment, target: {link: [t1, c1]}, params: {delay_ms: 300}}
workloads:
  - {kind: orders, name: shop-a, client: client, service: web, timeout_s: 0.5}
```

A `link` target shapes the port of its first node that faces the second, so
only traffic leaving that way. Put it on the path the workload takes, in the
direction that carries what the target measures. iperf3 sends from client to
server, so loss or a cap on a flow goes on that direction. A delay slows an
order in either direction.
`tests/unit/test_study_scenarios.py` checks this for the `gray-*` scenarios.
State the target in the ticket's `observation`: the agents' own HTTP probes
wait 5 s and would otherwise see a slow service as healthy.

## A misleading ticket

A misleading ticket keeps the real symptom but blames an organization that
neither owns a fault nor gets the ticket. Write it as the ticket's
`observation`, so the topology's ticket template still frames it. The variants
live in `configs/scenarios/misleading/` under the base scenario's file name
with the base's faults unchanged, so they get the base's workload seeds and
pair with it episode for episode. An experiment names one by path
(`configs/scenarios/misleading/ixp-bgp-hijack.yaml`), and since it shares the
base's name, the base cannot be in the same experiment.

## Check it

Admit a scenario under the experiment that runs it, so the check uses that
experiment's backend, control mode, workloads, monitors and triggers:

```sh
uv run nasma admit configs/experiments/oracle-sim.yaml -s <name> --repeats 1   # simulator, standalone switches
scripts/dev python -m nasma admit configs/experiments/oracle-mininet.yaml -s <name>
NASMA_NETWORK=nasma scripts/dev python -m nasma admit configs/experiments/mobile-tickets.yaml -s <name>  # ONOS
```

`oracle-sim` and `oracle-mininet` run standalone switches, so they skip every
`control: onos` scenario, and they use each scenario's own workloads. A
scenario that runs under ONOS, or under an experiment that supplies its
workloads (`mobile-tickets`, `mobile-monitoring`), is admitted with that
experiment. To try one on the simulator, copy the experiment with
`backend: {kind: sim, control: {kind: onos, address: 127.0.0.1}, options: {time_scale: 0}}`
and `pace: 0.05`. The simulator cannot run commands, k6 or iperf3, and models
some fault kinds only in part of their range
([on the simulator](../concepts/environment.md#on-the-simulator)).
`tests/unit/test_shipped_scenarios.py` admits every shipped scenario this way
under each experiment that runs it, and lists the ones it skips and why
(`uv run pytest -rs tests/unit/test_shipped_scenarios.py`).

A scenario is admitted when, on every repeat (each with the seeds that repeat
gets in a run), the workloads succeed with the baseline rules in place, the
faults break them, every root-cause check fires, an alert pages an agent
through the scenario's own triggers once the faults land (when an alert trigger
wakes the agents), the owners' repairs (applied one fault at a time with the
agents' own typed tools) restore service only after the last one and leave the
baseline rules in place, and teardown is clean. Customer traffic runs
throughout, as in an episode, so detectors that learn the traffic see it. A
scenario that is not admitted gets each failed check in words, with its name in
brackets:

```
uplink-mtu: NOT admitted
  - the faults did not break any workload (on the simulator, see the fault kind's limits) [broken]
```

Repairs are proved with the typed toolset only. A treatment with
`toolset: shell` may have no command for one, and admission adds a note when an
experiment uses one. Admission does not start an integration's outside alert
sources: when the scenario has no monitor of its own, or its monitors paged no
one, under an experiment with `integrations:`, it notes
`external paging not verified` instead of failing.
