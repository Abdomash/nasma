import { canon } from './tokenize'

// The facet grammar of the palette's runs: `key:value` narrows by a field,
// `-key:value` leaves those out, and every other word is searched for. A facet token is a chip
// once it is followed by a space (or accepted with Tab); the token still being typed is `open`,
// and asks for its values instead.

export const FACETS = ['status', 'model', 'treatment', 'fault', 'org', 'exp', 'scenario', 'kind'] as const
export type Facet = (typeof FACETS)[number]
export type Filter = { key: Facet; value: string; neg: boolean }

const CHIP = /^(-?)([a-z]+):(\S*)$/

type Parsed = {
  filters: Filter[]
  /** The words to search for. */
  text: string
  /** What the box shows: the query without its chips, as typed. */
  rest: string
  /** The facet token being typed (`model:hai`, no space after it yet). */
  open?: Filter
}

/** `keys`: the facets the providers searched have; any other `key:` is a word (`kind:` in the docs). */
export function parseQuery(q: string, keys: readonly Facet[] = FACETS): Parsed {
  const isFacet = (k: string): k is Facet => (keys as readonly string[]).includes(k)
  const filters: Filter[] = []
  const words: string[] = []
  let rest = ''
  let at = 0
  let open: Filter | undefined
  for (const m of q.matchAll(/\S+/g)) {
    const end = m.index + m[0].length
    const last = end === q.length
    const c = CHIP.exec(m[0])
    if (c && isFacet(c[2]) && last) open = { key: c[2], value: c[3], neg: !!c[1] }
    else if (c && isFacet(c[2]) && !c[3])
      continue // `status: failed`: stays in the box, filters nothing
    else if (c && isFacet(c[2])) {
      filters.push({ key: c[2], value: c[3], neg: !!c[1] })
      // A chip and the space after it leave the box.
      rest += q.slice(at, m.index)
      at = end + (/\s/.test(q[end]) ? 1 : 0)
      continue
    } else words.push(m[0])
  }
  rest = (rest + q.slice(at)).replace(/^\s+/, '')
  return { filters, text: words.join(' '), rest, open }
}

export const fmtFilter = (f: Filter) => `${f.neg ? '-' : ''}${f.key}:${f.value}`

/** The query again from its chips and the box's text. A space ends each chip, so it stays one. */
export const joinQuery = (filters: Filter[], rest: string) => filters.map((f) => `${fmtFilter(f)} `).join('') + rest

// The edits a filter's value forgives: one from 3 letters, two from 8.
const tolerance = (n: number) => (n >= 8 ? 2 : n >= 3 ? 1 : 0)

/** Edit distance, a swap of two neighbours counting as one edit (`oracel` → `oracle`). */
function distance(a: string, b: string): number {
  const d = Array.from({ length: a.length + 1 }, (_, i) => [i, ...Array.from(b, (_, j) => (i ? 0 : j + 1))])
  for (let i = 1; i <= a.length; i++)
    for (let j = 1; j <= b.length; j++) {
      d[i][j] = Math.min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1))
      if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1])
        d[i][j] = Math.min(d[i][j], d[i - 2][j - 2] + 1)
    }
  return d[a.length][b.length]
}

/**
 * How well `typed` names each of `values` it names at all: 3 the same, 2 its start (or a folder's
 * in a path: `nov-mobile` → `nov-study/nov-mobile-ticket`), 1 a typo or two from it or from a
 * start of it (`haku` → `haiku-5.5`).
 */
function grades(values: Iterable<string>, typed: string): Map<string, number> {
  const t = canon(typed)
  const tol = tolerance(t.length)
  const near = (p: string) => {
    for (let n = t.length - tol; n <= t.length + tol; n++) if (n > 0 && distance(p.slice(0, n), t) <= tol) return true
    return false
  }
  const out = new Map<string, number>()
  for (const v of values) {
    const segs = canon(v).split('/')
    const paths = segs.map((_, i) => segs.slice(i).join('/'))
    const g = paths[0] === t ? 3 : paths.some((p) => p.startsWith(t)) ? 2 : paths.some(near) ? 1 : 0
    if (g) out.set(v, g)
  }
  return out
}

/** The values a typed one stands for: the one it names exactly, else all it starts, else its near misses. */
export function resolve(values: Iterable<string>, typed: string): Set<string> {
  const vs = [...values]
  const g = grades(vs, typed)
  const best = Math.max(0, ...g.values())
  return new Set(vs.filter((v) => g.get(v) === best))
}

/** Values to offer while `typed` is being written, best first; ties by how many records have them. */
export function completions(counts: Map<string, number>, typed: string): { value: string; n: number }[] {
  const g = grades(counts.keys(), typed)
  return [...counts]
    .filter(([v]) => g.has(v))
    .sort(([a, n], [b, m]) => g.get(b)! - g.get(a)! || m - n || a.localeCompare(b))
    .map(([value, n]) => ({ value, n }))
}

/** A record's facets: each key to the values it has. */
export type Facets = Partial<Record<Facet, string[]>>

/**
 * One predicate for every filter, values resolved against `all` (each facet's distinct values).
 * A value that names nothing matches nothing (and, negated, leaves everything).
 */
export function matcher(filters: Filter[], all: (key: Facet) => Iterable<string>) {
  const sets = filters.map((f) => ({ ...f, set: resolve(all(f.key), f.value) }))
  return (fs: Facets) => sets.every((f) => (fs[f.key] ?? []).some((v) => f.set.has(v)) !== f.neg)
}
