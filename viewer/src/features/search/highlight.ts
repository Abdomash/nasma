import { createElement, type ReactNode } from 'react'
import { canon, parts, scan } from './tokenize'

export type Range = { start: number; end: number; term: string }

// Matched terms (MiniSearch's `terms`: the index terms hit, fuzzy ones included) found again in
// shown text by re-tokenising it. A term with a separator (`fault.injected`) marks whole tokens; a
// plain word marks the parts it starts (`injected` in `fault.injected`), so `blakhole` → `blackhole`
// lights up `blackhole` in `blackhole_rule`.
export function ranges(text: string, terms: readonly string[]): Range[] {
  if (!terms.length) return []
  const out: Range[] = []
  const ident = terms.filter((t) => /[.\-/:]/.test(t))
  const words = terms.filter((t) => !ident.includes(t))
  for (const tok of scan(text)) {
    const c = canon(tok.text)
    const whole = ident.find((t) => c.startsWith(t)) ?? words.find((t) => c === t)
    if (whole) {
      out.push({ start: tok.start, end: tok.start + tok.text.length, term: whole })
      continue
    }
    let at = 0
    for (const p of parts(tok.text)) {
      at = tok.text.indexOf(p, at)
      const term = words.find((t) => canon(p).startsWith(t))
      if (term) out.push({ start: tok.start + at, end: tok.start + at + p.length, term })
      at += p.length
    }
  }
  return out
}

/** `text` with the matched terms in `<mark>`s: React nodes, never HTML. */
export function highlight(text: string, terms: readonly string[]): ReactNode[] {
  const out: ReactNode[] = []
  let at = 0
  for (const r of ranges(text, terms)) {
    if (r.start > at) out.push(text.slice(at, r.start))
    out.push(createElement('mark', { key: r.start }, text.slice(r.start, r.end)))
    at = r.end
  }
  if (at < text.length) out.push(text.slice(at))
  return out
}
