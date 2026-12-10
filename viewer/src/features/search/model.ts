import { FileText, FlaskConical, Hash, ListTree, SquareCode } from 'lucide-react'
import type { ComponentType } from 'react'
import { format } from '@/app/route'
import type { DocRec } from '@/features/docs/records'
import type { Status } from '@/lib/status'
import { read, write } from '@/lib/storage'
import { fmtSeconds } from '@/lib/utils'
import type { Engine, Hit, Rec } from './engine'
import { FACETS, fmtFilter, parseQuery, type Facet, type Filter } from './query'
import { exact, fold } from './rank'
import type { RunRec, RunsIndex } from './runs'
import type { Mode } from './store'

// The palette's logic, apart from React: modes, groups and their order, the rows the keyboard
// walks, recent picks. Each kind of thing found is a provider; a mode is the provider it asks.

type View = 'runs' | 'replay' | 'docs'

/** With nothing typed, the docs offer the pages people come back to (docs page ids). */
export const DOC_PICKS = ['reference/cli', 'reference/configuration', 'reference/events', 'guides/writing-scenarios']
/** A provider (`episode` comes with the `:` mode), or `filters`: facet values to complete. */
type GroupId = 'episode' | 'runs' | 'docs' | 'filters'

export type Item = {
  /** Unique across providers: `<group>:<id>`, also what recent picks store. */
  id: string
  group: GroupId
  title: string
  crumb?: string
  body?: string
  /** Index terms matched, to highlight. */
  terms: string[]
  icon?: ComponentType<{ size?: number }>
  /** Shown in a monospace face: an identifier. */
  mono?: boolean
  /** Where it leads (a hash route), for Enter, ⌘Enter (new tab) and ⇧Enter (copy link). */
  href?: string
  run?(): void
  /** Its title or a name it goes by is the query itself: a candidate for Top hit. */
  exact?: boolean
  /** Other matches on the same docs page, folded under it. */
  children?: Item[]
  /** An episode's status, shown as its mark in place of the icon. */
  status?: Status
  /** A few words on the right: time to recover and cost, a count. */
  meta?: string
  /** A completion: picking it (or Tab) makes this the query, and the palette stays open. */
  complete?: string
}

export type Provider = {
  id: GroupId
  label: string
  /** The words of a query, and its facet filters (only those in `facets` are ever passed). */
  search(text: string, filters: Filter[], only: boolean): { items: Item[]; partial: boolean }
  /** Facets it can filter by; a query with any other leaves it out. */
  facets?: readonly Facet[]
  /** Values of `key` to complete `typed` with, with how many have each, under `filters`. */
  values?(key: Facet, typed: string, filters: Filter[]): { value: string; n: number }[]
  /** With nothing typed: what to suggest (`only`: this provider's mode alone is shown). */
  empty(only: boolean): Item[]
  /** An item by id, for recent picks; without it, its items are never one. */
  get?(id: string): Item | undefined
  /** A query close to `text` that finds something. */
  suggest?(text: string): string | undefined
}

/**
 * A provider over an index's records: `show` is how one looks; ids, matched terms and the Top-hit
 * flag are filled in here, and a hit's `more` (other matches on its page) become its children.
 */
export function recordsProvider<T extends Rec>(
  id: GroupId,
  label: string,
  o: Pick<Provider, 'facets' | 'values' | 'suggest'> & {
    show(r: T, terms: string[]): Omit<Item, 'id' | 'group' | 'terms'>
    search(text: string, filters: Filter[]): { hits: (Hit<T> & { more?: Hit<T>[] })[]; partial: boolean } | undefined
    empty(only: boolean): T[]
    get(id: string): T | undefined
  },
): Provider {
  const item = (r: T, terms: string[] = [], q = ''): Item => ({
    ...o.show(r, terms),
    id: `${id}:${r.id}`,
    group: id,
    terms,
    exact: !!q && exact(r, q),
  })
  return {
    id,
    label,
    facets: o.facets,
    values: o.values,
    suggest: o.suggest,
    search(text, filters) {
      const { hits, partial } = o.search(text, filters) ?? { hits: [], partial: false }
      const items = hits.map((h) => ({
        ...item(h.rec, h.terms, text),
        children: h.more?.length ? h.more.map((m) => item(m.rec, m.terms)) : undefined,
      }))
      return { items, partial }
    },
    empty: (only) => o.empty(only).map((r) => item(r)),
    get: (key) => {
      const r = o.get(key.slice(id.length + 1))
      return r && item(r)
    },
  }
}

const DOC_ICON = { page: FileText, section: Hash, symbol: SquareCode }

export const docsProvider = (docs?: { engine: Engine<DocRec>; recs: DocRec[] }) =>
  recordsProvider<DocRec>('docs', 'Docs', {
    show: (r) => ({
      title: r.title,
      crumb: r.crumb,
      body: r.body,
      icon: DOC_ICON[r.kind],
      mono: r.kind === 'symbol',
      href: format({ view: 'docs', page: r.page, anchor: r.anchor }),
    }),
    // A page with 3 or more hits is one row, "N matches", its others folded under it.
    search: (text) => {
      const found = docs?.engine.search(text)
      return found && { ...found, hits: fold(found.hits, (r) => r.page) }
    },
    // Scoped to the docs, every page in nav order; else a few references.
    empty: (only) => docs?.recs.filter((r) => r.kind === 'page' && (only || DOC_PICKS.includes(r.page))) ?? [],
    get: (id) => docs?.engine.get(id),
    suggest: (text) => docs?.engine.suggest(text),
  })

const RUN_ICON = { experiment: FlaskConical, scenario: ListTree, episode: undefined }

/** An episode's time to recover and cost, as on the runs page. */
const runMeta = (r: RunRec) =>
  [r.ttr != null && fmtSeconds(r.ttr), r.cost && `$${r.cost.toFixed(2)}`].filter(Boolean).join(' · ') || undefined

export const runsProvider = (index: RunsIndex | undefined) =>
  recordsProvider<RunRec>('runs', 'Runs', {
    facets: FACETS,
    show: (r) => ({
      title: r.title,
      crumb: r.crumb,
      body: r.body,
      icon: RUN_ICON[r.kind],
      status: r.status,
      meta: runMeta(r),
      href: format(r.to),
    }),
    search: (text, filters) => index?.search(text, filters),
    // Scoped to the runs, the experiments (and the filters, from `collect`).
    empty: (only) => (only && index ? index.experiments() : []),
    get: (id) => index?.get(id),
    values: (key, typed, filters) => index?.complete(key, typed, filters) ?? [],
  })

export const MODES: { id: Exclude<Mode, 'all'>; prefix: string; label: string }[] = [
  { id: 'docs', prefix: '#', label: 'Docs' },
  { id: 'runs', prefix: '@', label: 'Runs' },
  { id: 'episode', prefix: ':', label: 'This episode' },
]

/** The modes this view has: `:` (this episode) only on the replay. */
export const modesOf = (view?: View) => MODES.filter((m) => m.id !== 'episode' || view === 'replay')

/** The groups in the order this view wants them: what it is about first. */
const ORDER: Record<View, GroupId[]> = {
  replay: ['episode', 'runs', 'docs'],
  runs: ['runs', 'docs'],
  docs: ['docs', 'runs'],
}

/** Typed into the box: a mode prefix as the first character of an unscoped query scopes it. */
export function scope(mode: Mode, value: string, view?: View): { mode: Mode; q: string } {
  const m = mode === 'all' && modesOf(view).find((m) => value.startsWith(m.prefix))
  return m ? { mode: m.id, q: value.slice(1) } : { mode, q: value }
}

/** Tab's next mode: all, then each in turn, then all again (`dir` -1 goes back). */
export function nextMode(mode: Mode, dir: 1 | -1, view?: View): Mode {
  const all: Mode[] = ['all', ...modesOf(view).map((m) => m.id)]
  return all[(all.indexOf(mode) + dir + all.length) % all.length]
}

/** `aux`: recent picks and completions, not results. */
export type Group = { id: string; label: string; items: Item[]; aux?: true }

const PER_GROUP = 6
const MAX = 50

/** Up to 50 values to complete the facet being typed. */
const MAX_VALUES = 50

/** The facets of the providers a query asks: only these `key:` tokens are filters. */
const facetsOf = (ps: Provider[]): Facet[] => [...new Set(ps.flatMap((p) => p.facets ?? []))]

/**
 * The values to complete a facet being typed (`key:val`, no space yet) with, best match first,
 * from the providers that have it. Picking one rewrites that token.
 */
function completions(ps: Provider[], q: string, filters: Filter[], open: Filter): Item[] {
  const head = q.slice(0, q.length - fmtFilter(open).length)
  const seen = new Map<string, number>()
  for (const p of ps)
    if (p.facets?.includes(open.key))
      for (const v of p.values!(open.key, open.value, filters)) seen.set(v.value, (seen.get(v.value) ?? 0) + v.n)
  return [...seen].slice(0, MAX_VALUES).map(([value, n]) => ({
    id: `filters:${open.key}:${value}`,
    group: 'filters',
    title: fmtFilter({ ...open, value }),
    terms: [],
    mono: true,
    meta: String(n),
    complete: `${head}${fmtFilter({ ...open, value })} `,
  }))
}

/**
 * The groups for a query. Unscoped, every provider in the view's order, and a group whose best
 * item is the query itself gives it up as Top hit. With nothing typed: recent picks, then each
 * provider's suggestions. `partial`: no item has every word, so items with some are shown.
 * Facet filters (`status:failed`) leave out the providers without those facets; while a facet's
 * value is being typed, its values are all that is shown. `parsed`: the query's chips and box.
 */
export function collect(providers: Provider[], view: View, mode: Mode, q: string, recent: string[] = []) {
  const ids: GroupId[] = mode === 'all' ? ORDER[view] : [mode]
  const ps = ids.map((id) => providers.find((p) => p.id === id)).filter((p): p is Provider => !!p)
  const only = mode !== 'all'
  const parsed = parseQuery(q, facetsOf(ps))
  const { filters, text, open } = parsed
  if (open) {
    const items = completions(ps, q, filters, open)
    const groups: Group[] = items.length ? [{ id: 'filters', label: 'Filters', items, aux: true }] : []
    return { groups, partial: false, suggestion: undefined, parsed }
  }
  if (!text.trim() && !filters.length) {
    const recents = only
      ? []
      : recent.flatMap((id) => ps.find((p) => id.startsWith(`${p.id}:`))?.get?.(id) ?? []).slice(0, 5)
    const seen = new Set(recents.map((i) => i.id))
    const groups: Group[] = [
      { id: 'recent', label: 'Recent', items: recents, aux: true },
      ...ps.map((p) => ({ id: p.id, label: p.label, items: p.empty(only).filter((i) => !seen.has(i.id)) })),
    ]
    return { groups: groups.filter((g) => g.items.length), partial: false, suggestion: undefined, parsed }
  }
  const found = ps
    .filter((p) => filters.every((f) => p.facets?.includes(f.key)))
    .map((p) => ({ p, ...p.search(text, filters, only) }))
  // Only when every group that found something had to settle for some words.
  const partial = found.some((f) => f.items.length) && found.every((f) => !f.items.length || f.partial)
  const groups: Group[] = found.map(({ p, items }) => ({ id: p.id, label: p.label, items: [...items] }))
  const top = !only && groups.find((g) => g.items[0]?.exact)
  if (top) groups.unshift({ id: 'top', label: 'Top hit', items: [top.items.shift()!] })
  const total = groups.reduce((n, g) => n + g.items.length, 0)
  const suggestion = total
    ? undefined
    : ps.map((p) => p.suggest?.(text)).find((s) => s && s.toLowerCase() !== text.trim().toLowerCase())
  return {
    groups: groups.filter((g) => g.items.length),
    partial,
    suggestion,
    parsed,
  }
}

export type Row =
  | { type: 'item'; id: string; item: Item; child?: boolean; more?: number }
  | { type: 'more'; id: string; group: string; n: number }

/**
 * Each group's rows: its first 6 items (all of them when it is the only group, up to 50, or when
 * `expanded`), then "Show all N"; an `unfolded` item's children follow it.
 */
export function rows(groups: Group[], expanded?: string, unfolded?: string): { group: Group; rows: Row[] }[] {
  const many = groups.filter((g) => !g.aux && g.id !== 'top').length > 1
  return groups.map((g) => {
    const cap = !many || g.id === expanded ? MAX : PER_GROUP
    const rows = g.items.slice(0, cap).flatMap((item): Row[] => {
      const row: Row = { type: 'item', id: `${g.id}/${item.id}`, item, more: item.children?.length ?? 0 }
      if (!row.more || unfolded !== item.id) return [row]
      return [row, ...item.children!.map((c): Row => ({ type: 'item', id: `${g.id}/${c.id}>`, item: c, child: true }))]
    })
    if (g.items.length > cap && cap === PER_GROUP)
      rows.push({ type: 'more', id: `more-${g.id}`, group: g.id, n: g.items.length })
    return { group: g, rows }
  })
}

const RECENT = 'nasma-palette-recent'

export function readRecent(): string[] {
  try {
    const v: unknown = JSON.parse(read(RECENT) ?? '[]')
    return Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : []
  } catch {
    return []
  }
}

/** Remember a pick, most recent first, eight at most. */
export const pushRecent = (id: string) =>
  write(RECENT, JSON.stringify([id, ...readRecent().filter((x) => x !== id)].slice(0, 8)))
