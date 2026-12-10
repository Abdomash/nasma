# Your first experiment

## 1. Check the pipeline on the simulator

```sh
uv run nasma run configs/experiments/oracle-sim.yaml
```

This runs every `small-tree` scenario the simulator supports under four
[treatments](../concepts/agents.md#treatments) (`native`, `independent`, `a2a`,
`direct`) with the **oracle**, a scripted agent that knows the answer, on the
in-memory simulator. It costs nothing and takes about six minutes. It first
prints a `skip` line for each other scenario. Most episodes end within a few
seconds; the four `fabric-link-flap-alert` episodes take a minute each, because
a flapping link cannot be repaired by configuration, so the oracle keeps being
paged until the 60 s deadline or its call budget. The table at the end should
show the expected pattern:
`independent` fails every scenario whose cause lies outside the ticket's
organization, `fabric-link-flap-alert` recovers under no treatment (it measures
detection), and everything else recovers.

Results are in `runs/oracle-sim/`. Each episode has `events.jsonl` (everything
that happened) and `summary.json` (computed from it). Run the same command
again and every finished episode is skipped.

## 2. Look at an episode

```sh
uv run nasma report runs/oracle-sim            # the table
uv run python scripts/analyze.py runs/oracle-sim  # intervals and paired tests
jq -c 'select(.type=="nasma.operation") | .data | [.actor.org, .operation, .ok]' \
  runs/oracle-sim/uplink-and-acl--a2a--*/events.jsonl
```

To watch an episode instead, replay it in the viewer. It needs Node.js 22.18+ or
24.11+ and pnpm 10 ([setup](local-setup.md)), and runs on your machine:

```sh
cd viewer && pnpm install && pnpm dev   # http://localhost:5173
```

It opens with `runs/` already loaded. Pick `oracle-sim` on the Runs page, open a
scenario's row, and click an episode to replay it. To see a replay before you
have runs of your own, [watch the demo](https://nasma.abdomash.com/#/demo), which the viewer ships with. To look at runs kept
elsewhere, use the folder button at the foot of the sidebar: it takes a folder of
experiments, one experiment, or one episode folder. Nothing is uploaded.

## 3. Admit the scenarios on Mininet

Admission checks, without any model, that each scenario breaks the service and
that the owners' scripted repairs, applied with the agents' own tools, restore it:

```sh
scripts/dev python -m nasma admit configs/experiments/oracle-mininet.yaml --repeats 1
```

## 4. Run a real model

`smoke-model-sim.yaml` runs two scenarios under two treatments with a real
model on the simulator, so it needs only a key, no Docker. It names its model
by its OpenRouter id (`anthropic/claude-haiku-5.5`), so put an OpenRouter key
in `.env` as `OPENAI_API_KEY` and set
`OPENAI_BASE_URL=https://openrouter.ai/api/v1`. For OpenAI itself, change the
model to an OpenAI id such as `gpt-5-mini`. For Anthropic's API, write
`{name: haiku-5.5, provider: anthropic, model: claude-haiku-5-5}` and set
`ANTHROPIC_API_KEY`. Then pick one scenario and one treatment first:

```sh
uv run nasma run smoke-model-sim -s client-prefix-acl -t a2a
```

`smoke-model.yaml` is the same experiment on Mininet, in the dev container:

```sh
scripts/dev python -m nasma run smoke-model -s client-prefix-acl -t a2a
```

Both cap the budget low. Check `cost_usd` in the summary before running more.

## 5. Write your own experiment

Copy an experiment file and change what you need: the topology, the scenarios,
the treatments, the models, the repeats, the budget. The
[configuration reference](../reference/configuration.md) lists every field.
`nasma plan <experiment>` (a name in `configs/experiments/`, or a path) shows the episodes it expands into, and which ones the
backend cannot run on this machine.

To give an organization more than one agent, add `teams:` and a treatment with
`agents: teams` ([teams](../concepts/agents.md#teams)); `oracle-sim-teams.yaml`
is a small example.
