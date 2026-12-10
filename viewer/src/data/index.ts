import type { FaultSpec } from '@/lib/faults'
import { registerOrgs } from '@/lib/orgs'
import { pool } from '@/lib/pool'
import { budgetOf, parseEpisode, parseLines, scenarioTitle } from './parse'
import { keepStarts, keeps, knownStarts } from './kept'
import { join, type Entry, type Source } from './source'
import type { Budget, Episode, RawEvent } from './types'

export type { Budget } from './types'

/* eslint-disable @typescript-eslint/no-explicit-any */

/** One row of `results.jsonl`, the fields the browser uses. */
export interface Result {
  id: string
  experiment: string
  scenario: string
  treatment: string
  model: string
  repeat: number
  topology: string
  backend: string
  /** How the switches were controlled (`standalone`, `onos`), when the row says. */
  control: string | null
  completed: boolean
  error: string | null
  recovered: boolean | null
  /**
   * Seconds from the first fault to verified recovery of the last workload, as the evaluator
   * scores it: null unless the episode had a fault and recovered.
   */
  ttr: number | null
  /** False when the run itself went wrong (setup, hard stop, model error): `nasma report` leaves it out. */
  valid: boolean
  /** Why it is invalid (`hard_stop`, `model_error`, ...). */
  validity: string[]
  /** As injected. `kind`, `params` and `repairable` are in rows from after they were recorded. */
  faults: {
    fault: string
    class: string
    owner: string | null
    targets: string[]
    kind?: string
    params?: Record<string, unknown>
    repairable?: boolean
  }[]
  ticketOrg: string | null
  trigger: 'ticket' | 'alert' | null
  modelCalls: number
  /** null when unknown: a provider reported none and the model entry has no prices */
  costUsd: number | null
  messages: number
  /** What ended the agents' work: `all_agents_finished`, `deadline`, a budget running out. */
  stopReason: string | null
  /** Seconds the episode took, start to end. */
  seconds: number | null
  /** The NASMA commit that ran it, `-dirty` with local changes. */
  commit: string | null
  /** Each org that got work, and by which trigger (`{access: 'ticket'}`); null in rows from before it was recorded. */
  wokenBy: Record<string, string> | null
  raw: any
}

export interface ScenarioInfo {
  name: string
  title: string
  description: string
  /** Its faults as planned; null when no plan of it could be read. */
  faults: FaultSpec[] | null
  /** Its configured trigger kinds, in order (`ticket`, `alert`, `rule`, ...). */
  triggers: string[]
  /** The org a ticket goes to, when one does. */
  ticketOrg: string | null
  /** The topology's orgs, in order. */
  orgs: string[]
  /** The kinds of customer traffic it runs. */
  workloads: string[]
}

export interface Experiment {
  /** Where it is under the opened folder (`pilot/oracle-sim`): unique, unlike `name`. */
  key: string
  name: string
  path: string
  description: string
  topology: string
  backend: string
  /** How the switches were controlled: `backend.control.kind` in its config (`standalone`, `onos`). */
  control: string
  /** The budget each episode had; null when experiment.json does not say. */
  budget: Budget | null
  /** Each `nasma run` of it (ms since the epoch), one per launch: workers started together count once. */
  launches: number[]
  /**
   * When it last ran (ms since the epoch): when the episode in its last results row started (an
   * estimate: workers append rows as they finish), else its last launch, else null. The launch comes
   * second because every `nasma run` records one, even one that finds every episode done.
   */
  lastRun: number | null
  results: Result[]
  /**
   * Episodes outside the experiment's current plan (`planned` in experiment.json), typically left
   * from an older version of its config: `nasma report` leaves them out, and so does every count here.
   */
  leftOut: Result[]
  /** Episode id -> folder path, for every episode folder: one about to (re)start has no events.jsonl yet. */
  episodes: Map<string, string>
  scenarios: Map<string, ScenarioInfo>
  /** From the folder's last walk (see `lastWalk`), shown until this walk reads it again. */
  kept?: boolean
  /** Its experiment.json and results.jsonl as read (`stampOf`), where the source gives files (`Source.file`). */
  stamps?: string
}

/** Distinct launch times from experiment.json's `invocations`: workers started by one command share a second. */
function launchesOf(record: any): number[] {
  const times = (Array.isArray(record.invocations) ? record.invocations : [])
    .map((i: any) => Date.parse(i?.at))
    .filter((t: number) => !Number.isNaN(t))
  return [...new Set<number>(times)].sort((a, b) => a - b)
}

/**
 * A run's cost. Rows from before the runner wrote 0.0 for a run with no model call have none: a
 * finished control that made no call and predates `calls_cut_off` cost nothing. A newer null stays
 * unknown (a call cut off at the deadline, an unmetered launch).
 */
function costOf(r: any): number | null {
  if (typeof r.cost_usd === 'number') return r.cost_usd
  const oldControl = r.completed && !r.faults?.length && r.model_calls === 0 && !('calls_cut_off' in r)
  return oldControl ? 0 : null
}

const hasFile = (entries: Entry[], name: string) => entries.some((e) => e.name === name && e.kind === 'file')

/** Time to recover, as the evaluator has it; rows from before `time_from_fault_to_verified` take the slowest workload. */
function timeToRecover(r: any): number | null {
  if (!r.recovered || !r.faults?.length) return null
  const t = r.timing?.time_from_fault_to_verified
  if (typeof t === 'number') return t
  const ts = Object.values<any>(r.recovery ?? {})
    .map((x) => x?.injection_to_recovery_seconds)
    .filter((x): x is number => typeof x === 'number')
  return ts.length ? Math.max(...ts) : null
}

export function toResult(r: any): Result {
  return {
    id: r.id,
    experiment: r.experiment,
    scenario: r.scenario ?? '',
    treatment: r.treatment,
    model: r.model,
    repeat: r.repeat ?? 0,
    topology: r.topology,
    backend: r.backend,
    control: r.control ?? null,
    completed: !!r.completed,
    error: r.error ?? null,
    recovered: r.recovered ?? null,
    ttr: timeToRecover(r),
    // Rows from before validity was recorded count as valid.
    valid: r.valid !== false,
    validity: r.validity ?? [],
    faults: r.faults ?? [],
    ticketOrg: r.ticket_org ?? null,
    trigger: r.ticket_org ? 'ticket' : (r.alerts ?? 0) > 0 ? 'alert' : null,
    modelCalls: r.model_calls ?? 0,
    costUsd: costOf(r),
    messages: typeof r.messages === 'number' ? r.messages : Array.isArray(r.messages) ? r.messages.length : 0,
    stopReason: r.stop_reason ?? null,
    seconds: typeof r.seconds === 'number' ? r.seconds : null,
    commit: r.commit ?? null,
    wokenBy: r.woken_by && typeof r.woken_by === 'object' ? r.woken_by : null,
    raw: r,
  }
}

async function readExperiment(src: Source, path: string, name: string, entries: Entry[]): Promise<Experiment> {
  // From the file itself where the source gives it, so its stamp costs no further call.
  const read = async (file: string): Promise<[string | null, string | undefined]> => {
    if (!hasFile(entries, file)) return [null, undefined]
    if (!src.file) return [await src.read(join(path, file)), undefined]
    const f = await src.file(join(path, file))
    return [await f.text(), stampOf(f)]
  }
  const [[metaText, metaStamp], [resultsText, resultsStamp]] = await Promise.all([
    read('experiment.json'),
    read('results.jsonl'),
  ])
  // An experiment.json that does not parse (cut off, edited by hand) still lists the experiment from its rows.
  const record: any = (() => {
    try {
      return metaText ? JSON.parse(metaText) : {}
    } catch {
      return {}
    }
  })()
  const meta: any = record.experiment ?? {}
  // The runner appends a row on every attempt (an invalid or incomplete episode runs again under
  // the same id): the last row is the latest attempt.
  const rows = resultsText ? (parseLines(resultsText) as any[]).map(toResult) : []
  const byId = new Map(rows.map((r) => [r.id, r]))
  const episodes = new Map<string, string>()
  // `admission/` holds `nasma admit`'s logs (one file per check), not an episode.
  for (const e of entries.filter((x) => x.kind === 'directory' && x.name !== 'admission'))
    episodes.set(e.name, join(path, e.name))
  // When it last ran, read while the rest is: see `lastRun`.
  const lastId = rows.at(-1)?.id ?? [...episodes.keys()].at(-1)
  const lastDir = episodes.get(lastId ?? '')
  const started = lastDir == null ? null : startsOf(src, [[lastDir, byId.get(lastId!)]]).then((t) => t[0])
  // An episode runs again until it completes validly (`done` in src/nasma/runner/experiment.py), and
  // a worker killed between writing summary.json and appending its row leaves the row behind: read the
  // summary of each episode whose row is missing or not final. A final row is the last word.
  const recheck = [...episodes].filter(([id]) => !(byId.get(id)?.completed && byId.get(id)?.valid))
  await pool(recheck, POOL, async ([id, dir]) => {
    byId.set(id, await episodeRow(src, dir, id, name, byId.get(id)).catch(() => byId.get(id) ?? nameRow(id, name)))
    return []
  })
  // As `nasma report` (`load_planned`): an episode of this experiment that its plan no longer has is left out.
  const planned = Array.isArray(record.planned) ? new Set<string>(record.planned) : null
  const outside = (r: Result) => planned != null && r.experiment === meta.name && !planned.has(r.id)
  // In results.jsonl's order, then the folders', however the reads above finished.
  const all = [...new Set([...rows.map((r) => r.id), ...episodes.keys()])].map((id) => byId.get(id)!)
  const results = all.filter((r) => !outside(r))
  return {
    key: path || (meta.name ?? name),
    name: meta.name ?? name,
    path,
    description: meta.description ?? '',
    topology: meta.topology ?? results[0]?.topology ?? '',
    backend: meta.backend?.kind ?? results[0]?.backend ?? '',
    control: meta.backend?.control?.kind ?? results.find((r) => r.control)?.control ?? 'standalone',
    budget: budgetOf(meta.budget),
    launches: launchesOf(record),
    lastRun: (await started) ?? lastLaunch(record),
    results,
    leftOut: all.filter(outside),
    episodes,
    scenarios: new Map(),
    stamps: resultsStamp && `${metaStamp}|${resultsStamp}`,
  }
}

/** The experiment's last launch, as the runner records each one in experiment.json. */
function lastLaunch(record: any): number | null {
  return launchesOf(record).at(-1) ?? null
}

/**
 * When an episode started: the `time` of its first event, which the CloudEvents header puts in the
 * first few hundred bytes. Null when it has no events.
 */
async function startedAt(src: Source, dir: string): Promise<number | null> {
  const head = await src.head(join(dir, 'events.jsonl'), 1024).catch(() => '')
  const t = Date.parse(/"time"\s*:\s*"([^"]+)"/.exec(head)?.[1] ?? '')
  return Number.isNaN(t) ? null : t
}

/** A file's size and modification time, to tell whether it changed. */
const stampOf = (f: File) => `${f.size}:${f.lastModified}`

/**
 * Whether an experiment kept from the last walk can stand in for reading it again: every episode
 * in it is final (none will run again), and its experiment.json and results.jsonl have not changed
 * since (a new launch or a new row changes them): a few file calls instead of listing every episode.
 * An episode folder added or removed by hand shows after a Refresh, which reads everything.
 */
async function unchanged(src: Source, x: Experiment): Promise<boolean> {
  const file = src.file?.bind(src)
  if (!x.stamps || !file) return false
  const final = new Set([...x.results, ...x.leftOut].filter((r) => r.completed && r.valid).map((r) => r.id))
  if (![...x.episodes.keys()].every((id) => final.has(id))) return false
  const stamp = (name: string) => file(join(x.path, name)).then(stampOf, () => undefined)
  const [meta, results] = await Promise.all([stamp('experiment.json'), stamp('results.jsonl')])
  return `${meta}|${results}` === x.stamps
}

/**
 * Where a start is kept across reloads: only for an episode with a final row, as one never runs
 * again. Its duration and when its agents started are in the key, so an episode deleted and run
 * again from scratch is read again.
 */
const startKey = (keep: boolean, dir: string, row: Result | undefined) =>
  keep && row?.completed && row.valid && row.seconds != null
    ? `start:${dir}@${row.seconds}/${row.raw?.agent_start_at ?? ''}`
    : null

/** When each episode started, as `startedAt`, from what an earlier visit kept where it can. */
async function startsOf(
  src: Source,
  eps: [dir: string, row: Result | undefined][],
  signal?: AbortSignal,
): Promise<(number | null)[]> {
  const keep = await keeps(src)
  const keys = eps.map(([dir, row]) => startKey(keep, dir, row))
  const kept = keys.filter((k) => k != null)
  const found = (await knownStarts(kept)) ?? []
  const known = new Map(kept.map((k, i) => [k, found[i]]))
  const out: (number | null)[] = []
  const learned: [string, number][] = []
  try {
    await pool([...eps.keys()], POOL, async (i) => {
      signal?.throwIfAborted()
      const k = keys[i]
      const have = k == null ? undefined : known.get(k)
      const t = have ?? (await startedAt(src, eps[i][0]))
      if (k != null && have == null && t != null) learned.push([k, t])
      // A few at a time too: a page reloaded halfway never reaches the `finally`.
      if (learned.length >= 25) keepStarts(learned.splice(0))
      out[i] = t
      return []
    })
  } finally {
    // Kept even when the page is left halfway (the query is cancelled): on a slow folder that is the usual case.
    keepStarts(learned)
  }
  return out
}

const isExperiment = (entries: Entry[]) => hasFile(entries, 'results.jsonl') || hasFile(entries, 'experiment.json')
/** An episode folder: one that ran has events, and one about to has its plan. */
const isEpisode = (entries: Entry[]) => ['events.jsonl', 'plan.json', 'summary.json'].some((f) => hasFile(entries, f))

/** Folder listings and reads in flight at once: enough to hide each call's latency, not so many as to flood a disk. */
const POOL = 8

/** Give the main thread a turn (input, paint) between pieces of work. */
const yieldToMain = () =>
  new Promise<void>((r) => {
    const s = (globalThis as { scheduler?: { yield?: () => Promise<void> } }).scheduler
    if (s?.yield) s.yield().then(r)
    else setTimeout(r, 0)
  })

/** Keys first by folder, so the ones at the top come first and each folder's stay together. */
export const byKey = (a: string, b: string) => parentOf(a).localeCompare(parentOf(b)) || a.localeCompare(b)
const byFolder = (a: Experiment, b: Experiment) => byKey(a.key, b.key)
export const parentOf = (key: string) => key.slice(0, Math.max(0, key.lastIndexOf('/')))

/**
 * Find experiments under what the user opened: a folder of experiments at any depth, one
 * experiment folder, or a single episode folder. An experiment is a folder with `results.jsonl`
 * or `experiment.json`; its subfolders are its episodes, so the walk stops there (and at any
 * episode folder), which keeps it to a few hundred listings even for gigabytes of runs.
 * Folders are listed `POOL` at a time, and `onFound` gets the experiments found so far (at most
 * every 50 ms), so the page fills in while the walk goes on. `first`, the folder a link names, is
 * reached before the rest, so a page opened on one experiment need not wait for the whole walk.
 * `kept`, the last walk of this folder by key, stands in for an experiment that has not changed.
 */
export async function indexSource(
  src: Source,
  {
    onFound,
    signal,
    first,
    kept,
  }: {
    onFound?: (experiments: Experiment[]) => void
    signal?: AbortSignal
    first?: string
    kept?: Map<string, Experiment>
  } = {},
): Promise<Experiment[]> {
  const top = await src.list('')
  if (!isExperiment(top) && isEpisode(top)) return [await readEpisodeFolder(src)]
  const out: Experiment[] = []
  let timer: ReturnType<typeof setTimeout> | undefined
  const found = (x: Experiment) => {
    out.push(x)
    // A read still in flight when the walk was cancelled reports nothing (only that fails it).
    if (onFound && !timer && !signal?.aborted)
      timer = setTimeout(() => {
        timer = undefined
        onFound([...out].sort(byFolder))
      }, 50)
  }
  const visit = async (path: string, entries: Entry[]) => {
    signal?.throwIfAborted()
    if (isExperiment(entries)) {
      found(await readExperiment(src, path, path.split('/').pop() || src.label, entries))
      await yieldToMain() // parsing results.jsonl is the walk's only real work on the main thread
      return []
    }
    if (isEpisode(entries)) return [] // an episode without its experiment
    return entries.filter((e) => e.kind === 'directory' && !e.name.startsWith('.')).map((e) => join(path, e.name))
  }
  // One unreadable folder or broken experiment.json, somewhere deep, should not hide the rest.
  const tryVisit = async (path: string) => {
    const last = kept?.get(path)
    if (last && (await unchanged(src, last).catch(() => false))) {
      found({ ...last, kept: false })
      return []
    }
    return src
      .list(path)
      .then((entries) => visit(path, entries))
      .catch((e: unknown) => {
        if (signal?.aborted) throw e
        console.warn(`Skipped ${path}:`, e)
        return []
      })
  }
  // The folder a link names is reached first, through its parents one at a time and by the walk's own
  // rules (so never into a hidden folder or below an experiment); the folders beside them wait.
  let next = await visit('', top)
  const later: string[] = []
  const steps = first && !isExperiment(top) ? first.split('/') : []
  for (let i = 0; i < steps.length; i++) {
    const step = steps.slice(0, i + 1).join('/')
    if (!next.includes(step)) break
    later.push(...next.filter((p) => p !== step))
    next = await tryVisit(step)
  }
  try {
    await pool([...next, ...later], POOL, tryVisit)
  } finally {
    clearTimeout(timer)
  }
  return out.sort(byFolder)
}

/** The opened folder is one episode: an experiment of one. */
async function readEpisodeFolder(src: Source): Promise<Experiment> {
  const row = await episodeRow(src, '', src.label, src.label)
  const plan = await planOf(src, '').catch(() => null)
  return {
    key: row.experiment,
    name: row.experiment,
    path: '',
    description: '',
    topology: row.topology,
    backend: row.backend,
    control: row.control ?? 'standalone',
    budget: budgetOf(plan?.budget),
    launches: [],
    lastRun: await startedAt(src, ''),
    results: [row],
    leftOut: [],
    episodes: new Map([[row.id, '']]),
    scenarios: new Map(),
  }
}

/**
 * An episode's row from its own folder: its summary.json once it finished (the runner appends the
 * same summary as the row; fields only an older `row` has are kept), else `row`, else a pending row
 * from its plan, so a running scenario is still filed under the org its faults are in. A file cut
 * short or missing falls back to the next source, down to the folder's name.
 */
async function episodeRow(src: Source, dir: string, id: string, experiment: string, row?: Result): Promise<Result> {
  const json = (file: string) =>
    src
      .read(join(dir, file))
      .then(JSON.parse)
      .catch(() => null)
  const summary = await json('summary.json')
  if (summary?.id) return toResult({ ...row?.raw, ...summary })
  if (row) return row
  // plan.json comes first; an episode from before it has its plan in its first event.
  const plan =
    (await json('plan.json')) ?? (await firstEvent(src, join(dir, 'events.jsonl')).catch(() => null))?.data?.plan
  if (!plan?.id) return nameRow(id, experiment)
  return toResult({
    id: plan.id,
    experiment: plan.experiment ?? experiment,
    scenario: plan.scenario?.name,
    treatment: plan.treatment?.name,
    model: plan.model?.name,
    repeat: plan.repeat,
    topology: plan.topology?.name,
    backend: plan.backend?.kind,
    control: plan.backend?.control?.kind,
    completed: false,
    error: 'no result yet',
    faults: plannedFaults(plan),
    ticket_org: plan.scenario?.triggers?.find((t: any) => t.kind === 'ticket')?.to ?? null,
  })
}

/** A pending row from an episode folder's name alone: `<scenario>--<treatment>--<model>--...`. */
function nameRow(id: string, experiment: string): Result {
  const [scenario, treatment, model] = id.split('--')
  return toResult({ id, experiment, scenario, treatment, model, completed: false, error: 'no result yet' })
}

/**
 * The faults a plan will inject, with each one's owner: the org of the devices its target selects
 * (as `Topology.select` in src/nasma/environment/topology.py picks them).
 */
export function plannedFaults(plan: any): Result['faults'] {
  const topo = plan.topology ?? {}
  const nodes = new Map<string, { org?: string; role?: string; kind: string }>([
    ...Object.entries<any>(topo.switches ?? {}).map(([id, s]) => [id, { ...s, kind: 'switch' }] as const),
    ...Object.entries<any>(topo.hosts ?? {}).map(([id, h]) => [id, { ...h, kind: 'host' }] as const),
    ...Object.entries<any>(topo.routers ?? {}).map(([id, r]) => [id, { ...r, kind: 'router' }] as const),
  ])
  return (plan.scenario?.faults ?? []).map((f: any) => {
    const s = f.target ?? {}
    let targets: string[]
    if (s.port) targets = [String(s.port)]
    else if (s.link) {
      // The port of the selector's first node that faces its second, as `Topology.select` gives it.
      const [a, b] = s.link
      const l = (topo.links ?? []).find(
        (l: any) => (l.a?.node === a && l.b?.node === b) || (l.a?.node === b && l.b?.node === a),
      )
      const port = l && (l.a.node === a ? l.a.port : l.b.port)
      targets = [port == null ? a : `${a}:${port}`]
    } else {
      targets = [...nodes]
        .filter(
          ([id, n]) =>
            (s.node == null || id === s.node) &&
            (s.nodes == null || s.nodes.includes(id)) &&
            (s.role == null || n.role === s.role) &&
            (s.org == null || n.org === s.org) &&
            (s.kind == null || n.kind === s.kind),
        )
        .map(([id]) => id)
      if (s.first) targets = targets.slice(0, 1)
    }
    return {
      fault: `${f.kind}@${targets.join(',')}`,
      kind: f.kind,
      class: f.label ?? f.class ?? f.kind,
      owner: nodes.get(targets[0]?.split(':')[0])?.org ?? null,
      targets,
      params: f.params ?? {},
    }
  })
}

/** A plan's faults as configured, for a column head: the resolved owners and targets, the link as written. */
export function faultSpecs(plan: any): FaultSpec[] {
  const specs = plan.scenario?.faults ?? []
  return plannedFaults(plan).map((f, i) => ({
    kind: f.kind ?? null,
    class: f.class,
    owner: f.owner,
    targets: f.targets,
    params: f.params ?? {},
    link: Array.isArray(specs[i]?.target?.link) ? specs[i].target.link.map(String) : null,
    repairable: null,
  }))
}

/** A plan's trigger kinds, in order: `triggers`, or the one `trigger` of plans from before it was a list. */
function triggersOf(sc: any): { kinds: string[]; ticketTo: string | null } {
  const list: any[] = Array.isArray(sc?.triggers) ? sc.triggers : sc?.trigger ? [sc.trigger] : []
  const ticket = list.find((t) => t?.kind === 'ticket')
  return {
    kinds: [...new Set(list.map((t) => String(t?.name ?? t?.kind ?? 'rule')))],
    ticketTo: ticket?.to ?? ticket?.org ?? null,
  }
}

/**
 * The experiment a link names: by key, or, for links made before experiments had keys, by name
 * when only one has it; with none, the first. Names and the first are only trusted once the walk
 * is done (`settled`): until then a second experiment of the same name, or one that sorts first,
 * can still turn up, and the page would jump from one to the other.
 */
export function findExperiment(xs: Experiment[], key: string | undefined, settled: boolean) {
  if (key == null) return settled ? xs[0] : undefined
  const hit = xs.find((e) => e.key === key)
  if (hit || !settled) return hit
  const named = xs.filter((e) => e.name === key || e.key.split('/').pop() === key)
  return named.length === 1 ? named[0] : undefined
}

async function firstEvent(src: Source, path: string): Promise<RawEvent | null> {
  for (const bytes of [1 << 18, 1 << 22]) {
    const text = await src.head(path, bytes)
    const nl = text.indexOf('\n')
    if (nl > 0) return JSON.parse(text.slice(0, nl))
  }
  const all = await src.read(path)
  return JSON.parse(all.split('\n')[0])
}

/** A scenario with nothing read about it but its name. */
export const scenarioOf = (name: string): ScenarioInfo => ({
  name,
  title: name,
  description: '',
  faults: null,
  triggers: [],
  ticketOrg: null,
  orgs: [],
  workloads: [],
})

/** An episode folder's plan: plan.json, else its first event's (episodes from before plan.json). */
async function planOf(src: Source, dir: string): Promise<any> {
  const fromFile = await src
    .read(join(dir, 'plan.json'))
    .then(JSON.parse)
    .catch(() => null)
  return fromFile?.scenario
    ? fromFile
    : (await firstEvent(src, join(dir, 'events.jsonl')).catch(() => null))?.data?.plan
}

/**
 * What each scenario is: its description, its faults as planned, its triggers and its topology's
 * orgs, from the plan of the first of its episodes that has a readable one. A scenario with none
 * keeps its name and nothing else.
 */
export async function loadScenarios(src: Source, exp: Experiment): Promise<Map<string, ScenarioInfo>> {
  const out = new Map<string, ScenarioInfo>()
  const byScenario = new Map<string, Result[]>()
  for (const r of exp.results) {
    if (!byScenario.has(r.scenario)) byScenario.set(r.scenario, [])
    byScenario.get(r.scenario)!.push(r)
  }
  await pool([...byScenario], POOL, async ([name, runs]) => {
    for (const r of runs.filter((r) => exp.episodes.has(r.id)).slice(0, 3)) {
      const plan = await planOf(src, exp.episodes.get(r.id)!).catch(() => null)
      if (!plan?.scenario) continue
      const sc = plan.scenario
      const orgs = Object.keys(plan.topology?.orgs ?? {})
      registerOrgs(orgs)
      const description = String(sc.description ?? '')
      const { kinds, ticketTo } = triggersOf(sc)
      const injected = runs.find((x) => x.faults.length)?.faults ?? []
      const faults = faultSpecs(plan).map((f, i) => ({
        ...f,
        targets: injected[i]?.targets?.length ? injected[i].targets : f.targets,
        owner: injected[i]?.owner ?? f.owner,
        repairable: injected[i]?.repairable ?? null,
      }))
      out.set(name, {
        name,
        description,
        title: sc.title ?? scenarioTitle(description, name),
        faults,
        triggers: kinds,
        // The org the row says the ticket went to (resolved, as `@customer-edge` is not), else the plan's.
        ticketOrg: runs.find((x) => x.ticketOrg)?.ticketOrg ?? (ticketTo?.startsWith('@') ? null : ticketTo),
        orgs,
        workloads: (Array.isArray(sc.workloads) ? sc.workloads : []).map((w: any) => String(w?.kind ?? 'orders')),
      })
      break
    }
    return []
  })
  for (const name of byScenario.keys()) if (!out.has(name)) out.set(name, scenarioOf(name))
  return out
}

/**
 * When each episode started (ms since the epoch), from the `time` of its first event: a short read
 * per episode, only for the experiment on screen, and only for those with a duration, the ones the
 * header's times use. Episodes with no events are left out.
 */
export async function loadTimeline(src: Source, exp: Experiment, signal?: AbortSignal): Promise<Map<string, number>> {
  const rows = exp.results.filter((r) => r.seconds != null && exp.episodes.has(r.id))
  const starts = await startsOf(
    src,
    rows.map((r) => [exp.episodes.get(r.id)!, r]),
    signal,
  )
  return new Map(rows.flatMap((r, i) => (starts[i] == null ? [] : [[r.id, starts[i]]])))
}

export async function loadEpisode(src: Source, exp: Experiment, id: string): Promise<Episode> {
  const path = exp.episodes.get(id)
  if (path == null) throw new Error(`No events for ${id}`)
  const text = await src.read(join(path, 'events.jsonl')).catch((e: Error) => {
    // Each source says a missing file its own way: NotFoundError, `: 404`, `: not found`.
    if (e?.name === 'NotFoundError' || /: (404|not found)$/.test(e?.message ?? ''))
      throw new Error('This episode has no events yet.')
    throw e
  })
  const events = parseLines(text)
  return parseEpisode(events, exp.results.find((r) => r.id === id)?.raw)
}

/** A path to paste elsewhere: absolute when the dev server is serving runs, else from the opened folder's name. */
export function locate(src: Source, exp: Experiment, episode?: string): string {
  const dir = episode ? (exp.episodes.get(episode) ?? episode) : exp.path
  return join(src.root, dir) || src.root
}
