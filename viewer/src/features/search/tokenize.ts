// One tokenizer for indexing, querying and highlighting, so the three cannot drift.
//
// Identifiers stay whole (`fault.injected`, `--repeats`, `quiet_s`) and are canonicalised the same
// way on both sides (lowercase, `_` → `.`, no leading `nasma.`), so `flow_add` finds `flow.add`.
// At index time a token also yields its parts (`fault`, `injected`); a query never splits, so
// `flow.add` doesn't also match every `flow`.

const TOKEN = /--?[a-z0-9][\w.\-/:+#]*|[\p{L}\p{N}][\p{L}\p{N}\p{M}_.\-/:+#]*/giu

// Words too common to search by. Dropped from prose and from parts, never from a whole identifier.
const STOP = new Set(
  'a an and are as at be but by can do does for from has have how i if in into is it its no not of on or so such that the their then there these this to was we were what when which will with you your'.split(
    ' ',
  ),
)
// Unit suffixes, as parts (`quiet_s`, `deadline_s`): every field would match `s`.
const UNITS = new Set(['s', 'ms', 'pct'])

/** Each token of `text` with where it starts, a trailing `.`, `:` or `/` (sentence punctuation) cut. */
export function* scan(text: string): Generator<{ text: string; start: number }> {
  for (const m of text.matchAll(TOKEN)) {
    const t = m[0].replace(/[.:/]+$/, '')
    if (t) yield { text: t, start: m.index }
  }
}

export const tokens = (text: string) => Array.from(scan(text), (t) => t.text)

/** The form a token is indexed and searched by. */
export const canon = (t: string) =>
  t
    .normalize('NFKD')
    .replace(/\p{M}/gu, '')
    .toLowerCase()
    .replace(/_/g, '.')
    .replace(/^nasma\./, '')

/** A token's pieces: split on `. _ - / :` and camel humps (`FaultSpec` → `Fault`, `Spec`). */
export const parts = (raw: string) =>
  raw
    .split(/[._\-/:]+/)
    .flatMap((p) => p.replace(/([\p{Ll}\d])(\p{Lu})|(\p{Lu})(\p{Lu}\p{Ll})/gu, '$1$3 $2$4').split(' '))
    .filter(Boolean)

const word = (t: string) => t.length > 1 && !STOP.has(t)

/**
 * The index terms of one token: itself, a flag without its dashes, and its parts. A one-letter
 * token or short flag (`-s`) is kept only in `keys`, where it names a CLI option.
 */
export function expand(raw: string, keys = false): string[] {
  const whole = canon(raw)
  const out = new Set<string>()
  if (keys || (word(whole) && !/^-\w$/.test(whole))) out.add(whole)
  const bare = whole.replace(/^-+/, '')
  if (bare !== whole && word(bare)) out.add(bare)
  const ps = parts(raw)
  if (ps.length > 1) for (const p of ps.map(canon)) if (word(p) && !UNITS.has(p)) out.add(p)
  return [...out]
}

/**
 * The edits forgiven in a query term: one from 4 letters, two from 8, none in identifiers or
 * numbers, where a near miss is another thing. MiniSearch counts edits as Levenshtein does, a
 * swap of two neighbours as two, so `swaps` makes up for that.
 */
export const fuzzy = (t: string) => (/[.\-/\d]/.test(t) ? false : t.length >= 8 ? 2 : t.length >= 4 ? 1 : false)

/** `t` with two neighbouring letters swapped, each way (`oracel` → `oracle`): one typo each. */
export const swaps = (t: string) =>
  fuzzy(t)
    ? [...new Set(Array.from(t.slice(1), (_, i) => t.slice(0, i) + t[i + 1] + t[i] + t.slice(i + 2)))].filter(
        (v) => v !== t,
      )
    : []

/** A query's terms: whole canonical tokens, stop words dropped (unless that leaves none). */
export function queryTerms(q: string): string[] {
  const all = tokens(q).map(canon)
  const kept = all.filter(word)
  return kept.length ? kept : all
}
