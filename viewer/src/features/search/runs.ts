import type { Route } from '@/app/route'
import { byKey, parentOf, type Experiment, type Result, type ScenarioInfo } from '@/data'
import { resultStatus, STATUS_WORD, type Status } from '@/lib/status'
import { createEngineAsync, type Hit, type Rec } from './engine'
import { completions, matcher, type Facet, type Facets, type Filter } from './query'

// The runs in the open folder as search records: each experiment, each of its scenarios and each
// episode (a results row). Ids carry the experiment's key, not its name, so two experiments of the
// same name in different folders never collide.

export type RunRec = Rec & {
  kind: 'experiment' | 'scenario' | 'episode'
  /** The experiment's key. */
  exp: string
  f: Facets
  /** Where it opens (the palette makes the link with route.ts's `format`). */
  to: Route
  status?: Status
  ttr?: number | null
  cost?: number
  scenario?: string
  repeat?: number
}

const KIND_ORDER = { experiment: 0, scenario: 1, episode: 2 }
const WEIGHT = { experiment: 1.1, scenario: 1, episode: 0.8 }

const uniq = (xs: (string | null | undefined)[]) => [...new Set(xs.filter((x): x is string => !!x))]

const orgsOf = (r: Result) =>
  uniq([...r.faults.map((f) => f.owner), r.ticketOrg, ...((r.raw?.involved_orgs as string[] | undefined) ?? [])])

function episodeRec(x: Experiment, r: Result): RunRec {
  const seen = x.episodes.has(r.id)
  const status = resultStatus(r)
  // The word the row shows (`not recovered`) as one value (`status:not-recovered`), beside the id (`failed`).
  const statuses = uniq([status, STATUS_WORD[status].replace(/ /g, '-')])
  return {
    id: `e|${x.key}|${r.id}`,
    kind: 'episode',
    exp: x.key,
    title: `${r.scenario} · ${r.treatment} · ${r.model} · r${r.repeat}`,
    keys: [r.id, ...r.faults.flatMap((f) => [f.class, f.fault])],
    crumb: x.key,
    body: uniq([r.error, r.raw?.stop_reason]).join(' · '),
    // Its status (`failed`, `recovered`) and how it ran (topology, backend, controller, trigger) are
    // found by their words too. Not the word the row shows: `not` is a stop word, so a failed
    // episode would be found by `recovered`. Not keys: a key equal to the query makes a Top hit of
    // any one such episode.
    code: uniq([status, r.topology, r.backend, r.raw?.control, r.trigger]).join(' '),
    f: {
      kind: ['episode'],
      status: statuses,
      model: uniq([r.model]),
      treatment: uniq([r.treatment]),
      fault: uniq(r.faults.map((f) => f.class)),
      exp: [x.key],
      scenario: uniq([r.scenario]),
      org: orgsOf(r),
    },
    // Without its events there is nothing to replay: the scenario's row instead.
    to: seen ? { view: 'replay', exp: x.key, ep: r.id } : { view: 'runs', exp: x.key, scenario: r.scenario },
    status,
    ttr: r.recovered ? r.ttr : null,
    cost: r.costUsd ?? undefined,
    scenario: r.scenario,
    repeat: r.repeat,
  }
}

function scenarioRec(x: Experiment, name: string, info: ScenarioInfo | undefined, runs: Result[]): RunRec {
  const first = runs.find((r) => r.faults.length) ?? runs[0]
  const title = info?.title || name
  // A title made from the description's first sentence is not said again below it, and the
  // scenario's name, which it then hides, is shown after the experiment's.
  const desc = info?.description ?? ''
  const body = desc.toLowerCase().startsWith(title.toLowerCase())
    ? desc.slice(title.length).replace(/^[\s.:;,]+/, '')
    : desc
  return {
    id: `s|${x.key}|${name}`,
    kind: 'scenario',
    exp: x.key,
    title,
    keys: [name],
    crumb: title === name ? x.key : `${x.key} › ${name}`,
    body: body || undefined,
    f: {
      kind: ['scenario'],
      exp: [x.key],
      scenario: [name],
      fault: uniq(first.faults.map((f) => f.class)),
      org: uniq(runs.flatMap(orgsOf)),
    },
    to: { view: 'runs', exp: x.key, scenario: name },
    scenario: name,
  }
}

/** Every record of one experiment; `scenarios`: titles and descriptions, once read. */
function recordsOf(x: Experiment, scenarios: Map<string, ScenarioInfo> = x.scenarios): RunRec[] {
  const byScenario = new Map<string, Result[]>()
  for (const r of x.results) {
    const runs = byScenario.get(r.scenario)
    if (runs) runs.push(r)
    else byScenario.set(r.scenario, [r])
  }
  return [
    {
      id: `x|${x.key}`,
      kind: 'experiment',
      exp: x.key,
      title: x.name,
      keys: [x.key],
      crumb: parentOf(x.key) || undefined,
      body: x.description,
      f: { kind: ['experiment'], exp: [x.key] },
      to: { view: 'runs', exp: x.key },
    },
    ...[...byScenario].map(([name, runs]) => scenarioRec(x, name, scenarios.get(name), runs)),
    ...x.results.map((r) => episodeRec(x, r)),
  ]
}

/** Filters alone list experiments, then scenarios, then episodes, each in the sidebar's folder order. */
const byPlace = (a: RunRec, b: RunRec) =>
  KIND_ORDER[a.kind] - KIND_ORDER[b.kind] ||
  byKey(a.exp, b.exp) ||
  (a.scenario ?? '').localeCompare(b.scenario ?? '') ||
  (a.repeat ?? 0) - (b.repeat ?? 0)

/** The runs index over experiments `xs`, with scenario titles and descriptions by experiment key, once read. */
export async function createRunsIndex(xs: Experiment[], titles = new Map<string, Map<string, ScenarioInfo>>()) {
  const all = xs.flatMap((x) => recordsOf(x, titles.get(x.key)))
  const engine = await createEngineAsync(all, (r) => WEIGHT[r.kind])
  const values = new Map<Facet, Map<string, number>>()

  const api = {
    search(text: string, filters: Filter[] = []): { hits: Hit<RunRec>[]; partial: boolean } {
      const ok = filters.length ? matcher(filters, (k) => api.values(k).keys()) : undefined
      const found = engine.search(text, filters.length ? Infinity : 100, ok && ((r) => ok(r.f)))
      if (!text.trim()) found.hits.sort((a, b) => byPlace(a.rec, b.rec))
      return found
    },
    /** Each value of `key` with how many records have it (under `filters`, when given). */
    values(key: Facet, filters: Filter[] = []): Map<string, number> {
      if (!filters.length && values.has(key)) return values.get(key)!
      const ok = filters.length ? matcher(filters, (k) => api.values(k).keys()) : () => true
      const out = new Map<string, number>()
      for (const r of all) if (ok(r.f)) for (const v of r.f[key] ?? []) out.set(v, (out.get(v) ?? 0) + 1)
      if (!filters.length) values.set(key, out)
      return out
    },
    /** Values to complete `typed` with, under the other filters. */
    complete(key: Facet, typed: string, filters: Filter[] = []) {
      return completions(api.values(key, filters), typed)
    },
    get: engine.get,
    experiments: () => all.filter((r) => r.kind === 'experiment'),
  }
  return api
}

export type RunsIndex = Awaited<ReturnType<typeof createRunsIndex>>
