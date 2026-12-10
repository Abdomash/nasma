import nav from '../../../../docs/nav.yml?raw'

/**
 * The docs are the repository's own `docs/*.md`, bundled at build time, with the
 * page order read from `docs/nav.yml`. A page's id is its path without `.md`.
 */
const files = import.meta.glob<string>('../../../../docs/**/*.md', { query: '?raw', import: 'default', eager: true })
const assets = import.meta.glob<string>('../../../../docs/**/*.svg', { query: '?url', import: 'default', eager: true })
const strip = (k: string) => k.replace('../../../../docs/', '')

export const pages: Record<string, string> = Object.fromEntries(
  Object.entries(files).map(([k, v]) => [strip(k).replace(/\.md$/, ''), v]),
)
const urls: Record<string, string> = Object.fromEntries(Object.entries(assets).map(([k, v]) => [strip(k), v]))

export const HOME = 'index'

export const titleOf = (id: string) => /^# (.+)$/m.exec(pages[id] ?? '')?.[1] ?? id

type Section = { title?: string; pages: { id: string; title: string }[] }

/** The `nav:` block of docs/nav.yml: `- Title: page.md`, `- Section:` with nested pages, or a bare `- page.md`. */
export const sections: Section[] = (() => {
  const out: Section[] = []
  const block = /^nav:\n((?:[ \t]+.*\n?)+)/m.exec(nav)?.[1] ?? ''
  for (const line of block.split('\n')) {
    const m = /^(\s*)- (?:([^:]+):\s*)?(\S+\.md)?\s*$/.exec(line)
    if (!m) continue
    const [, indent, title, file] = m
    const top = indent.length <= 2
    if (top && !file) out.push({ title, pages: [] })
    else if (file) {
      const id = file.replace(/\.md$/, '')
      if (top && (!out.length || out.at(-1)!.title)) out.push({ pages: [] })
      out.at(-1)!.pages.push({ id, title: title ?? titleOf(id) })
    }
  }
  return out
})()

/** Resolve `href` written in page `from` to a docs route (with `#anchor`), an asset URL, or leave it as is. */
export function resolve(from: string, href: string): string {
  // A route of the app (`#/demo`) is left as is; a link to a heading on the same page stays in the docs route.
  if (href.startsWith('#/')) return href
  if (href.startsWith('https://nasma.abdomash.com/#/')) return href.slice(href.indexOf('#'))
  if (href.startsWith('#')) return `#/docs/${from}${href}`
  if (/^([a-z]+:|\/)/i.test(href)) return href
  const [path, frag] = href.split('#')
  const parts = from.split('/').slice(0, -1)
  for (const p of path.split('/')) {
    if (p === '..') parts.pop()
    else if (p && p !== '.') parts.push(p)
  }
  const target = parts.join('/')
  if (target.endsWith('.md')) return `#/docs/${target.slice(0, -3)}${frag ? `#${frag}` : ''}`
  return (urls[target] ?? href) + (frag ? `#${frag}` : '')
}
