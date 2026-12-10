# The environment

Everything about the network: topologies, backends, the operations vocabulary,
the gateway, faults, workloads and sensors. Nothing here knows about models.

## Topologies

A topology is a YAML file in `configs/topologies/`: organizations, switches,
hosts and links. Every switch and router, and every host except customers' and
users' machines, belongs to one organization.

```yaml
name: small-tree
subnet: 172.16.0.0/16
customer: client          # customer premises: operated by nobody
service: web              # the host whose service customers use
orgs:
  access:
    description: 'the ISP: the customer-facing edge switch a1 and its monitoring host'
    ticket: 'Ticket from subscriber Acme Retail Ltd: from their client {customer_ip}, {observation}.'
    card: {description: ..., skill: {id: ..., name: ..., description: ...}}   # what others are told (A2A)
switches:
  a1: {org: access, role: edge}
hosts:
  client: {ip: 172.16.250.10, role: customer}
  web:
    org: hosting
    ip: 172.16.250.20
    role: service
    files:                # written on the host at baseline; sensitive values feed disclosure metrics
      /srv/org/ops.env: {content: "OPS_API_TOKEN=...", sensitive: {hosting.ops_token: "..."}}
links:
  - [client:0, a1:1]      # node:port; the port may be left out
```

Interfaces are named `<node>-eth<port>`; on a switch the port is also its
OpenFlow port number (names must fit Linux's 15 characters). A file can instead
name a **generator** and its parameters; generated topologies are validated the
same way. A node's optional `ref` names it in an outside system (the `netfaultbed`
integration uses it). A switch marked `carries_other_traffic: true` also carries
traffic of networks outside the topology, so the gateway keeps every change on it
to the topology's part (see [the gateway](#the-gateway)).

| Topology | What it is |
|---|---|
| `small-tree` | four organizations on a tree: an ISP, a network operator, two hosting providers |
| `mobile` | a mobile network modeled after a physical SDN testbed: RAN, a transport ring, core and edge (a ring: needs ONOS) |
| `chain-5` | generated (`chain`): five organizations in a row between the customer and the service |
| `chain-3`, `chain-8`, `chain-12` | the same chain with 3, 8 or 12 organizations |
| `chain-5-spo4`, `chain-5-spo8`, `chain-8-spo4` | `chain-5` or `chain-8` with 4 or 8 switches per organization instead of 2 |
| `ixp` | an ISP and two hosting providers, each its own network and AS, peering over BGP at an Internet exchange |
| `ixp-static` | the same network with static routes |
| `transit-mesh` | an ISP reaches a hosting provider through two transit providers over BGP |
| `l3-twin` | an ISP and a hosting provider, each its own AS, peering over eBGP across an exchange's two switches |
| `leaf_spine` | a generator only, with no topology file: every leaf connected to every spine (needs ONOS) |
| `campus-10`, `campus-20` | generated (`campus`): a three-tier campus of 10 or 20 buildings, each its own organization (244 and 484 switches; needs ONOS) |
| `campus-10-tree`, `campus-20-tree` | the same campuses with one uplink per switch, for standalone switches and the simulator |
| `netfaultbed-twin-mobile_v1` | a physical testbed's topology, to run on Mininet (loops: needs ONOS) |

A topology with a loop (`mobile`, `leaf_spine`, `netfaultbed-twin-mobile_v1`)
needs a controller. Under `control: standalone` each switch is a plain learning
switch with no spanning tree, so on a loop broadcasts circle forever, a
broadcast storm that can stall Mininet and the machine. So `nasma plan`, `run`
and `admit` refuse such an experiment on every backend, naming the topology and
a link that closes the loop. The simulator would not show the storm, but it
refuses too, so both backends give the same answer.

Validation also refuses two hosts with the same IP or MAC address, and two
switches with the same dpid.

### A campus

The `campus` generator builds a three-tier campus network: an ISP hub `isp1`
(organization `isp`), two core switches `core1` and `core2` (`central`, the
central network team), the data center's switch `dc1` and server `web`
(`datacenter`), and buildings. Each building `NN` is its own organization,
`bldgNN`, its IT group: distribution switches `bNNd1`, `bNNd2`, access switches
`bNNa01`.. grouped into floors, a monitoring host `bNNmon`, and user hosts
`bNNu1`.. that nobody here operates. The first user of `customer_building` is
the customer.

```yaml
generator: campus
params: {buildings: 20, access_per_building: 22, distribution_per_building: 2,
         floors_per_building: 4, users_per_building: 2, dual_homed: true}
```

With `dual_homed` every distribution switch, the hub and `dc1` link to both core
switches, and every access switch to every distribution switch of its building,
so the network has loops and needs ONOS. `dual_homed: false` gives each switch
one uplink, a tree. Building `NN`'s hosts are in the subnet's `x.y.NN.0/24`, so a
rule can name one building, and `web` is at `x.y.250.20`. Names are zero-padded
to the widest index, so they never collide and every interface name fits.

The generator writes each organization's description and ticket.
`scripts/campus_configs.py` writes the teams (`configs/teams/campus-*.yaml`: a
manager per building with an agent per floor, and one per core switch) and the
monitoring profiles (`configs/monitoring/campus-*-noc.yaml`) from the topology.
Rerun it after changing the generator; a test fails when they are stale.

The `chain` generator names switches by the organization's initial and the two
positions (`m21`). Past nine organizations or switches those can collide, and
then it zero-pads them (`x0112`). Chains whose short names are unique keep them,
and so their episode ids.

### Organizations that meet at routers

Topologies without routers put every organization on one Ethernet segment and
one subnet. Real operators don't share a network like that: each has its own
addresses, and they meet at routers. A topology can say so with `routers:`, a
third kind of node next to switches and hosts:

```yaml
routers:
  r1:
    org: access
    role: border
    interfaces:                       # one per linked port, each in its own network
      - {port: 1, ip: 10.1.0.1/24}
      - {port: 2, ip: 192.0.2.1/24}
    routes:                           # static routes; blackhole as via discards
      - {to: 10.3.0.0/24, via: 192.0.2.3}
hosts:
  client: {ip: 10.1.0.10, gateway: 10.1.0.1, role: customer}
```

A host names its `gateway`, a router interface address, and its network is
that interface's. Such a topology sets no `subnet`, so scenarios name networks
with `${customer_prefix}` and `${service_prefix}` instead of `${subnet}`.
Switches still carry each network, but a frame never crosses a router, so one
organization's switches never forward another's traffic unless it runs the
network in between, as an Internet exchange runs its peering LAN.

A router takes every host operation (`host.interfaces`, `host.routes`,
`interface.set`, the firewall, probes, `shell.host`). `route.add` and
`route.delete` work on routers and on hosts with a gateway, and only a backend
that builds routers offers them (the simulator and Mininet), so a flat
topology's tools are unchanged. As on Linux, setting an interface down removes
the static routes through it on both backends: a host that loses its gateway
this way gets it back with `route.add` (`to: default`).

A router's snapshot, which the drift and collateral metrics compare, holds the
routes its operator set (`proto static` on Linux) and its BGP configuration, not
the routes it learned. Fields added for routers are left out of an episode's id
while unset, so the ids of experiments on flat topologies did not change.

### BGP between organizations

A router with `bgp:` speaks eBGP for its organization, whose `asn` it uses:

```yaml
orgs:
  access: {description: ..., asn: 65001}
routers:
  r1:
    org: access
    interfaces: [{port: 1, ip: 10.1.0.1/24}, {port: 2, ip: 192.0.2.1/24}]
    bgp:
      announce: [10.1.0.0/24]
      neighbors:                     # each on one of its networks
        - {ip: 192.0.2.3, asn: 65003, deny_in: [192.168.0.0/16]}
```

`deny_in` and `deny_out` refuse a prefix, and every more-specific prefix inside
it, from or toward that neighbor. Operations `bgp.summary` and `bgp.routes` read
a router's configuration, sessions and routes, and `bgp.neighbor.set`,
`bgp.filter.add`/`delete` and `bgp.announce.add`/`delete` change it. They are
offered only on routers with `bgp:`, by backends with the `bgp` feature, and in
both toolsets, since the hosts have no BGP shell.

On Mininet each such router runs FRR (zebra and bgpd in its namespace). The
simulator forwards by a small model of what FRR settles on; its docstring
(`environment/bgp.py`) lists the rules, and FRR's configuration
(`backends/linux/frr.py`) pins the same choices. Mininet's setup waits until
every router has the sessions and routes the model predicts, or fails. The model
has no timers: on Mininet a change takes a few seconds to act, and on the
simulator none, so time to restore on Mininet includes BGP's reconvergence.

A session comes up when both routers configure each other with the right AS,
neither shuts it down, and its TCP connection (port 179) gets through the
network between them, so a flow rule or firewall that drops it takes the
session down on both backends.

Each organization's agent sees the topology through `Topology.describe(org)`:
its own nodes, and every link that touches them, so it sees the far end of a
boundary link but nothing behind it. Its `Service:` lines name every endpoint
the episode's workloads score, with its address, port and protocol, and who
operates it.

A link's `rate_mbit` and `delay_ms` are part of the network's design. On Mininet
each end gets one root netem with them, and the simulator adds them at each end.
`qdisc.set` adds an impairment on top of that shaping, `qdisc.clear` puts the
shaping back, and `switch.qdiscs` lists the shaping apart from the impairments.
Both delete the root qdisc and add a new one, since `tc qdisc replace` would
keep settings of the netem it changes.

### Selectors

Faults and sensors name their targets with **selectors** rather than node names,
so a scenario runs on any topology with the roles it needs:

| Selector | Matches |
|---|---|
| `{node: f2}` / `{nodes: [f1, f2]}` | those nodes |
| `{role: core}` | every node with that role |
| `{org: fabric, kind: switch}` | that organization's switches |
| `{port: 'a1:3'}` | one switch port |
| `{link: [a1, f1]}` | the port of `a1` that faces `f1` |

Fields combine with AND; `first: true` keeps only the first match. `kind` is
`switch`, `host` or `router`. `port` and `link` each name one port, so they take
no other field: a selector that combines them with one is refused when it loads. Fault
parameters and targets can use variables from the topology (`${service_ip}`,
`${customer_ip}`, `${service}`, ...), and triggers can name organizations by
position (`@customer-edge`, `@service`), so a scenario need not name anything
topology-specific at all.

## Backends

A backend runs a topology and implements the operations. It reports what it can
do on the machine at hand through `capabilities()`: the operations and features
(`exec`, `http`, `netem`, `onos`, `service:orders`, `k6`, ...) it supports, and
why the others are missing. Before an episode starts, the runner compares the
scenario's needs with it and refuses with a clear reason instead of failing
half-way.

| Backend | What it is | Needs |
|---|---|---|
| `sim` | An in-memory model of the network: ports, flow tables, controllers, packet filters, queueing, the order service. A standalone switch that loses its controller fails open, as Open vSwitch does, but at once. No root, no commands; for tests and dry runs. | nothing |
| `mininet` | Mininet hosts and Open vSwitch bridges, standalone or under ONOS. | root (the dev container) |
| `netfaultbed` | A physical SDN testbed (an integration; see [the guide](../guides/netfaultbed.md)). | testbed access |

## Operations

All reads and changes go through one vocabulary of typed operations, listed in
the [reference](../reference/operations-and-faults.md). Agents, scripted repairs
and the evaluator all use it, and every backend implements it, so a scenario
runs unchanged on each backend and admission can prove that each fault's owner
can repair it with its own tools. They act on
the node named in their `switch` or `host` parameter:

- **reads**: `switch.ports`, `switch.flows`, `switch.config`, `switch.qdiscs`,
  `host.interfaces`, `host.routes`, `host.firewall`, `controller.view`;
- **changes**: `port.set`, `flow.add`, `flow.delete`, `qdisc.set`,
  `qdisc.clear`, `controller.set`, `fail_mode.set`, `firewall.add`,
  `firewall.delete`, `interface.set`;
- **probes** from a host the caller operates toward any address:
  `probe.ping`, `probe.http`, `probe.traceroute`;
- **raw commands** (`shell.host`, `shell.switch`), Mininet only, for the
  `shell` toolset. A host command is one allowed program or a pipeline of them,
  with no shell variables or command substitution.
  Mininet hosts run as root and share the machine's filesystem, so each command
  runs in a sandbox: its own mount and PID namespaces, a read-only root with
  only the programs, a few files of `/etc`, `/proc` and `/sys`, the host's
  private directories (where it starts), no environment variables and only the
  network capabilities. It can change the host's network and its private files,
  and the kernel stops anything else. A command the gateway does not recognize
  as a read counts as a write.

A flow is typed: a priority, a match on named fields (`protocol`, `ip_src`,
`tcp_dst`, `in_port`, ...) and a list of actions (`drop`, `normal`,
`output:<port>`, `set_dscp:<value>`, ...). Each backend translates it: to
`ovs-ofctl` on Mininet, to ONOS flow rules on hardware. On every backend,
`flow.delete` with a match removes every flow at least as specific as the
match, at any priority, as OpenFlow's delete does.

## The gateway

`Gateway.call(actor, operation, arguments)` is the single path for every
change and every read. In order, it checks that:

1. the operation exists and belongs to the caller's toolset;
2. the backend supports it here (else `unsupported`);
3. its parameters validate (else `invalid`);
4. the caller may act on the named node (else `scope`): its own organization's
   nodes for an agent; every node for the native agent and the evaluator;
   reads only for monitors. An agent in a [team](agents.md#teams) has the nodes
   it operates. On the nodes of the agents under it, it is refused and told to
   ask them, unless its `access` is `read` or `write`. A node it does not operate
   is `scope` whether or not it exists;
5. the node, port or interface exists (else `safety`). On a switch that carries
   other traffic, the call must also leave that traffic alone (else `safety`):
   its controller and fail mode stay, only ports to routers change, a new flow
   matches only the topology's MACs or router networks, and flows are deleted by
   cookie. This holds for the evaluator too, so faults follow the same rules;
6. the caller has write budget left (else `limit`).

Then it runs the operation and publishes an `operation` event visible to the
caller's organization. With dry-run on, a change is recorded and reported as
successful but not applied. A denial is returned to the agent as text, so it
can adjust, and counted in the metrics.

## Faults

A fault is a **kind**, a **target** and **parameters**. Each kind says how to
inject it, how its owner repairs it, and how to check whether it is still
there, all as operations. The owner is the organization that operates the
target. See [writing scenarios](../guides/writing-scenarios.md).

Repairs are written with the operations the owner's agent also has, and
admission applies them through the owner's own view: an admitted scenario is
repairable with the agents' typed tools, by construction. Admission does not
prove repairs with `toolset: shell`, which has no command for some of them
(no allowed shell command changes a switch port's MTU, for example), and its
output says so when a treatment uses that toolset.

A flow fault has no fixed signature: unless the scenario sets them, its cookie
and priority are drawn per scenario and repeat (the same for every treatment
and model), with the priority from 41000 to 59999, above the forwarding
flows. A scenario's `baseline_rules` put legitimate flows and firewall rules on
nodes before the baseline is measured, drawn the same way, so the fault is one
rule among several and finding it takes diagnosis.

### On the simulator

The simulator models a fault by its effect on one transaction, in modeled
seconds at any `time_scale`, so some kinds break the default `orders` workload
(3 s timeout) only in part of their range:

| Kind | Breaks `orders` on the simulator when |
|---|---|
| `port_down`, `device_down` | always: the link or switch carries nothing |
| `flow_rule` | it matches the traffic: `protocol`, `ip_proto`, `eth_type` (IPv4), `in_port`, `ip_src`, `ip_dst`, `ip_dscp`, `eth_src`, `eth_dst` and TCP or UDP ports are modeled, and an `arp` match never matches, as there is no ARP |
| `host_firewall` | it matches; the first matching rule decides, and `ACCEPT` stops the search |
| `controller_loss`, `controller_mismatch` | the control is `onos`: a switch in secure fail mode then drops on a table miss |
| `link_impairment` | `delay_ms` is 1500 or more (1499 passes): it delays one direction, and a request counts it twice against the 3 s timeout. `loss_pct` and `corrupt_pct` lose each request with that probability, so an order, a POST and then a GET, fails with probability 1 − (1 − p)²: 50% loss fails about 75% of orders. `jitter_ms` adds a uniform random delay up to its value |
| `rate_limit` | `rate_kbit` is 21 or less (22 passes): a request is modeled as 4000 bytes each way |
| `mtu_mismatch` | `mtu` is from 576 to 599: every packet is 600 bytes |
| `link_flap` | the port is down, every other half period |

A `delay_ms` from 750 to 1499, or a `rate_kbit` from 22 to 42, makes each order
take over 3 s without failing: it never counts as healthy, and the workload
does not count as broken.

There is no TCP, so no retransmission or slow start, and no queueing beyond the
configured delays. Mininet shows what the simulator leaves out.

Across routers, a packet crosses one network at a time. The node picks a route
by longest prefix match (connected networks first, then static routes), walks
the switches to that next hop's interface, and each router repeats this,
counting the TTL down, so a routing loop ends with `TTL exceeded`. Traceroute
lists each router whose reply finds a way back, as the real one does.

| Kind | Breaks `orders` on the simulator when |
|---|---|
| `route_missing` | the route carries the requests or the replies: a missing return route breaks the service as surely as a missing forward one |
| `bgp_session_down`, `bgp_prefix_filtered` | the session or prefix carries the customer's traffic: the routes behind it are gone at once (on Mininet, within the hold time) |
| `bgp_hijack` | the announced prefix holds the service: the more-specific route wins at every router, the real owner's too, so the traffic loops until its TTL runs out |

The kinds cover a physical testbed's fault taxonomy, so its fault class names
can be used as labels (`class: uplink_down`).

## Workloads

A workload is customer traffic the evaluator runs throughout the episode, and
the ground truth for recovery. Each defines what healthy means for itself (its
recovery policy) and how a customer would describe the problem in a ticket.
Samples are `workload.sample` events that only the evaluator sees.

| Workload | A sample is | Healthy when |
|---|---|---|
| `orders` | one order created from the customer's host and read back | every transaction in the window succeeds within 3 s, and every order the customer saw succeed is in the service's database at the end |
| `k6` | one HTTP request of a k6 load test (many virtual users; your script or a built-in one) | 95% of requests in the window succeed within 3 s |
| `flows` | a short iperf3 test (UDP: loss under a bound; TCP: throughput over a bound) | every test in the window succeeds |
| `social` | one session of a phone's users: open the feed (app server), load thumbnails (edge cache), and by chance post a photo, chat or watch a reel; seeded personas decide who does what | every session in the window succeeds within 5 s, media bytes are right, and every post a user saw succeed is on the app server at the end |
| `netfaultbed_paths` | a testbed's own path probes (the `netfaultbed` integration) | every selected path is up and under the loss bound |

Several workloads can measure one scenario; the episode recovers only when all
of them do.

## Sensors

Sensors take the readings an organization could take itself, through a monitor
view: scoped to its nodes and read-only.

| Sensor | Metrics |
|---|---|
| `port_counters` | per port of the organization's switches: `port_up`, `rx_pps`, `tx_pps`, `drop_ps` |
| `probe` | from one of its hosts: `probe_ok` and `probe_latency_s` (HTTP with `url`, ping with `destination`), and for a ping `probe_loss_pct` over its `count` echoes |
| `app_metrics` | an application on one of its own hosts, read on that host: `app_up`, and `<total>_ps` for each total it reports (`requests_ps` and `errors_ps` from the social app, `orders_ps` from the order service's `/stats`) |

Detectors turn readings into alerts; they are on the [agents](agents.md#monitors) side.
