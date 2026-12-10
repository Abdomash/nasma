# NASMA

NASMA (Network Assurance Sandbox for Multi-Agents) is a testbed for researchers
who want to know whether AI operations agents can repair a network that several
organizations run together. It breaks the network, hands the problem to the
agents, keeps customer traffic running, and measures whether service comes back,
how fast, at what cost, and what else the agents touched.

![Three organizations share the path from the customer to the service. Each agent changes only its own equipment, through the gateway, and the agents talk over A2A.](figures/overview-network-ink.svg#gh-light-mode-only)
![Three organizations share the path from the customer to the service. Each agent changes only its own equipment, through the gateway, and the agents talk over A2A.](figures/overview-network-mist.svg#gh-dark-mode-only)

Each **organization** runs part of the network and has its own agent, or a team
of them. An agent can change only its own organization's equipment, and every
read and change passes the **gateway**, which checks and records it. Here the
customer's ticket reaches the radio access network (RAN), but the fault is on
the transport organization's switch `t2`, so the agents have to talk.

## Why

No one runs the whole Internet. A customer's traffic crosses several operators,
and when something breaks between them, the customer often can't tell whose
network failed or how to reach the people who run it.

Operators sort these failures out by hand: tickets and emails that engineers
review before changing anything, or workarounds that leave the cause in place.
In 2019 a route leak spread through Verizon and disrupted Cloudflare and others
for about two hours, while Cloudflare's engineers tried to reach Verizon.

NASMA tests whether AI agents can do this work instead. Each organization's
agent sees and changes only its own network. It has to notice that something is
wrong, work out whose fault it is, and get the right operator to fix it. NASMA
measures whether the agents manage it, how fast, and at what cost.

## Watch an episode

The viewer replays an episode on its network: the fault landing, the alert or
ticket that wakes each agent, every read and change the agents make, their
messages to each other, and the customer traffic coming back.
[Watch the demo](https://nasma.abdomash.com/#/demo): four organizations' agents repair a blackhole on the
transport ring of a mobile network, woken by their monitors. A second demo
episode starts from a customer's ticket instead.

The viewer is also where you read these docs, and it opens your own runs:
[your first experiment](guides/first-experiment.md#2-look-at-an-episode) shows how.

## Features

### A network with borders

- **[Organizations that own their equipment](concepts/environment.md#the-gateway)**<br>
  Every switch, router and server belongs to one organization. An agent reads and
  changes only its own, and a gateway checks and records every call.
- **[Real faults and real customers](concepts/environment.md#faults)**<br>
  14 fault kinds, from ACLs and blackholes to BGP hijacks, controller loss and
  gray failures like delay and loss. Customer traffic (a web shop, a social app,
  k6 load, iperf flows) runs the whole time and decides whether service is back.
- **[Networks of many shapes](concepts/environment.md#topologies)**<br>
  A mobile network, an Internet exchange over BGP, a transit mesh, chains of up
  to 12 organizations and a 20-building campus, each a YAML file.
- **[One scenario, three backends](#where-it-runs)**<br>
  An in-memory simulator, Mininet with or without the ONOS controller, and a
  physical SDN testbed. A scenario runs unchanged on each one that has what it
  needs.

### Agents, however you build them

- **[Any model](concepts/agents.md#models)**<br>
  Any OpenAI-compatible endpoint (OpenAI, OpenRouter, vLLM, Ollama), Anthropic's
  API, a scripted oracle that knows the answer, and a do-nothing baseline.
- **[Your own agent harness](concepts/agents.md#external-agents)**<br>
  Run Claude Code, Codex or anything that speaks MCP in place of NASMA's loop.
  Its calls pass the same gateway.
- **[Ways to cooperate](concepts/agents.md#treatments)**<br>
  One agent with every organization's authority, one agent per organization
  with no contact, plain messages, or the A2A protocol.
- **[Teams inside an organization](concepts/agents.md#teams)**<br>
  Give an organization a manager and agents under it, each operating its own
  devices.
- **[Woken like an on-call engineer](guides/writing-scenarios.md#triggers)**<br>
  A customer's ticket, or an alert from the organization's own monitors.
  Scenarios can also send false alarms and misleading tickets.

### Results you can trust

- **[Recovery from the customer's side](concepts/telemetry.md#the-summary)**<br>
  An episode recovers when the customer traffic stays healthy for a sustained
  window, not when an agent says it is done.
- **[More than pass or fail](concepts/telemetry.md#the-summary)**<br>
  Time to restore, model calls, tokens and dollars, devices changed outside the
  fault, who made the fix, and what leaked across organization borders.
- **[Checked before any model runs](guides/writing-scenarios.md#check-it)**<br>
  `nasma admit` proves each scenario breaks service and that its owner can
  repair it with the agents' own tools.
- **[Reproducible](concepts/telemetry.md#reproducing-and-comparing-results)**<br>
  Every episode writes a full event log. Runs resume, ids come from the
  configuration, and scores are recomputed from the events.

## Get started

NASMA runs on Linux and macOS, and on Windows in WSL2. You need Python 3.12+
and uv. The viewer also needs Node.js 22.18+ or 24.11+ and pnpm 10.
[Local setup](guides/local-setup.md) has the details.

**1. Install and run your first experiment.** This one uses the simulator and the
scripted oracle, so it needs no root and no API key.

```sh
uv sync --all-extras
uv run nasma run oracle-sim
uv run nasma report runs/oracle-sim
```

**2. Watch it.** The viewer opens with `runs/` loaded. Pick `oracle-sim`, then
an episode.

```sh
cd viewer && pnpm install && pnpm dev     # http://localhost:5173
```

**3. Run a real model.** Put an OpenRouter key in `.env`, then run one scenario
under one treatment.

```sh
echo 'OPENAI_API_KEY=sk-or-...'                     >> .env
echo 'OPENAI_BASE_URL=https://openrouter.ai/api/v1' >> .env
uv run nasma run smoke-model-sim -s client-prefix-acl -t a2a
```

**4. Run on an emulated network.** Mininet runs in a privileged dev container,
so you need Docker.

```sh
scripts/dev python -m nasma run oracle-mininet
```

[Your first experiment](guides/first-experiment.md) walks through the same steps
and what to look at in each.

## Make it your own

An experiment is a few lines of YAML. Copy a file from `configs/experiments/`
and change what you need. This one runs 2 scenarios × 2 treatments × 1 model =
4 episodes:

```yaml
topology: small-tree                          # configs/topologies/
scenarios: [client-prefix-acl, false-alarm]   # configs/scenarios/
treatments: [native, a2a]                     # who acts, and how they talk
models: [{name: haiku, model: anthropic/claude-haiku-5.5}]
backend: {kind: sim}                          # or mininet, or a testbed
budget: {model_calls: 30, deadline_s: 600}
```

`nasma plan <file>` lists the episodes and what this machine can't run. Then
`nasma run <file>` writes them to `runs/<experiment>/`.

| To | Change | Read |
|---|---|---|
| use another model or provider | `models:` | [models](concepts/agents.md#models) |
| run Claude Code, Codex or an MCP agent | a treatment with `agent: external` | [external agents](concepts/agents.md#external-agents) |
| compare ways of cooperating | `treatments:` | [treatments](concepts/agents.md#treatments) |
| give an organization a team | `teams:` and `agents: teams` | [teams](concepts/agents.md#teams) |
| wake agents with alerts, not tickets | `monitors:` and `triggers:` | [monitors](concepts/agents.md#monitors) |
| break the network a new way | a file in `configs/scenarios/` | [writing scenarios](guides/writing-scenarios.md) |
| build a new network | a file in `configs/topologies/` | [topologies](concepts/environment.md#topologies) |
| add a fault kind, backend or plugin | Python | [extending NASMA](guides/extending.md) |

## One episode

An **experiment** runs many **episodes**. Each episode:

1. builds a network from a **topology** on a **backend**: the simulator, Mininet, or a physical testbed;
2. starts customer traffic (**workloads**) and checks that it works;
3. puts the agents on call under a **treatment**, which says who the agents are
   and how they talk (over a **channel** such as A2A), then injects a scenario's
   **faults**;
4. hands the agents work as it happens: a ticket once customers notice, or an
   alert from a monitor;
5. keeps measuring the traffic while they work, then checks what they changed;
6. tears everything down and writes the episode's **events**.

![An episode: deploy, baseline, inject the fault and let the agents act, measure, teardown. The customer traffic drops at the fault and comes back when the agents repair it.](figures/overview-episode-ink.svg#gh-light-mode-only)
![An episode: deploy, baseline, inject the fault and let the agents act, measure, teardown. The customer traffic drops at the fault and comes back when the agents repair it.](figures/overview-episode-mist.svg#gh-dark-mode-only)

The network counts as fixed when the customer traffic succeeds again for a
sustained window. Every score is computed from the events, so a changed metric
applies to past episodes without running them again.

## Where it runs

Agents, scripted repairs and the evaluator all act through one vocabulary of
typed operations (`port.set`, `flow.add`, `firewall.add`, ...), and each backend
implements it. So a scenario runs unchanged on every backend that has what it
needs:

| Backend | What it is | Needs |
|---|---|---|
| `sim` | an in-memory model of the network | nothing |
| `mininet` | an emulated network on one machine, with or without the ONOS controller | root (the dev container) |
| `netfaultbed` | a physical SDN testbed: OpenFlow switches under ONOS, and Linux machines over SSH | testbed access |

A scenario that needs a controller (`control: onos`), or real traffic tools
(`k6`, `flows`), does not run on the simulator. `nasma plan` lists what an
experiment skips here, and why.

On the shared testbed, NASMA writes down every change before making it and
undoes it afterwards. An episode whose snapshots before and after differ does
not count.

![Each episode on the testbed: hold, check, snapshot, episode, undo, compare, release. The snapshots before and after must match.](figures/overview-cleanup-ink.svg#gh-light-mode-only)
![Each episode on the testbed: hold, check, snapshot, episode, undo, compare, release. The snapshots before and after must match.](figures/overview-cleanup-mist.svg#gh-dark-mode-only)

## What a result looks like

`nasma report` tabulates every experiment. These rows come from
`configs/experiments/check-vantage-tree-ticket.yaml`: the
`client-prefix-acl` scenario on the `small-tree` network in Mininet, with Claude
Haiku 5.5 and five episodes per treatment.

| Treatment | Who acts | Recovered | Median time to verified recovery | Cost per episode |
|---|---|---|---|---|
| `native` | one agent with every organization's authority | 5 of 5 | 33 s | $0.006 |
| `direct` | one agent per organization, with plain messages | 5 of 5 | 45 s | $0.020 |
| `a2a` | one agent per organization, over the A2A protocol | 5 of 5 | 47 s | $0.018 |

All three treatments repaired the fault. Splitting the authority across
organizations cost 12 to 14 seconds and about three times the spend. Five episodes a
row show the shape of a result, not a finding.

## Where to go

- Run it: [local setup](guides/local-setup.md), then [your first experiment](guides/first-experiment.md).
- How it works: the [environment](concepts/environment.md), the [agents](concepts/agents.md),
  [reading results](concepts/telemetry.md) and the [architecture](concepts/architecture.md).
- Doing something specific: [writing scenarios](guides/writing-scenarios.md),
  [extending NASMA](guides/extending.md), [running on a real testbed](guides/netfaultbed.md).
- Looking something up: [configuration](reference/configuration.md),
  [operations and faults](reference/operations-and-faults.md), [events](reference/events.md),
  [command line](reference/cli.md).
