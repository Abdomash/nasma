<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/nasma-logo-mist.svg">
    <img src="docs/brand/nasma-logo-ink.svg" alt="nasma" height="56">
  </picture>
</h1>

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25072982.svg)](https://doi.org/10.5281/zenodo.25072982)

**Network Assurance Sandbox for Multi-Agents.** Break a network that several
organizations run together, hand the problem to their AI agents, and measure
whether service comes back, how fast, at what cost, and what else the agents
touched.

![The viewer replaying an episode on a mobile network at four times speed. A flow rule on the transport organization's switches cuts customer traffic. Monitors wake the agents, they message each other over A2A, the transport agent deletes the rule, and the traffic comes back.](viewer/docs/screenshots/demo-replay.gif)

<sub>A replay in the NASMA viewer, at four times speed. A fault on the transport
network breaks the customers' traffic, and four organizations' agents find it
and repair it together. This episode ships with the viewer as its demo.</sub>

## Why

No one runs the whole Internet. When a failure spans several operators, the
customer often can't tell whose network broke, and the operators sort it out by
hand, over tickets and emails. NASMA tests whether AI agents can do this work
instead. Each organization's agent sees and changes only its own network, so
when the ticket reaches one organization and the fault sits in another, the
agents have to find each other and cooperate.

## Features

### A network with borders

- **Organizations that own their equipment**<br>
  Every switch, router and server belongs to one organization. An agent reads and
  changes only its own, and a gateway checks and records every call.
- **Real faults and real customers**<br>
  14 fault kinds, from ACLs and blackholes to BGP hijacks, controller loss and
  gray failures like delay and loss. Customer traffic (a web shop, a social app,
  k6 load, iperf flows) runs the whole time and decides whether service is back.
- **Networks of many shapes**<br>
  A mobile network, an Internet exchange over BGP, a transit mesh, chains of up
  to 12 organizations and a 20-building campus, each a YAML file.
- **One scenario, three backends**<br>
  An in-memory simulator, Mininet with or without the ONOS controller, and a
  physical SDN testbed. A scenario runs unchanged on each one that has what it
  needs.

### Agents, however you build them

- **Any model**<br>
  Any OpenAI-compatible endpoint (OpenAI, OpenRouter, vLLM, Ollama), Anthropic's
  API, a scripted oracle that knows the answer, and a do-nothing baseline.
- **Your own agent harness**<br>
  Run Claude Code, Codex or anything that speaks MCP in place of NASMA's loop.
  Its calls pass the same gateway.
- **Ways to cooperate**<br>
  One agent with every organization's authority, one agent per organization
  with no contact, plain messages, or the A2A protocol.
- **Teams inside an organization**<br>
  Give an organization a manager and agents under it, each operating its own
  devices.
- **Woken like an on-call engineer**<br>
  A customer's ticket, or an alert from the organization's own monitors.
  Scenarios can also send false alarms and misleading tickets.

### Results you can trust

- **Recovery from the customer's side**<br>
  An episode recovers when the customer traffic stays healthy for a sustained
  window, not when an agent says it is done.
- **More than pass or fail**<br>
  Time to restore, model calls, tokens and dollars, devices changed outside the
  fault, who made the fix, and what leaked across organization borders.
- **Checked before any model runs**<br>
  `nasma admit` proves each scenario breaks service and that its owner can
  repair it with the agents' own tools.
- **Reproducible**<br>
  Every episode writes a full event log. Runs resume, ids come from the
  configuration, and scores are recomputed from the events.

### A viewer to watch and compare

- **Replay an episode on its network**<br>
  The fault landing, the alert or ticket that wakes each agent, every read and
  change, the messages between agents, and the traffic coming back.
- **Compare an experiment at a glance**<br>
  Recovery, time and cost for every treatment and model, with one mark per
  episode under each scenario.

![The viewer's experiment page: one row per treatment and model, with recovery, median time, cost and one mark per episode under each scenario.](viewer/docs/screenshots/runs.png)

## How it works

![Three organizations share the path from the customer to the service. Each agent changes only its own equipment, through the gateway, and the agents talk over A2A.](docs/figures/overview-network-ink.svg#gh-light-mode-only)
![Three organizations share the path from the customer to the service. Each agent changes only its own equipment, through the gateway, and the agents talk over A2A.](docs/figures/overview-network-mist.svg#gh-dark-mode-only)

An **experiment** is a YAML file that names a topology, scenarios, treatments
and models. NASMA runs every combination as an **episode**:

1. build the network on a backend and start the customer traffic;
2. put the agents on call and inject the scenario's faults;
3. wake the agents with a ticket or an alert, and let them work;
4. keep measuring the traffic, then check what the agents changed;
5. tear everything down and score the episode from its events.

## Get started

NASMA runs on Linux and macOS, and on Windows in WSL2. You need Python 3.12+
and [uv](https://docs.astral.sh/uv/). The viewer also needs Node.js 22.18+ or
24.11+ and pnpm 10.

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

## Make it your own

Copy a file from `configs/experiments/` and change what you need. This one runs
2 scenarios × 2 treatments × 1 model = 4 episodes:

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
| use another model or provider | `models:` | [models](docs/concepts/agents.md#models) |
| run Claude Code, Codex or an MCP agent | a treatment with `agent: external` | [external agents](docs/concepts/agents.md#external-agents) |
| compare ways of cooperating | `treatments:` | [treatments](docs/concepts/agents.md#treatments) |
| give an organization a team | `teams:` and `agents: teams` | [teams](docs/concepts/agents.md#teams) |
| wake agents with alerts, not tickets | `monitors:` and `triggers:` | [monitors](docs/concepts/agents.md#monitors) |
| break the network a new way | a file in `configs/scenarios/` | [writing scenarios](docs/guides/writing-scenarios.md) |
| build a new network | a file in `configs/topologies/` | [topologies](docs/concepts/environment.md#topologies) |
| add a fault kind, backend or plugin | Python | [extending NASMA](docs/guides/extending.md) |

## A result

From `nasma report` on
[`check-vantage-tree-ticket`](configs/experiments/check-vantage-tree-ticket.yaml):
the `client-prefix-acl` scenario on the `small-tree` network in Mininet, with
Claude Haiku 5.5 and five episodes per treatment.

| Treatment | Who acts | Recovered | Median time to verified recovery | Cost per episode |
|---|---|---|---|---|
| `native` | one agent with every organization's authority | 5 of 5 | 33 s | $0.006 |
| `direct` | one agent per organization, with plain messages | 5 of 5 | 45 s | $0.020 |
| `a2a` | one agent per organization, over the A2A protocol | 5 of 5 | 47 s | $0.018 |

All three repaired the fault. Splitting the authority across organizations cost
12 to 14 seconds and about three times the spend.

## Commands

| Command | Does |
|---|---|
| `plan` | list an experiment's episodes and what the backend can't run here |
| `admit` | check each scenario breaks service and its owners can repair it |
| `run` / `report` | run (resumable) and tabulate recovery, timing and cost |
| `doctor` / `clean` | check readiness / remove a killed run's leftovers |
| `list <what>` | `operations`, `faults`, `workloads` or `backends` |

## Learn more

- [The docs](docs/index.md): what an episode does, where it runs, and where to go next.
  The viewer serves them too.
- [Local setup](docs/guides/local-setup.md): Mininet, ONOS, model keys and parallel workers.
- [Your first experiment](docs/guides/first-experiment.md), then
  [reading results](docs/concepts/telemetry.md).
- [Contributing](CONTRIBUTING.md): checks, generated files and how to send a change.

## Citation

If you use NASMA, please cite it.

```bibtex
@software{alshahrani2026nasma,
  title   = {{NASMA}: Network Assurance Sandbox for Multi-Agents},
  author  = {Alshahrani, Abdulrahman and Lau, Chun Pong and Shihada, Basem},
  year    = {2026},
  version = {0.1.0},
  url     = {https://github.com/Abdomash/nasma}
}
```

## License

NASMA is released under the [MIT License](LICENSE).
