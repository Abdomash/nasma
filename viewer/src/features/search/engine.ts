import MiniSearch, { type Query, type SearchResult } from 'minisearch'
import { rank } from './rank'
import { expand, fuzzy, queryTerms, swaps, tokens } from './tokenize'

/** Something to find: a docs page or section, a reference row, a run, an event. */
export type Rec = {
  id: string
  kind: string
  title: string
  /** Exact names it also goes by: an identifier, a nav label. */
  keys?: string[]
  /** Where it sits, shown after the title: `Configuration › Budget`. */
  crumb?: string
  body?: string
  code?: string
}

export type Hit<T extends Rec = Rec> = {
  rec: T
  score: number
  /** The index terms matched, fuzzy ones included: what to highlight. */
  terms: string[]
  match: SearchResult['match']
}

const FIELDS = ['title', 'keys', 'crumb', 'body', 'code'] as const
const BOOST = { title: 5, keys: 3, crumb: 1.5, body: 1, code: 0.5 }

const FUZZY = 0.35

/**
 * Each query term as itself or a swap of two of its letters (`swaps`), scored as a fuzzy hit. The
 * word being typed always prefix-matches, others from 4 letters; typos are forgiven (`fuzzy`).
 */
const query = (q: string, combineWith: 'AND' | 'OR'): Query => ({
  combineWith,
  queries: queryTerms(q).map((t, i, all) => ({
    combineWith: 'OR',
    queries: [t, ...swaps(t)],
    prefix: (v: string) => v === t && (i === all.length - 1 || t.length >= 4),
    fuzzy: (v: string) => v === t && fuzzy(t),
    boostTerm: (v: string) => (v === t ? 1 : FUZZY),
  })),
})

/**
 * An index over `recs`. `weight` scales a record's score (its kind, its place in the nav). A
 * search wants every term (AND); with no such hit it takes any (OR) and says so (`partial`).
 */
export function createEngine<T extends Rec>(recs: T[], weight?: (r: T) => number) {
  const { ms, engine } = setup(recs, weight)
  ms.addAll(recs)
  return engine
}

/** The same, indexed a chunk at a time between tasks, so a large folder never holds the page up. */
export async function createEngineAsync<T extends Rec>(recs: T[], weight?: (r: T) => number) {
  const { ms, engine } = setup(recs, weight)
  await ms.addAllAsync(recs, { chunkSize: 500 })
  return engine
}

function setup<T extends Rec>(recs: T[], weight: (r: T) => number = () => 1) {
  const byId = new Map(recs.map((r) => [r.id, r]))
  const ms = new MiniSearch<T>({
    fields: [...FIELDS],
    extractField: (d, f) => {
      const v = (d as Record<string, unknown>)[f]
      return Array.isArray(v) ? v.join(' ') : (v as string)
    },
    tokenize: (text) => tokens(text),
    processTerm: (t, field) => expand(t, field === 'keys'),
    searchOptions: {
      tokenize: queryTerms,
      processTerm: (t) => t,
      boost: BOOST,
      weights: { fuzzy: FUZZY, prefix: 0.6 },
      boostDocument: (id) => weight(byId.get(id)!),
    },
  })
  const engine = {
    /**
     * `filter` keeps only the records it accepts. With no words in `q`, every record it accepts
     * comes back (unranked, in the order added): a query of filters alone.
     */
    search(q: string, limit = 100, filter?: (r: T) => boolean): { hits: Hit<T>[]; partial: boolean } {
      const opts = filter ? { filter: (r: { id: string }) => filter(byId.get(r.id)!) } : {}
      const run = (q: Query) =>
        ms
          .search(q, opts)
          .slice(0, limit)
          .map((r) => ({ rec: byId.get(r.id)!, score: r.score, terms: r.terms, match: r.match }))
      if (!queryTerms(q).length) return { hits: filter ? run(MiniSearch.wildcard) : [], partial: false }
      let hits = run(query(q, 'AND'))
      const partial = !hits.length && queryTerms(q).length > 1
      if (partial) hits = run(query(q, 'OR'))
      return { hits: rank(hits, q), partial }
    },
    get: (id: string) => byId.get(id),
    /** A query close to `q` that finds something, for "Did you mean". */
    suggest(q: string): string | undefined {
      // MiniSearch joins every term a document matched ("network networks"); keep one per word.
      const words = queryTerms(q).length
      return ms.autoSuggest(q, { fuzzy: 0.3, prefix: false }).find((s) => s.terms.length === words)?.suggestion
    },
  }
  return { ms, engine }
}

export type Engine<T extends Rec> = ReturnType<typeof createEngine<T>>
