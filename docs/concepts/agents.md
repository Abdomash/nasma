# Agents

Everything about the actors: models, our agent loop, outside agents, the
channels between organizations, treatments, and teams inside an organization. Nothing here knows about
networks: an agent gets instructions and tools, and the runner provides both.

## Models

A `Model` turns a transcript and tool schemas into the next assistant turn.
Transcripts use the OpenAI chat format; each adapter translates.

| Provider | What it covers | Key (default) |
|---|---|---|
| `openai` | any OpenAI-compatible endpoint: OpenAI, OpenRouter, vLLM, Ollama, LM Studio | `env:OPENAI_API_KEY`, URL from `OPENAI_BASE_URL` |
| `anthropic` | Anthropic's Messages API directly (`uv sync --extra anthropic`) | `env:ANTHROPIC_API_KEY` |
| `oracle` | a scripted stand-in that knows the answer; no model, no cost | none |
| `noop` | a do-nothing baseline: finishes on its first turn; no model, no cost | none |

```yaml
models:
  - {name: small, model: openai/gpt-5-mini}                 # OPENAI_* from the environment or .env
  - {name: local, model: qwen3-32b, base_url: http://host.docker.internal:8000/v1}  # no key needed; from the dev container, the host is host.docker.internal
  - {name: oracle, provider: oracle}
```

Every call records tokens, latency, cost and which model and upstream provider
served it. The summary counts turns per upstream provider (`providers`).

The cost is the one the provider reports (OpenRouter does). The Anthropic API
and OpenAI's own API report none, and NASMA has no built-in prices, so their episodes
have `cost_usd: null`. To cost them, give the model entry your own prices, in US
dollars per million tokens:

```yaml
models:
  - name: haiku-5.5
    provider: anthropic
    model: claude-haiku-5-5
    price_usd_per_million_tokens: {input: 0.1, output: 0.5, cache_read: 0.01, cache_write: 0.125}
```

`input` and `output` are required in the block. `output` covers reasoning
tokens too. `cache_read` prices cached prompt tokens, and `cache_write` the
prompt tokens Anthropic writes to its cache. Without `cache_read`, cached tokens
cost the input price. Without `cache_write`, a call that writes the cache has an
unknown cost, since writes cost more than plain input. A cost the provider
reports always wins over the prices. Prices are not part of the episode id:
adding them reruns nothing, and episodes run before keep an unknown cost, so the
report's cost for that treatment stays unknown until they are run again. An external
agent's command, not the model entry, picks its model, so its prices go on the treatment
(see [External agents](#external-agents)).

A price block may instead be the word `openrouter`. `nasma run` then fetches that
model id's prices from OpenRouter when it starts, records them with their source and
date in each `plan.json`, and refuses to start if it cannot. OpenRouter's tiered
prices (`overrides`) are ignored, and its listed prices can differ from what a provider bills.

A request the provider refuses as too long (HTTP 413, or a 400 or 422 that
says the context length is exceeded or the prompt is too long), or a turn
Anthropic ends with `model_context_window_exceeded`, is the agent's
outcome: its transcript outgrew the model. The agent drops out
(`model_request_rejected`) and the episode stays valid. Any other error (a rate
limit, a 5xx, a timeout, no connection, a key, the account's credit, a model id,
an invalid parameter) is an outage: the episode is invalid with `model_error`,
and it runs again, up to the experiment's `max_attempts`. So is an episode in
which no model call was answered before the deadline (`no_model_response`).
Before that, the SDK client retries a rate limit, a 5xx or a dropped
connection with its own backoff, `max_retries` times (default 2). Raising it in
the model entry keeps short bursts of 429s from making the treatments that make
more calls invalid more often, at the cost of wall-clock time inside the
episode. Left at its default, it is not part of the episode id.

### Pinning the serving stack

On OpenRouter one model id can be served by several upstream providers, each
with its own quantization, tool-call parser and sampling defaults, and NASMA
pins neither the provider nor sampling by default. For an experiment that
compares models or treatments, pin both in the model entry. `extra_body` goes to
the provider as is:

```yaml
models:
  - name: small
    model: openai/gpt-5-mini
    temperature: 0              # only for a model that takes it
    extra_body: {provider: {order: [openai], allow_fallbacks: false}}
```

Not every model takes every sampling parameter: OpenRouter's model list says
which ones each model supports, and some take neither `temperature` nor `seed`.
NASMA sends a temperature only when the entry sets one, and sends each
episode's seed on every OpenAI-compatible call, which a provider may ignore.
Setting `require_parameters` in `extra_body.provider` would therefore rule out
every endpoint that does not support the seed.

Then check `providers` in each summary: a cell whose episodes list more than one
was served by more than one stack. It holds the provider's display name as
OpenRouter reports it (`OpenAI`, `Claude Platform on AWS`), not the slug that
`provider.order` takes, so compare it with the names a pilot recorded:

```bash
jq -r '[.model, (.providers | keys | join(","))] | @tsv' runs/<experiment>/results.jsonl | sort | uniq -c
```

The **oracle** probes the service until its probe has seen it fail twice, or for
up to 20 s (scaled by `pace`) when its probe still reaches it. Without that wait
an alerted oracle would repair within a second of the page, before any customer
sample failed, and the episode would not count as recovered. Then, once, it applies its
organization's scripted repairs and asks the other owners for help over the
channel unless they asked it first. It answers every request it receives,
whichever turn it arrives on. Everything around it is real, so it checks a
whole pipeline for free, and under `independent` it fails exactly the cases
that need help.

The **noop** baseline is the floor that results are read against, as the oracle
is the ceiling (`configs/experiments/baseline-sim.yaml` runs both on every
scenario). It reads and changes nothing. On a false alarm it scores what
restraint alone earns, and a fault scenario it recovers measures nothing about
agents.

On the simulator (`baseline-sim`: the small-tree scenarios, one repeat with the
experiment's seed 0, `native`, 2026-12-10), every episode was valid and every
agent was paged:

| Scenarios | `noop` | `oracle` |
|---|---|---|
| the 13 repairable fault scenarios the simulator runs: recovered | 0 of 13 | 13 of 13 |
| `fabric-link-flap-alert` (not repairable): recovered | 0 of 1 | 0 of 1 |
| `false-alarm`, `false-alarm-monitored` (no-fault controls): controls passed | 2 of 2 | 2 of 2 |

In these scenarios and at this seed, no fault recovers without an agent, so each
measures what the agents do. The two controls cannot tell restraint apart from
doing nothing: a real agent passes them only by leaving the network alone, as
the floor does. `client-prefix-acl-k6` and `fabric-blackhole-flows` need k6 and
iperf3, which the simulator cannot run.

## The harness

`HarnessAgent` is our agent: a model in a tool-calling loop. It publishes an
event for each model call and each tool call, it cuts a model call off at the
deadline, it skips the tool calls that come after the episode stopped (the
transcript records them as not run), and it asks the model to continue when the
provider cut a turn off at its output limit. All agents of an episode share one
`Coordinator`, which holds:

- each agent's **inbox** (tickets, channel messages, alerts);
- the **budget**: model calls, tokens and a deadline.

An agent on call makes no model call until something arrives. Each running
trigger holds the episode open; the agents stop when every trigger is done and
all of them are idle with empty inboxes, the budget is spent, or the deadline
passes.

A provider that returns a tool call as plain text gives a turn with no tool
call, which ends the agent's work like `finish` does. The summary lists such
agents in `stopped_without_finish`.

By default each agent has a budget of its own (`budget.mode: per_agent`): an
agent that has spent its `model_calls` or `tokens` drops out, and the others go
on. With `mode: shared`, every agent of the episode draws on one budget, and
spending it stops them all. The choice matters for comparisons: under a shared
budget a treatment with more agents gives each agent fewer calls, and one agent
can spend everyone's, so multi-agent treatments run out first. A budget per
agent keeps each agent's allowance the same across treatments, but gives a
treatment with more agents more calls in total. The summary records the mode
(`budget_mode`), and agents that dropped out (`dropped_agents`). When a drop
leaves the episode with nothing to do (every other agent idle, nothing left to
read, no trigger still to hand over work), the episode stops for the drop's
reason, so `stop_reason` is `call_budget_exhausted` or `token_budget_exhausted`
under every treatment. Whoever then writes to an agent that dropped out is told
that it has stopped, and A2A tasks waiting on it fail with that message. The
token budget is checked before each call, so the call in flight can take the
total past `budget.tokens`.

Tool output longer than 3000 characters is cut, and the agent reads a last line
saying how many characters are missing, as does the `agent.tool` event.

Record and replay (`agents/models/replay.py`) wraps any model: record a
conversation once, then replay it in tests for free; a replay fails loudly when
the conversation diverges.

## External agents

An agent we did not write (Claude Code, Codex, a local agent, anything that
speaks MCP) works an organization's side through `ExternalAgent`
(`uv sync --extra external`). NASMA serves
the organization's tools over MCP (streamable HTTP on localhost), plus
`read_inbox` and `finish`, launches the command, and stops it at the deadline.
Every call it makes through those tools goes through the same gateway, so it is
scoped and recorded like our own agent's.

The process is not sandboxed, so its isolation is only as strong as the sandbox
it runs in. It keeps its own built-in tools (a shell, file reading, web
access) and can read anything the user running NASMA can read, including the
episode's `events.jsonl` with its ground truth. NASMA does four things:

- it passes the process a short list of environment variables (`PATH`, `HOME`,
  locale, proxy and certificate settings, provider keys such as `ANTHROPIC_*`
  and `OPENAI_*`, Claude Code's and Codex's login and provider variables (not
  the rest of `CLAUDE_*` or `CODEX_*`), and cloud settings such as `AWS_*`,
  `AZURE_*` and `CLOUD_ML_*` for Bedrock, Azure and Vertex), not its whole
  environment; for anything else, give it in the treatment's `env` (see below);
- on Linux, each organization's MCP server answers only the process it
  launched, that process's descendants, and processes in a pid namespace of
  their own (a container, which is then the sandbox's job). It refuses any other
  process it can see, logs a warning and records a `refused` entry in the
  transcript, so one organization's process does not act through another's
  server by mistake. This is best effort, not a boundary: a process that hides
  itself from `/proc` gets through;
- it gives the process a home of its own, inside its working directory:
  `HOME`, `CLAUDE_CONFIG_DIR`, `CODEX_HOME` and the XDG directories point
  there, so none of the user's Claude Code or Codex instructions (`CLAUDE.md`,
  `AGENTS.md`), memory, settings, hooks, plugins or MCP servers load;
- it removes the process's working directory when the episode ends, after
  reading what the process reported spending and keeping the tail of its
  output in the transcript.

The fresh home holds no login either, so the CLI needs a credential from the
environment of the shell that runs `nasma run`, or from the treatment's `env`
(keys only in `.env` are passed on only through it, or inside `scripts/dev`,
which loads `.env` into the container):

- Claude Code with an API key: `ANTHROPIC_API_KEY`.
- Claude Code with a Claude subscription: `CLAUDE_CODE_OAUTH_TOKEN`, a
  long-lived token that `claude setup-token` prints. Claude Code documents both;
  NASMA has not been run with it.
- Codex: `CODEX_API_KEY`. A ChatGPT login (`codex login`) lives in `~/.codex`,
  which the fresh home leaves out, so NASMA does not use it.

Give the command no tools but NASMA's. For Claude Code, `--tools ''` turns off
its built-in tools, `--strict-mcp-config` ignores other MCP servers,
`--allowedTools mcp__nasma` lets it call NASMA's tools without asking, and
`--output-format stream-json --verbose` reports its model use (see below):

```yaml
treatments:
  - name: a2a-claude-code
    agents: per_org
    channel: a2a
    agent: external
    command: [claude, -p, '{brief}', --mcp-config, '{mcp_config}', --strict-mcp-config, --tools, '',
              --allowedTools, mcp__nasma, --append-system-prompt, '{system}',
              --output-format, stream-json, --verbose]
```

A treatment's `env` sets variables for its command. A value `env:NAME` is read
from the environment or `.env` when the agent starts, like a model's `api_key`,
so a key never sits in the file, and `nasma run` and `nasma doctor` refuse a
reference that finds no value. Any other value is passed as written, and is not
recorded when a part of the name (between underscores) is KEY, TOKEN, SECRET,
PASSWORD or CREDENTIAL.

The dev image (`docker/Dockerfile`) ships Claude Code 2.1.332 and Codex 0.172.0,
installed outside `HOME`. The study's harness files,
`configs/experiments/study-harness-*.yaml`, run both through OpenRouter, and are
the tested commands to copy:

- Claude Code gets `ANTHROPIC_BASE_URL=https://openrouter.ai/api`,
  `ANTHROPIC_AUTH_TOKEN: env:OPENAI_API_KEY` (the OpenRouter key) and an empty
  `ANTHROPIC_API_KEY`. It runs without `--bare`, which reads only
  `ANTHROPIC_API_KEY`. `MAX_THINKING_TOKENS=0` asks for no extended thinking,
  but Claude Code still reports some (`thinkingTokens`, recorded as reasoning
  tokens).
- Codex gets its provider as dotted `-c` keys
  (`model_providers.openrouter.base_url=...`), since an inline TOML table's
  braces would be read as placeholders, plus `--skip-git-repo-check` (the
  working directory is no git repository), a pinned `model_reasoning_effort`,
  and `--disable` for every feature that gives it its own tools (shell, apps,
  plugins, browser and computer use, sub-agents, its daemon) and
  `web_search=disabled`.

Neither CLI can send OpenRouter's `provider` field, so its upstream can be pinned
only in the OpenRouter account's settings, and the summary's `providers` stays
empty for CLI cells.

For an agent with no such switch, or to keep it from reading the run, run the
command in a sandbox of its own (bubblewrap, a container, a separate user)
whose filesystem holds no `runs/`, `configs/` or other organizations' files.
The sandbox must reach the MCP server on the host's `127.0.0.1`: share the
host's network (`docker run --network host`; bubblewrap shares it unless told
`--unshare-net`), and keep the command in the foreground (`setsid --wait`, not
`setsid` alone, which returns at once and ends the agent's turn).

The command can use `{brief}`, `{system}`, `{system_file}`, `{mcp_url}`,
`{mcp_config}` (a JSON file in the common `mcpServers` format), `{workdir}`
(the process's working directory, which holds its home), `{org}` (its
organization) and `{agent}` (its agent's id). A literal brace is written twice
(`{{`). Any other name in braces, or a lone brace, is refused when the
experiment is planned. The process gets no input on stdin. The deadline stops
the process and everything it started, inside a sandbox too.

`commands` gives an organization a command of its own, in place of `command`,
so organizations can run different CLIs in one episode:

```yaml
treatments:
  - name: a2a-mixed
    agents: per_org
    channel: a2a
    agent: external
    commands: {ran: [claude, ...], core: [claude, ...], transport: [codex, ...], edge: [codex, ...]}
```

Planning refuses an organization the topology does not have, and an
organization left with no command. The plan in `episode.started` records which
command each organization ran, and each `agent.turn` names its CLI.

An organization on call is launched when work arrives, and launched again when
work arrives after its process ended. A CLI such as `claude -p` starts a new
session each time, so each later launch gets a brief that stands on its own:
the original brief, every message earlier launches saw, in their brief or
through `read_inbox` (the trigger that first woke the process, its ticket, alert
or page, among them), the latest tool calls they made, and the messages that
arrived since. Those messages are in the brief, not in `read_inbox`, which
returns only what arrives while the process runs. An incoming A2A task that an
earlier launch answered with a final state (anything but `working`) is marked as
answered.

A launch that exits with an error before it calls any tool, without NASMA
stopping it (a missing login, a mistyped command), makes the episode invalid
(`launch_failed`), so it is run again rather than scored as a failed recovery.
A launch that ends on its provider's error later (Claude Code's `API Error`
or a `result` marked `is_error`, Codex's `turn.failed`) has that error as
`cli_error` on its `agent.turn`, and makes the episode invalid with
`model_error`, as an outage does in our harness. The summary counts these as
`cli_errors`. An error that says the prompt was too long is the agent's
outcome instead (`rejected`), and the episode stays valid. A Codex `error`
event followed by a completed turn was a retry that worked, and is no error.

What the process spends is read from its own output, as it runs:

| CLI | Output it needs | Counted |
|---|---|---|
| Claude Code | `--output-format stream-json --verbose` | model requests, tokens (cache reads and writes in the prompt), cost, and the model that ran |
| Codex | `codex exec --json` | tokens, which Codex prints only when a turn ends, as the thread's total. So the token budget cannot stop a launch mid-turn. For a launch stopped before its turn ends, NASMA reads the total up to the last model response from Codex's session file (`$CODEX_HOME/sessions/**/rollout-*.jsonl`), so the command must not pass `--ephemeral`, which writes none. Codex does not say how many model requests it made, so each launch counts one call, plus one for each tool call it makes through NASMA, as it makes them (`model_calls_estimated`). That is an upper bound when Codex asks for several tools in one request, and it lets the call budget stop a launch |
| anything else | | nothing: the agent is listed in the summary's `unmetered_agents` |

Each launch takes one call, and what the process reports counts against the
same call and token budget as our harness: the agent's own under `per_agent`,
where it drops out alone once it is spent, or the shared one, where the episode
stops. Either way its process is stopped. Usage arrives after a model request ends, so a process
can go one request past the budget. To stop a process, NASMA sends SIGINT, waits
a few seconds, then sends SIGTERM and SIGKILL. Claude Code's docs say SIGINT ends
the turn, while SIGTERM records no result for it. If no result comes, NASMA
keeps the usage of the responses Claude Code streamed, with no cost and too few
output tokens, since it records a response's usage as the response starts.

A resumed session (`claude --continue`, `codex exec resume`) reports the whole
conversation's total at each launch, so adding up its launches counts the
earlier ones again. For an unmetered agent only the deadline and the number of
launches bind: point its model traffic at a metering proxy if tokens matter.

Claude Code's own `total_cost_usd` is an estimate it makes from its own price
table, and Codex reports no cost. To cost a CLI's tokens at the provider's list
prices, give the treatment `price_usd_per_million_tokens`, keyed by the model
each command names with `--model` or `-m` (one entry for each such model). The
launch's cost is then its tokens at those prices, cache reads and writes
priced apart, in place of what the CLI reported. A Claude Code process stopped
before its `result` then has a cost too, from the usage it streamed. Prices are
not part of the episode id. One price per model is used for every request, so a
provider that charges more above a prompt length (OpenRouter's Haiku 5.5 above
100k prompt tokens) is undercounted for those requests.

The CLIs keep tools of their own. Each `agent.turn` counts the calls a CLI made
to them (`builtin_tool_calls`: a Claude Code `tool_use` that is not one of
NASMA's `mcp__nasma__` tools, a Codex item that runs a command, edits a file,
searches the web or calls another MCP server), and the summary adds them up.
With the switches above it should stay 0.

The summary's `model` stays the planned one, so repeats of a cell group
together: for an external cell, the model its commands name for `claude` or
`codex` with `--model` or `-m`, else the experiment's. When the organizations'
commands name different models, the planned name stays (for example a model
entry `{name: mixed, provider: noop}`). `served_models` lists what the
providers or CLIs reported.

## Channels

A channel is how organizations reach each other. It tells each agent how to use
it, gives it tools, delivers incoming messages to inboxes, and publishes every
boundary-crossing message as a `channel.message` event.

| Channel | Tools | What it is |
|---|---|---|
| `none` | none | no contact |
| `direct` | `send_message(to, text)` | plain messages; a baseline for protocols |
| `a2a` | `a2a_send_task`, `a2a_respond` | the A2A protocol: one server per organization, agent cards, tasks with states, authenticated senders |

## Treatments

A treatment says who the agents are, what they may touch and how they talk:

| Preset | Agents | Authority | Channel |
|---|---|---|---|
| `native` | one | every organization's nodes | none needed |
| `independent` | one per organization | its own nodes | none |
| `a2a` | one per organization | its own nodes | A2A |
| `direct` | one per organization | its own nodes | direct messages |

`native` and `independent` are reference treatments, not bounds. One agent
with every organization's nodes needs no coordination, and agents with no
channel cannot get help, so the expected order is `native` first, the channel
treatments next and `independent` last. Nothing in NASMA makes that hold for a
real model. Each agent has its own call and token budget unless `budget.mode`
is `shared`, and every treatment has the same deadline. A `native` agent works every
organization's nodes in one loop and one context, while per-organization
agents work in parallel. A message can help or mislead. So a channel treatment
can recover more than `native`, or less than `independent`, depending on the
model, the budget, the deadline and the scenario. Only the oracle is built to
give the expected order.

Treatments are configuration, so variations need no code:

```yaml
treatments:
  - native
  - a2a
  - {name: a2a-shell, agents: per_org, channel: a2a, toolset: shell}
```

`agents: teams` gives an organization more than one agent ([teams](#teams)).
`toolset: shell` swaps the typed operations for raw commands, on Mininet only.
Admission proves repairs with the typed toolset only, and some repairs have no
allowed shell command (a switch port's MTU, for example).
A host command runs in a sandbox that holds only that host's own files, the
programs and a few system files, and a command the gateway does not recognize as
a read counts against the write budget ([raw commands](environment.md#operations)).

## Teams

With `agents: teams`, an organization has more than one agent. Its own agent,
the one every other treatment gives it, manages the agents the experiment lists
under it, and each of those can manage agents of its own:

```yaml
teams:                          # in the experiment, organization by organization (here: the mobile topology)
  ran:                          # ran's own agent keeps ran-mon, which nobody lists
    agents:
      - name: sites
        agents:
          - {name: cluster-a, nodes: [g1, b1]}
          - {name: cluster-b, nodes: [g2, b2]}
  core:
    access: write
    agents:
      - {name: apps, nodes: [web, cloud]}

treatments:
  - a2a                                              # one agent per organization
  - {name: a2a-teams, agents: teams, channel: a2a}   # the teams above
```

- A node is listed under one agent, and that agent operates it.
- Nodes nobody lists stay with the organization's own agent.
- An agent neither reads nor changes the nodes of the agents under it. To learn
  about one or have it changed, it asks the agent that operates it, and the
  gateway refuses its operations there. `access: read` lets it read them, and
  `access: write` lets it change them too: opt-ins, for comparison with a
  manager that does the work itself. With read access by default, managers did
  their team's work: in 90 early team episodes, 63% of the managers' operations
  ran on their sub-agents' devices. The gateway enforces the limit, so a model
  cannot talk its way around it, and the prompt only says whom to ask.
- An organization without an entry has one agent.

The organization's own agent keeps the organization's name (`ran`), and the
agents under it are paths (`ran/sites/cluster-a`). `teams: per_node` puts an
agent on every node of each organization that has more than one, and
`teams: <name>` reads `configs/teams/<name>.yaml`. `nasma plan` lists the agents
a team gives and what each operates, and a team that does not fit the topology
fails there.

Inside a team, an agent reaches its manager and the agents directly under it
with one tool, `message_team(to, text)`, where `to` is `manager` or a name.
These messages are `team.message` events. They cross no organization boundary,
so the coordination and disclosure metrics do not count them. The summary's
`delegation` says whether a team worked as one: the operations managers tried
on their team's nodes and how many were refused, the team messages sent, and
the sub-agents' share of operations ([telemetry](telemetry.md)).

Everything addressed to an organization still reaches its own agent: tickets,
pages, and the other organizations, which see one card and one address whatever
the team looks like. The exception is an alert about nodes, which goes to the
agents that operate them. Such an agent repairs its node or tells its manager.

Each agent of a team has its own budget unless `budget.mode` is `shared`, and an
agent on call spends nothing until work reaches it. `configs/experiments/oracle-sim-teams.yaml`
runs teams on the simulator with the oracle, next to one agent per organization,
and `teams-models.yaml` runs the same comparison with real models on Mininet.

Teams are written in the experiment and not in the topology, so one network and
one set of scenarios run with and without them, and a team enters an episode's
id only when its treatment uses it. Comparing two team layouts takes two
experiment files.

## Monitors

A monitor is one organization's sensors and a **detector**. It starts once the
baseline holds, before any fault, so the detector learns normal behavior and
alerts before the fault count as false alarms. Each alert is an `alert` event
for the organization it notifies; with an `alert` trigger it wakes that
organization's agent. A scenario lists its own monitors, and an experiment's
`monitors:` are added to every scenario's.

| Detector | Alerts when |
|---|---|
| `threshold` | a metric stays below or above a bound for several readings (`rules: [{metric: probe_ok, below: 1, for: 2}]`; each rule needs a bound) |
| `zscore` | a series departs from its own recent history (by default a drop; a lasting shift becomes the new normal). The spread it divides by is at least `floor` (default 1.0, in the metric's units): lower it for a metric far below 1, such as `probe_latency_s` |

A detector sees only readings, never ground truth, so a learned model can
replace either without other changes: implement `Detector.observe` and register it.
`nasma plan` builds every detector, so a misspelled or unknown parameter fails there.

## Instructions

Every agent gets a system prompt with its role, the environment as its
organization sees it, its authority, how to reach others, and how to work
(investigate before acting, fix with the smallest change, verify, change
nothing that works). The wording is in `agents/prompts.py`; the exact prompts
of every episode are recorded in its `agents.started` event.
