import type { Hit, Rec } from './engine'
import { canon, tokens } from './tokenize'

// BM25 alone puts a long section that says a word often above the row that *is* that word. So a
// record named by the query comes first, then one whose title holds the query, then the score.

const line = (s = '') => tokens(s).map(canon).join(' ')

/** `r`'s title, or a name it goes by, is the query `q` itself (canonicalised). */
export const exact = (r: Rec, q: string) => {
  const p = line(q)
  return !!p && (line(r.title) === p || (r.keys ?? []).some((k) => line(k) === p))
}

/** `hits` re-sorted for query `q` (best first). */
export function rank<T extends Rec>(hits: Hit<T>[], q: string): Hit<T>[] {
  const phrase = line(q)
  if (!phrase) return hits
  const key = (h: Hit<T>) => [+exact(h.rec, q), +line(h.rec.title).includes(phrase), h.score]
  const keys = new Map(hits.map((h) => [h, key(h)]))
  return hits.toSorted((a, b) => {
    const ka = keys.get(a)!
    const kb = keys.get(b)!
    return kb[0] - ka[0] || kb[1] - ka[1] || kb[2] - ka[2]
  })
}

/**
 * Hits grouped by `by` (a docs page) in rank order: a group of `min` or more shows as its best
 * hit with the rest folded under it (`more`, "N matches"), smaller ones as rows of their own.
 */
export function fold<T extends Rec>(hits: Hit<T>[], by: (r: T) => string, min = 3) {
  const groups = new Map<string, Hit<T>[]>()
  for (const h of hits) {
    const g = groups.get(by(h.rec))
    if (g) g.push(h)
    else groups.set(by(h.rec), [h])
  }
  return hits.flatMap((h) => {
    const g = groups.get(by(h.rec))!
    if (g.length < min) return [{ ...h, more: [] }]
    return g[0] === h ? [{ ...h, more: g.slice(1) }] : []
  })
}
