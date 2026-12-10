import { ranges } from './highlight'

/**
 * About `width` characters of `text` around its densest cluster of matched terms (the most
 * distinct terms, then the most hits), cut at word boundaries, with `…` where it was cut.
 */
export function snippet(text: string, terms: readonly string[], width = 150): string {
  if (text.length <= width) return text
  const rs = ranges(text, terms)
  let best = 0
  let score = -1
  for (const r of rs) {
    const inside = rs.filter((o) => o.start >= r.start && o.end <= r.start + width)
    const s = new Set(inside.map((o) => o.term)).size * 100 + inside.length
    if (s > score) [best, score] = [r.start, s]
  }
  // Some words of context before the first hit.
  let start = Math.max(0, best - 30)
  const sp = text.indexOf(' ', start)
  if (start && sp >= 0 && sp < best) start = sp + 1
  let end = Math.min(text.length, start + width)
  if (end < text.length) end = text.lastIndexOf(' ', end) > start ? text.lastIndexOf(' ', end) : end
  return (start ? '…' : '') + text.slice(start, end).trim() + (end < text.length ? '…' : '')
}
