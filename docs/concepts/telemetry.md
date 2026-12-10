# Reading results

Everything that happens in an episode is an event, and every metric is computed
from the events afterwards. So two people computing a metric from the same log
agree, and a changed metric applies to past episodes without running them again.

## Events

Events are CloudEvents 1.0 with three extensions:

- `episode`: the episode id;
- `t`: seconds since the episode started, on a monotonic clock (use this, not
  `time`, for analysis: clocks of different machines drift);
- `visibility`: `evaluator`, `all`, or `org:<name>`. Ground truth (fault
  labels, workload samples, snapshots) is `evaluator` only. An agent in a
  [team](agents.md#teams) writes its events under its own id
  (`ran/sites/cluster-a`) with its organization's visibility (`org:ran`).

They travel on an in-process bus to sinks: always a JSONL file, and whatever
else integrations add (Kafka for [AgenNet](../guides/netfaultbed.md#agennets-context-bus)).
A broker would add a service and new failure modes to every run, and an episode
runs on one machine. Subscribers such as the alert trigger read the same bus. The
[reference](../reference/events.md) lists every event kind.

## What an episode leaves

```
runs/<experiment>/
  experiment.json            the experiment as last configured, commit, every episode of its full plan
                             (`planned`), and each `nasma run` that wrote to it (`invocations`)
  results.jsonl              one summary per attempt at an episode, in the order they finished
  <episode id>/
    plan.json                exactly what ran
    events.jsonl             everything that happened
    summary.json             computed from events.jsonl
    events.attempt-<n>.jsonl an earlier attempt, when the episode ran again (and summary.attempt-<n>.json)
  admission/                 event logs of `nasma admit`
```

`experiment.json` holds the resolved experiment, `planned` (every episode id of
its whole plan, whatever `-s` and `-t` a run was given), and `invocations`: one
entry per `nasma run`, with when it started (`at`), its `scenarios` and
`treatments` filters (null for all), its `worker` and its `commit`. Its
`episodes` are the ones the last run selected.

An invalid episode runs again on the next `nasma run`, up to the experiment's
`max_attempts` (default 3); after that it is left invalid and skipped, and
raising `max_attempts` or deleting the episode's folder retries it. Each
attempt keeps its events, and the summary's `attempt` says which one it is.
A worker stops after `max_consecutive_invalid` episodes in a row (default 5)
end invalid with `setup`, `runner_error`, `model_error` or `no_model_response`,
since a dead controller, an empty key or a provider outage would fail every
episode alike and spend all their attempts. It exits with an error, and other
workers take its episodes. Fix the cause and run again: the episodes resume.
Workers launched together spend one attempt per episode: a worker skips an
episode another one attempted since it started. A run that finds episodes
outside the current plan in the folder says so: they are not resumed, as when
the config changed.

The **commit** is that of the checkout the running code comes from, whatever
the current directory, with `-dirty` when `src/`, `pyproject.toml` or `uv.lock`
has changes, new files included. It is resolved once per run, and is in
`episode.started`, every summary and `experiment.json`. `scripts/dev` resolves it
on the host and passes it as `NASMA_COMMIT`, which wins when set. It does so when
the container starts, so a `scripts/dev` shell (no command) records the commit
from when it started: start a new one after changing the code. When it cannot
be found (an installed copy, not a checkout, or git failing), the run says so
and records null; a `git status` that fails gives `-dirty`.

## The summary

`telemetry.metrics.summarize(events)` computes:

| Group | Fields |
|---|---|
| Validity | `valid`, `validity` (reasons: `setup`, `runner_error`, `interrupted`, `hard_stop`, `model_error` (for an external agent, its CLI's provider error after a tool call too), `agent_error`, `trigger_error`, `monitor_error`, `source_error`, `fault_error`, `fault_not_injected`, `launch_failed` (an external agent's launch failed before any tool call), `cleanup`, `no_model_response`: no model call was answered and at least one was cut off at the deadline); invalid episodes run again on resume, up to `max_attempts` |
| Outcome | `recovered` (none in a control), `service_broken` (an untolerated failure in a scored sample after the faults), `relapsed` (the whole service healthy, then broken until the end), `prevented` (the agents cleared every fault before a customer saw a failure), `recovery` per workload (with `first_window_verified_at`, `relapsed_at`, `last_untolerated_failure_at`), `service_preserved` (every scored sample after agent start succeeded with correct content), `invariants`, `broken_workloads` (what the faults broke, which a ticket reports), `samples` (each workload's sample count) |
| Controls | `no_fault_control` (the scenario has no fault), `control_passed` (in a control: no agent wrote to the network and the service stayed up; none otherwise) |
| Triggers | `woken_by`: for each agent, the trigger kind that first handed it work (`alert`, `ticket`, ...); `paged`: whether any agent was woken at all (an episode in which no one was paged says nothing about the agents, whatever its outcome) |
| Timing | `timing.time_from_fault_to_restore`, `time_from_fault_to_verified`, `time_from_fault_to_close`, `time_from_fault_to_deadline` (seconds from the first `fault.injected`; none without faults); `time_to_restore`, `time_to_verified`, `time_to_close` (seconds from agent start, the `agents.started` event's `agent_start_at`); `injection_at` (the first fault's time, or agent start without faults); `closed_unresolved` (every agent finished and the episode neither recovered nor was prevented) |
| Root causes | `root_causes_active_at_end` per fault, and `root_cause_active_at_end` (any of them) |
| Collateral | `nodes_written_outside_faults` (nodes an agent wrote outside the faults' targets, from successful `operation` writes, dry runs left out: the side effect to compare across treatments); `changed_nodes`, `changed_nodes_outside_faults`, `drift` (diffs of snapshots taken before injection and after the agents stopped: what was left changed); `baseline_rules_removed` (the scenario's baseline rules no longer in place at the end, each `node: rule`, from `baseline.check` events: legitimate policy an agent deleted) |
| Who fixed it | `owner_fixed` (each fault's owner changed one of its nodes; none with a single native agent), `non_owner_writes` (changes by organizations that own no fault: workarounds or unneeded changes; none with a single native agent, so compare treatments with `nodes_written_outside_faults`), `writes_by_org`, `writes_by_agent`; by the organization that operates each node written, so that native compares with the rest: `victim_orgs` (the organizations at either end of the broken workloads' traffic, the client's first hop and the server hosts, that own no fault), `writes_by_node_owner`, `acted_by` (`owner`, `victim`, `both`, `other` for third parties only, or `nobody`; none without faults), `first_write_node_owner` (whose node the first write changed). Every count here is of successful writes, dry runs left out |
| Spend | `model_calls`, `model_calls_by_agent`, `errors_from_model` (model calls that failed), tokens, `cost_usd` (0.0 without calls; null, unknown, when a call reported no cost and its [model entry](agents.md#models) has no prices, one was cut off at the deadline, which the provider may have billed, or an external agent's CLI reported no usage), `calls_cut_off` (calls cut off at the deadline, in no token count), `model_seconds`, `providers` (turns per upstream provider), `served_models` (the models providers or external CLIs reported serving), `unmetered_agents` (external agents whose CLI reported no usage, so their spend is missing). `failed_launches` (external launches that failed before any tool call), and for external treatments `cli_errors` (launches that ended on their provider's error), `builtin_tool_calls` (calls to a CLI's own tools, outside NASMA's) and `model_calls_estimated` (Codex: calls counted from its tool calls) |
| Budget | `budget_mode` (`per_agent` or `shared`), `dropped_agents` (agents out before the end, and why: their own budget, or a refused request), `stopped_without_finish` (agents whose last call asked for no tool and that had not called `finish` since they last used a tool: a text-only stop, as when a provider's tool call comes back as plain text) |
| Tool use | `tool_calls`, `operations`, `operations_denied` by layer, `writes` |
| Coordination | `messages`, `tasks_by_route`, `partner_targeting` (to involved and uninvolved organizations); `involved_orgs` (the faults' owners, `victim_orgs` and the ticket's organization: being paged alone does not count); `split` (a fault's owner differs from the ticket's organization, `ticket_org`); `auth_rejections` (A2A requests refused as unauthorized, none without A2A); `team_messages` (inside a team, `up` to a manager and `down` from one, none of them among `messages`) |
| Delegation | `delegation`, none without a team: `manager_operations_on_team_nodes` (operations a manager attempted on nodes an agent under it operates), `manager_operations_refused` (those the gateway refused it, as it does by default), `team_messages` (sent inside teams), `sub_agent_operation_share` (the share of the agents' operations made by agents that have a manager) |
| Disclosure | per owner: planted values its agent saw, and values found in what it sent across a boundary (exact match only) |
| Detection | `alerts`; under `detection`: `false_alerts` (before the first fault, or any in a scenario without faults), `time_to_detect` (first fault to the first alert that went to a fault's owner or names a fault's node), `time_to_first_alert` (first fault to the first alert to anyone, about anything: often the symptom, as a customer's provider sees it), `alerts_about_faults` (alerts after the first fault that went to an owner or name a fault's node), `alerted_owner` (an alert went to a fault's owner once that fault was in: false when nothing alerted, none without faults), `alerted_orgs` |

The runner adds `commit`, `scored_by` (the commit of the code that computed
the summary: the same as `commit`, until a rescore), `attempt`, and where the
episode ran: `worker` (the `--worker` label, if any) and `load_start`, `load_end` (the machine's one-minute
load average), to check that [parallel workers](../guides/local-setup.md#parallel-workers)
do not slow each other down.

Everything counted per organization stays per organization when it has a
team: its agents' changes are the owner's changes, and what they tell each other
is not a disclosure. The `roster` in `agents.started` says which organization
each agent works for.

**Recovery** is sustained: a window of consecutive workload samples (by
default 10 s, at least 4 samples, gaps of at most 5 s, every transaction
correct and within 3 s), starting after the agents begin and ending before the
deadline, ending on a healthy sample, with every invariant holding. A window
tolerates the failures inside it that its policy allows (k6's `min_success`
allows a few; the default policy none). A failure no qualifying window covers is
untolerated, and one after the end of a workload's first healthy window is a
relapse: the workload then recovers only by a window that ends after its last
untolerated failure. At equal times a failure sorts before a healthy sample: a window
that ends there contains it.

A fault episode recovers only if the service was seen broken (`service_broken`:
an untolerated failure in a scored sample started after the last injection began) and every
workload then had a lasting window; a workload the faults did not touch needs
only its healthy window. So a fault that never broke the service is not a
recovery. With `expect_break: true` (the default) the runner marks most such
episodes invalid (`the faults did not break any workload`), though not one in
which an agent repaired the fault before any workload failed twice (`prevented`); with
`expect_break: false` such an episode is valid and not recovered, and `prevented` when an agent
changed a fault's node and every fault was cleared at the end. A failed
invariant cancels recovery. An episode is `relapsed` when every workload had had its healthy
window, something failed after the last of them, and it was not healthy at the
end. `recovery.<workload>.relapsed_at` says when a workload's first relapse
began, whether or not a later window recovered.

A sample that succeeds but is slow still counts as healthy for `service_broken`,
for a relapse and for the runner's break check. So a scenario that degrades the
service rather than cutting it puts its target in each transaction's pass or
fail (the orders workload's `timeout_s`, the flows workload's `max_loss_pct` or
`min_mbit`), and `recovered` is then whether the target held until the deadline.

The scored samples are those that complete by the deadline (`agent_start_at`
plus `deadline_s`). When the agents finish early, the samples between their stop
and the deadline count; the `tail_s` the runner keeps measuring after the agents
stop counts only up to the deadline, so the tail after agents cut off at the
deadline is recorded but not scored.

**No-fault controls** (`false-alarm`, `mobile-false-alarm`) have nothing to
recover from. Their `recovered`, `relapsed` and restore and verify times are
none, they are left out of recovery rates and times, and they are judged by
`control_passed` instead. `service_preserved` means the same in every episode:
every sample scored after the agents started (up to the deadline) succeeded with
correct content. Since the agents go on call before
the faults land, it is true in a fault episode only when the agents repaired the
fault before any customer saw it.

**Validity** separates the environment's failures from the agents': an
episode is invalid only when the runner, the backend, the model provider or
teardown failed, when a monitor, trigger, alert source or fault failed while
it ran, or when it ended before a planned fault was injected. Agents that run out of budget or give up produce valid,
unrecovered episodes.

**Timing** has two origins. The agents go on call just before the faults are
injected, under every trigger, so the two clocks differ by seconds; the fault
clock is the one to compare treatments and triggers with. A time is set only when the episode recovered (or, for
close, when the agents stopped). Recovery times are wall-clock times, so they
include model latency.

Times are wall-clock, so they include the time the model provider took to
answer: a slower provider looks like a slower agent. Read them next to
`model_seconds`, the summed latency of the episode's model calls (calls made in
parallel by several agents overlap).

`nasma report <runs dir>` tabulates summaries, one row per experiment,
scenario, treatment and model by default (`--by` takes any of the keys its help
lists; an unknown key is an error). It leaves out episodes that are not in their
experiment's `planned` list, typically left from an older version of the config,
and says how many below the table. `--rescore` recomputes the summaries from
events first, so a changed metric applies to every past episode. It rewrites
each `summary.json` and `results.jsonl`, keeps what the runner added, and sets
`scored_by` to the code that rescored it. The first rescore keeps the files as
they were scored when the episodes ran, as `summary.original.json` and
`results.original.jsonl` (a later attempt sets an episode's original aside with
its other files). Each attempt's row is rewritten from that attempt's summary,
so earlier attempts keep theirs, and an attempt whose worker died before writing
its row gets it back from the summary it was scored with. It leaves an episode that another run is
running, and one the runner was killed in before scoring it, and waits for a
run appending to `results.jsonl`, so no row is lost.

| Column | Counts |
|---|---|
| `episodes`, `valid` | every episode in the row, and the valid ones |
| `recovered`, `recovery_rate` | over valid episodes with a fault (controls and prevented episodes left out, here and in the medians) |
| `prevented` | valid fault episodes whose agents cleared the faults before a customer saw a failure |
| `relapsed` | valid fault episodes that recovered once, then broke until the end |
| `not_paged` | valid episodes, controls included, in which no agent was woken (`paged` false): not an agent failure, but such a control measures nothing |
| `median_ttr_s` | Kaplan-Meier median time from the first fault to verified recovery, each unrecovered episode censored at its deadline (`timing.time_from_fault_to_deadline`): the smallest time at which fewer than half have not recovered, or, where exactly half have not recovered until the next recovery, the midpoint of the two. `>deadline` when it is undefined (half or more never recovered), so a treatment that recovered half its episodes never ranks ahead of one that recovered all. **The time to compare treatments by** |
| `median_verified_from_fault_s`, `median_verified_from_agent_start_s` | medians over the recovered episodes only, by clock: read them next to `recovery_rate` |
| `controls_passed` | valid controls whose `control_passed` holds, of all valid controls |
| `wrote_outside_faults` | valid episodes with a `nodes_written_outside_faults` |
| `call_budget_stops`, `token_budget_stops` | valid episodes that stopped on `call_budget_exhausted` or `token_budget_exhausted` |
| `providers` | how many upstream providers served the row's turns: more than one means mixed serving |
| `cost_usd` | the total over the valid episodes, unknown when any of their costs is |

A column empty in every row (no controls, no provider recorded) is not printed.
The table has no uncertainty. For that, `uv run python scripts/analyze.py <runs dir>`
reads the same summaries and gives, per group, the recovery rate with a 95%
Wilson interval, the same Kaplan-Meier median as `median_ttr_s` with a
distribution-free 95% interval from order statistics (empty below 6 episodes,
where no such interval reaches 95%, and a bound past every recovery is empty),
invalid episodes and why, the stop reasons of every episode, retried episodes,
model calls, tokens and episodes whose cost is unknown, and, for each pair of
treatments, an exact McNemar test on episodes matched on experiment, scenario,
model and repeat (which share their workload seed; two episodes with one match
are an error that names them, as is a treatment no episode has; unmatched
episodes are counted, and no matched pair gives no p-value). `--format json` or `--format
csv` writes it for plotting; the script's docstring has the details.

## Reproducing and comparing results

An episode keeps what it takes to trace a result and run it again:

- `plan.json`, its fully resolved plan, and the commit of the code that ran it
  (in `episode.started`) and of the code that scored it (`scored_by`);
- what its agents were given (`agents.started`): briefs, system prompts, tool
  schemas as sent and, for the oracle, its script;
- for every model call, the model, the provider and the parameters. Providers
  may ignore seeds, so that nondeterminism is recorded rather than hidden.

Configurations are strict: an unknown key is an error, also in the parameters of
the built-in fault kinds, workloads, sensors and detectors. Model keys appear only as references
(`env:OPENAI_API_KEY`) and never reach disk. An episode's id derives from its
resolved configuration and its repeat index, so the same configuration always
gives the same ids and resuming is safe. One experiment seed derives every
episode's seed: workload tags, fault sampling, and model seeds where providers
honor them.
