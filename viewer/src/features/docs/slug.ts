import { Lexer, Parser, walkTokens, type Token, type Tokens } from 'marked'

// The anchors a page gets, given once, here: the page renders them and the search records point at
// them. Apart from render.ts, so the records don't pull in highlight.js.

/** The text of a bit of rendered inline HTML. */
export const textOf = (html: string) =>
  html
    .replace(/<[^>]+>/g, '')
    .replace(/&(amp|lt|gt|quot|#39);/g, (_, e: string) => ({ amp: '&', lt: '<', gt: '>', quot: '"', '#39': "'" })[e]!)

/**
 * A heading's anchor: Python-Markdown's slugify on the heading's rendered text, as the old MkDocs
 * site made them, so links written for it (and GitHub's, for most headings) keep working.
 */
export const slug = (html: string) =>
  textOf(html)
    .normalize('NFKD')
    .replace(/[^\w\s-]/g, '')
    .trim()
    .toLowerCase()
    .replace(/[-\s]+/g, '-')

/** A reference table row's anchor, from the identifier in its first cell: `row-fault.injected`. */
export const rowSlug = (text: string) =>
  'row-' +
  text
    .toLowerCase()
    .replace(/[^\w.-]+/g, '-')
    .replace(/^[-.]+|[-.]+$/g, '')

/** Unique anchors for one page, numbered `example`, `example_1`, … as the old site did. */
export function slugger(fn: (s: string) => string = slug) {
  const seen = new Set<string>()
  return (s: string) => {
    let id = fn(s)
    while (seen.has(id) || !id) {
      const m = /^(.*)_(\d+)$/.exec(id)
      id = m ? `${m[1]}_${Number(m[2]) + 1}` : `${id}_1`
    }
    seen.add(id)
    return id
  }
}

/** The generated reference tables put `|` inside code in a cell, which Python-Markdown allows
 * and GFM reads as a new column: escape it there. */
export const escapeTablePipes = (md: string) =>
  md.replace(/^\|.*$/gm, (row) => row.replace(/`[^`]*`/g, (c) => c.replace(/(?<!\\)\|/g, '\\|')))

export type Heading = Tokens.Heading & { id: string; label: string }
export type Table = Tokens.Table & { ids: (string | undefined)[] }

/** A table row's identifier: its first cell, when that is code alone (a reference row). */
export const ident = (c?: Tokens.TableCell) =>
  c?.tokens.length === 1 && c.tokens[0].type === 'codespan' ? c.tokens[0].text : ''

/**
 * A page's Markdown as tokens, with its anchors: each heading's `id` (and its text, `label`), and
 * each table's row `ids` (a reference row's, else undefined), numbered in document order.
 */
export function lex(md: string): Token[] {
  const toks = Lexer.lex(escapeTablePipes(md))
  const heads = slugger()
  const rows = slugger(rowSlug)
  walkTokens(toks, (t) => {
    if (t.type === 'heading') {
      const html = Parser.parseInline(t.tokens ?? [])
      Object.assign(t, { id: heads(html), label: textOf(html) })
    } else if (t.type === 'table')
      (t as Table).ids = (t as Tokens.Table).rows.map((r) => (ident(r[0]) ? rows(ident(r[0])) : undefined))
  })
  return toks
}
