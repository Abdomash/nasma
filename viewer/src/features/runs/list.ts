import { parentOf, type Experiment } from '@/data'

/**
 * The sidebar's list of experiments: grouped by folder, in an order, narrowed by filters. Pure, so
 * the sidebar only draws it.
 */

export type Sort = 'run' | 'name'

/** What the list can be narrowed by: the config's own words. */
export const FACETS = ['models', 'backend', 'control', 'topology'] as const
export type Facet = (typeof FACETS)[number]
/** One value per facet; a facet left out is any. */
export type Filters = Partial<Record<Facet, string>>

/** Model filter values that stand for a kind of model, not one by name. */
export const REAL = '@real'
export const ORACLE = '@oracle'

/** The models an experiment's episodes used, as named; a row with no model names none. */
const modelsOf = (e: Experiment) => [...new Set(e.results.map((r) => r.model).filter(Boolean))]

/** The values an experiment has for a facet. */
function valuesOf(e: Experiment, facet: Facet): string[] {
  if (facet === 'models') return modelsOf(e)
  const v = facet === 'backend' ? e.backend : facet === 'control' ? e.control : e.topology
  return v ? [v] : []
}

export function matches(e: Experiment, filters: Filters): boolean {
  return FACETS.every((f) => {
    const want = filters[f]
    if (!want) return true
    if (f === 'models') {
      const ms = modelsOf(e)
      if (want === REAL) return ms.some((m) => m !== 'oracle')
      if (want === ORACLE) return ms.length > 0 && ms.every((m) => m === 'oracle')
    }
    return valuesOf(e, f).includes(want)
  })
}

export interface FacetValues {
  facet: Facet
  /** Real models and the oracle alone, when they narrow the list (models only). */
  kinds: string[]
  /** The values found, most common first. */
  values: string[]
}

/** The facets worth filtering by in these experiments: those with two values or more. */
export function facetsOf(xs: Experiment[]): FacetValues[] {
  return FACETS.flatMap((facet): FacetValues[] => {
    const n = new Map<string, number>()
    for (const e of xs) for (const v of valuesOf(e, facet)) n.set(v, (n.get(v) ?? 0) + 1)
    if (n.size < 2) return []
    const values = [...n].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).map(([v]) => v)
    if (facet !== 'models') return [{ facet, kinds: [], values }]
    // A kind every experiment (or none) has narrows nothing. The oracle by name is listed only when
    // it says something "oracle only" doesn't: when some experiment mixed it with real models.
    const hits = (v: string) => xs.filter((e) => matches(e, { models: v })).length
    const kinds = [REAL, ORACLE].filter((k) => hits(k) > 0 && hits(k) < xs.length)
    const mixed = !kinds.includes(ORACLE) || n.get('oracle') !== hits(ORACLE)
    return [{ facet, kinds, values: values.filter((v) => v !== 'oracle' || mixed) }]
  })
}

/** The filters that still mean something in these experiments: the rest are dropped. */
export function validFilters(filters: Filters, facets: FacetValues[]): Filters {
  const out: Filters = {}
  for (const { facet, kinds, values } of facets) {
    const v = filters[facet]
    if (v && [...kinds, ...values].includes(v)) out[facet] = v
  }
  return out
}

/** A filter's value in words. */
export const valueWords = (v: string) => (v === REAL ? 'Real models' : v === ORACLE ? 'Oracle only' : v)

/** The models in a few words: `oracle`, the one model's name, or how many, `+ oracle` when mixed with it. */
function modelWords(e: Experiment): string {
  const ms = modelsOf(e)
  const real = ms.filter((m) => m !== 'oracle')
  if (!real.length) return ms.length ? 'oracle' : ''
  const words = real.length === 1 ? real[0] : `${real.length} models`
  return real.length < ms.length ? `${words} + oracle` : words
}

const DAY = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short' })
const DAY_YEAR = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })

/** `26 Nov`, with the year when it is not this one. */
export function dayWords(t: number | null, now = Date.now()): string {
  if (t == null) return 'no date'
  const d = new Date(t)
  return (d.getFullYear() === new Date(now).getFullYear() ? DAY : DAY_YEAR).format(d)
}

/** An experiment's second line: when, where and with what it ran. `standalone` control goes unsaid. */
export function metaWords(e: Experiment, now?: number): string {
  return [dayWords(e.lastRun, now), e.backend, e.control !== 'standalone' && e.control, modelWords(e)]
    .filter(Boolean)
    .join(' · ')
}

export type Unit =
  /** An experiment on its own; `label` names the folder it is alone in. */
  | { kind: 'experiment'; exp: Experiment; label?: string }
  /** A folder of experiments; `exps` are those the filters let through. */
  | { kind: 'folder'; folder: string; exps: Experiment[] }

const unitName = (u: Unit) => (u.kind === 'folder' ? u.folder : (u.label ?? u.exp.name))
const unitRun = (u: Unit) => newestRun(u.kind === 'folder' ? u.exps : [u.exp]) ?? 0

/**
 * The rows of the list. Folders come from all the experiments, so a folder stays a folder however
 * few of its experiments the filters keep; then `keep` decides which experiments show, and a
 * folder with none left goes.
 */
export function buildUnits(xs: Experiment[], sort: Sort, keep: (e: Experiment) => boolean): Unit[] {
  const byFolder = new Map<string, Experiment[]>()
  for (const e of xs) {
    const f = parentOf(e.key)
    byFolder.set(f, [...(byFolder.get(f) ?? []), e])
  }
  const units: Unit[] = []
  for (const [folder, all] of byFolder) {
    const exps = all.filter(keep)
    if (folder && all.length > 1) {
      if (exps.length) units.push({ kind: 'folder', folder, exps })
    } else units.push(...exps.map((exp): Unit => ({ kind: 'experiment', exp, label: folder || undefined })))
  }
  // Newest first, no date last, names breaking ties.
  const order = (a: Unit, b: Unit) =>
    (sort === 'run' && unitRun(b) - unitRun(a)) || unitName(a).localeCompare(unitName(b))
  const one = (exp: Experiment): Unit => ({ kind: 'experiment', exp })
  for (const u of units) if (u.kind === 'folder') u.exps.sort((a, b) => order(one(a), one(b)))
  return units.sort(order)
}

/** The newest run among these experiments, or null when none has a date. */
export function newestRun(exps: Experiment[]): number | null {
  const ts = exps.flatMap((e) => (e.lastRun == null ? [] : [e.lastRun]))
  return ts.length ? Math.max(...ts) : null
}
