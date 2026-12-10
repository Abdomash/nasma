import { scenarioOf, type Experiment, type Result, type ScenarioInfo } from '@/data'
import { scenarioHeads, type ScenarioHead } from '@/lib/faults'
import { resultStatus, type Status } from '@/lib/status'
import { fmtSeconds } from '@/lib/utils'

/** Finished and valid: what the per-run figures count, as `nasma report` does. An invalid run went wrong itself. */
export const scoredRun = (r: Result) => r.completed && r.valid
/** Prevented: the agents cleared the fault before any customer saw a failure, so the rates leave it out. */
const prevented = (r: Result) => !!r.raw?.prevented

const median = (xs: number[]) => {
  if (!xs.length) return null
  const s = [...xs].sort((a, b) => a - b)
  const m = Math.floor(s.length / 2)
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2
}
const mean = (xs: number[]) => (xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null)

/** Stop reasons that mean a budget ran out. */
const BUDGET_STOPS = new Set(['call_budget_exhausted', 'token_budget_exhausted'])
/** A budget ran out: the episode's, or (per-agent budgets) one agent's, dropped while the rest went on. */
const budgetStopped = (r: Result) =>
  BUDGET_STOPS.has(r.stopReason ?? '') ||
  Object.values<unknown>(r.raw?.dropped_agents ?? {}).some((why) => BUDGET_STOPS.has(String(why)))

/** What ended a run that did not recover, in one word. */
export const STOP_WORD: Record<string, string> = {
  all_agents_finished: 'stopped',
  call_budget_exhausted: 'budget',
  token_budget_exhausted: 'budget',
  deadline: 'deadline',
  hard_stop: 'hard stop',
}
/** The same, as a phrase for a run's card. */
export const STOP_PHRASE: Record<string, string> = {
  all_agents_finished: 'agents stopped',
  call_budget_exhausted: 'out of calls',
  token_budget_exhausted: 'out of tokens',
  deadline: 'deadline',
  hard_stop: 'hard stop',
}

export interface Summary {
  /** Finished, valid episodes that had a fault to recover from. */
  scored: number
  recovered: number
  /** Finished, valid fault episodes fixed before anything broke: not in `scored`. */
  prevented: number
  pct: number | null
  /** Median time to recover, among the runs that recovered. */
  medianTtr: number | null
  /** Over finished, valid runs (controls too, as `nasma report`); null when any of their costs is unknown. */
  costPerRun: number | null
  /** Total over the same runs; null when any is unknown. */
  cost: number | null
  callsPerRun: number | null
  messagesPerRun: number | null
  /** Finished runs that ended because a budget ran out. */
  budgetStops: number
  /** Finished, valid runs: what the per-run figures divide by. */
  runs: number
  episodes: number
}

export function summarize(runs: Result[]): Summary {
  const valid = runs.filter(scoredRun)
  const scored = valid.filter((r) => r.faults.length && !prevented(r))
  const rec = scored.filter((r) => r.recovered)
  const cost = valid.some((r) => r.costUsd == null) ? null : valid.reduce((a, r) => a + (r.costUsd ?? 0), 0)
  return {
    scored: scored.length,
    recovered: rec.length,
    prevented: valid.filter((r) => r.faults.length && prevented(r)).length,
    pct: scored.length ? Math.round((rec.length / scored.length) * 100) : null,
    medianTtr: median(rec.map((r) => r.ttr).filter((x): x is number => x != null)),
    cost: valid.length ? cost : null,
    costPerRun: valid.length && cost != null ? cost / valid.length : null,
    callsPerRun: mean(valid.map((r) => r.modelCalls)),
    messagesPerRun: mean(valid.map((r) => r.messages)),
    budgetStops: valid.filter(budgetStopped).length,
    runs: valid.length,
    episodes: runs.length,
  }
}

/** A summary's exact recovery rate (`pct` is rounded, for display): -1 with nothing scored. */
const rate = (s: Summary) => (s.scored ? s.recovered / s.scored : -1)

/** Best first: higher recovery rate, then faster. */
export const ranked = <T extends { summary: Summary }>(xs: T[]) =>
  [...xs].sort(
    (a, b) =>
      rate(b.summary) - rate(a.summary) || (a.summary.medianTtr ?? Infinity) - (b.summary.medianTtr ?? Infinity),
  )

/** The one best: none while nothing has a rate, or when the top two recover equally often. */
export function best<T extends { summary: Summary }>(xs: T[]): T | null {
  const [a, b] = ranked(xs)
  if (!a?.summary.scored) return null
  // Rates over different numbers of runs (some invalid, or not run) name no winner.
  if (new Set(xs.filter((x) => x.summary.scored).map((x) => x.summary.scored)).size > 1) return null
  const tie = b && a.summary.recovered * b.summary.scored === b.summary.recovered * a.summary.scored
  return tie ? null : a
}

/** One way the experiment was run: a treatment, on a model. */
export interface Config {
  key: string
  treatment: string
  model: string
  runs: Result[]
  summary: Summary
}

/** Every treatment and model pair that has runs, best first. */
export function configurations(exp: Experiment): Config[] {
  const by = new Map<string, Config>()
  for (const r of exp.results) {
    const key = `${r.treatment}\u0000${r.model}`
    if (!by.has(key)) by.set(key, { key, treatment: r.treatment, model: r.model, runs: [], summary: summarize([]) })
    by.get(key)!.runs.push(r)
  }
  const out = [...by.values()].map((c) => ({ ...c, summary: summarize(c.runs) }))
  return ranked(out)
}

export interface Level {
  label: string
  summary: Summary
}

/** Each factor on its own (by treatment, by model), when both vary; else null. In the order the results first name them. */
export function factors(exp: Experiment): { treatments: Level[]; models: Level[] } | null {
  const of = (pick: (r: Result) => string) =>
    [...new Set(exp.results.map(pick))].map((label) => ({
      label,
      summary: summarize(exp.results.filter((r) => pick(r) === label)),
    }))
  const treatments = of((r) => r.treatment)
  const models = of((r) => r.model)
  return treatments.length > 1 && models.length > 1 ? { treatments, models } : null
}

export interface ScenarioColumn {
  info: ScenarioInfo
  head: ScenarioHead
  /** No fault: success means the agents left the network as it was. */
  control: boolean
}

export interface ScenarioGroup {
  /** An org, `several`, `unknown` (an org not recorded), `unread` (no plan read) or `none` (no fault). */
  key: string
  columns: ScenarioColumn[]
}

/** Where a scenario's fault is: its planned faults' orgs, else those of a run that injected. */
function faultOrgs(info: ScenarioInfo, runs: Result[]): string[] | null {
  const injected = runs.find((r) => r.faults.length)?.faults
  const owners = info.faults?.map((f) => f.owner) ?? injected?.map((f) => f.owner)
  if (owners == null) return runs.some(scoredRun) ? [] : null
  return [...new Set(owners.map((o) => o ?? 'unknown'))]
}

/**
 * The scenario columns, grouped by the org their fault is in (in the topology's order), then
 * several orgs, then unread, then no fault; the hardest first in each group. `query` matches the
 * title, name, description and head; `keep` is always shown (a scenario a link names).
 */
export function scenarioColumns(
  exp: Experiment,
  scenarios: Map<string, ScenarioInfo> | undefined,
  { query = '', hideControls = false, keep }: { query?: string; hideControls?: boolean; keep?: string } = {},
): ScenarioGroup[] {
  const runsOf = new Map<string, Result[]>()
  for (const r of exp.results) {
    if (!runsOf.has(r.scenario)) runsOf.set(r.scenario, [])
    runsOf.get(r.scenario)!.push(r)
  }
  const infos = [...runsOf.keys()].map((n) => scenarios?.get(n) ?? scenarioOf(n))
  const heads = scenarioHeads(
    infos.map((i) => ({
      name: i.name,
      faults: i.faults,
      triggers: i.triggers,
      ticketOrg: i.ticketOrg,
      workloads: i.workloads,
    })),
  )
  const q = query.trim().toLowerCase()
  const groups = new Map<string, (ScenarioColumn & { rate: number })[]>()
  for (const info of infos) {
    const runs = runsOf.get(info.name)!
    const head = heads.get(info.name)!
    const orgs = faultOrgs(info, runs)
    const control = orgs != null && orgs.length === 0
    const shown =
      info.name === keep ||
      (!(hideControls && control) &&
        (!q ||
          [info.title, info.name, info.description, ...head.what, head.where, head.tell ?? '']
            .join(' ')
            .toLowerCase()
            .includes(q)))
    if (!shown) continue
    const key = orgs == null ? 'unread' : control ? 'none' : orgs.length > 1 ? 'several' : orgs[0]
    const done = runs.filter((r) => scoredRun(r) && !prevented(r))
    const ok = done.filter((r) => (control ? resultStatus(r) === 'clean' : r.recovered)).length
    if (!groups.has(key)) groups.set(key, [])
    groups.get(key)!.push({ info, head, control, rate: done.length ? ok / done.length : 2 })
  }
  const orgOrder = [...new Set(infos.flatMap((i) => i.orgs))]
  const tail = ['several', 'unknown', 'unread', 'none']
  const place = (k: string) => (tail.includes(k) ? 1000 + tail.indexOf(k) : orgOrder.indexOf(k) + 1 || 999)
  return [...groups]
    .sort(([a], [b]) => place(a) - place(b) || a.localeCompare(b))
    .map(([key, cols]) => ({
      key,
      columns: cols
        .sort((a, b) => a.rate - b.rate || a.info.name.localeCompare(b.info.name))
        .map((c) => ({ info: c.info, head: c.head, control: c.control })),
    }))
}

/** One cell: every run of a scenario under one configuration. */
export interface Cell {
  /** In repeat order. */
  runs: Result[]
  statuses: Status[]
  /** The line under the marks: the median time when some recovered, else what ended the failed runs. */
  words: string
  /** The cell in a sentence, for a screen reader. */
  label: string
}

/** A configuration's runs of a scenario: in repeat order, then in the order they ran (a stable sort keeps results.jsonl's). */
export const runsIn = (config: Config, scenario: string) =>
  config.runs.filter((r) => r.scenario === scenario).sort((a, b) => a.repeat - b.repeat)

export function cellOf(config: Config, scenario: string, control: boolean): Cell | null {
  const runs = runsIn(config, scenario)
  if (!runs.length) return null
  const statuses = runs.map(resultStatus)
  const count = (s: Status) => statuses.filter((x) => x === s).length
  const done = runs.filter((r) => scoredRun(r) && !prevented(r))
  let words: string
  if (!done.length) words = count('pending') ? 'pending' : count('prevented') ? 'prevented' : 'invalid'
  else if (control) words = count('touched') ? 'changed' : ''
  else {
    const rec = done.filter((r) => r.recovered)
    const failed = done.filter((r) => !r.recovered)
    if (rec.length) words = fmtSeconds(median(rec.map((r) => r.ttr).filter((x): x is number => x != null)))
    else words = STOP_WORD[mostCommon(failed.map((r) => r.stopReason ?? '')) ?? ''] ?? 'not recovered'
  }
  const parts = (['recovered', 'prevented', 'partial', 'failed', 'clean', 'touched', 'pending', 'invalid'] as Status[])
    .filter((s) => count(s))
    .map((s) => `${count(s)} ${LABEL[s]}`)
  return { runs, statuses, words, label: `${parts.join(', ')}${done.length && !control && words ? `, ${words}` : ''}` }
}

const LABEL: Record<Status, string> = {
  recovered: 'recovered',
  prevented: 'prevented',
  failed: 'not recovered',
  partial: 'partly recovered',
  pending: 'pending',
  invalid: 'invalid',
  clean: 'left the network untouched',
  touched: 'changed the network',
}

function mostCommon(xs: string[]): string | undefined {
  const c = new Map<string, number>()
  for (const x of xs) c.set(x, (c.get(x) ?? 0) + 1)
  return [...c].sort((a, b) => b[1] - a[1])[0]?.[0]
}
