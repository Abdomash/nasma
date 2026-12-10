# Running on a real testbed

The `netfaultbed` integration (`src/nasma/integrations/netfaultbed/`) binds NASMA
to a real SDN testbed: OpenFlow switches under ONOS, plus Linux machines reached
over SSH that run Open vSwitch bridges and hosts. This page is for people who have
such a testbed.

NASMA needs:

- SSH and passwordless `sudo` on every machine.
- Each host in a network namespace of its own, held by a process named
  `mininet:<host>`, as Mininet makes them.
- The testbed's own service, to hold the testbed and check that it is ready.
  `orchestrator.py` is the only file that knows its API.

The testbed's own safeguards do not see NASMA's changes, so hold the testbed, or
agree on a slot, before a run. Nothing about the testbed is committed: its
addresses go in `settings.local.yaml` and its topologies in
`configs/topologies/*.local.yaml`, which git ignores. Run every command from the
repository root.

## 1. Settings and secrets

```sh
cp settings.local.yaml.example settings.local.yaml   # then fill in the netfaultbed: section
```

Put the two secrets in the environment or in `.env`: `NETFAULTBED_TOKEN` and
`NETFAULTBED_ONOS_PASSWORD`. The settings file refers to them and never holds them.

## 2. The topology

Each node's `ref` says where it runs: `MACHINE:NAME` for a node on a machine
(`m1:s11`), a bare name for a switch reached only through ONOS (`S1`). Node names
must be the testbed's own. Write the file by hand, or import it when the testbed
describes its topology in the format `import-topology` reads:

```sh
uv run python -m nasma.integrations.netfaultbed import-topology \
    TOPOLOGY.yaml INVENTORY.yaml -o configs/topologies/netfaultbed-NAME.local.yaml
```

With `--twin`, the command writes the same network without testbed references, to
run on Mininet first. The repository keeps one twin,
`configs/topologies/netfaultbed-twin-mobile_v1.yaml`, run by
`configs/experiments/netfaultbed-twin.yaml`.

## 3. Check and run

Copy `configs/experiments/netfaultbed-example.yaml` to `netfaultbed-example.local.yaml`,
set `topology` and `control.address`, then:

```sh
uv run nasma doctor -e configs/experiments/netfaultbed-example.local.yaml
uv run nasma run configs/experiments/netfaultbed-example.local.yaml
```

`doctor` checks every part NASMA needs to reach. `configs/experiments/netfaultbed-bench.yaml`
is a benchmark set up the same way. Its `testbed-*` scenarios also run on the twin.

## Routers

`lab up TOPOLOGY` builds a topology's routers, and the hosts linked to them, on the
machines their `ref` names. `lab check` tests them and `lab down` removes them.
The routers need FRR installed on those machines, and `frr_dir: /run/nasma-lab/frr`
in the settings, which also offers BGP faults.

Such nodes share switches with the testbed's other traffic, so mark every switch
of the topology `carries_other_traffic: true`. Setup refuses a topology with
routers otherwise. The gateway then refuses controller and fail-mode changes on
those switches, port changes that do not lead to a router, flows that could match
other traffic, and flow deletes without a cookie.

## Cleanup

NASMA undoes every change at the end of an episode, and compares a snapshot of
every node with the one taken at the start. An episode whose snapshots differ does
not count. Raw commands (`shell.*`) are not offered, because they cannot be undone.
If NASMA is killed mid-episode, the next run refuses to start until
`uv run nasma clean --backend netfaultbed` has put things back.

Setup also checks the running testbed against the topology: every switch connected
to ONOS, every bridge present, and every link between two switches one that ONOS
sees, with the same port numbers.

## AgenNet's context bus

The `agennet` integration connects NASMA to the Kafka bus of AgenNet, another agent
system, and works with any backend. Install it with `uv sync --extra agennet`, fill
in the `agennet:` section of `settings.local.yaml`, and turn it on in the
experiment:

```yaml
integrations:
  agennet: {settings: settings.local.yaml}
```

Each new alert on `anomaly_topic` becomes an alert for the organization it
concerns. Episode events go to `events_topic`, which must already exist.
Evaluator-only events stay off the bus, since anyone on it could read that ground
truth, unless `publish_evaluator_events: true`.
