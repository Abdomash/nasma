import { useSyncExternalStore } from 'react'

/**
 * Hash routes, so the site works from any static host or a file:// path. An experiment is named by
 * its key, its folder under the opened one (`pilot/oracle-sim`, written with `%2F`).
 */
export type Route =
  /** `scenario`: the row to open and point at. */
  | { view: 'runs'; exp?: string; scenario?: string }
  /** `t`: the moment to start at; `k`: the event to select (and start at, without `t`). */
  | { view: 'replay'; exp: string; ep: string; t?: number; k?: string }
  /** `anchor`: the heading (or reference row) to scroll to. */
  | { view: 'docs'; page: string; anchor?: string }

// A pasted link may have its hash percent-encoded; a broken escape is kept as is.
const decode = (s: string) => {
  try {
    return decodeURIComponent(s)
  } catch {
    return s
  }
}

const params = (q: Record<string, string | undefined>) => {
  const s = new URLSearchParams(Object.entries(q).filter((e): e is [string, string] => !!e[1])).toString()
  return s ? `?${s}` : ''
}

/**
 * `#/demo` opens the demo the site ships and replays its first episode; a place in it reads
 * `#/demo/x/...` (its runs, `#/demo/`), so a link to it reopens it.
 */
export const isDemo = (href = location.hash) => /^#?\/?demo(\/|$)/.test(href)

/** Whether links name the demo: while it is open. */
let demo = false

/** Make links name the demo, or stop, and say so in the address shown. */
export function linkDemo(on: boolean) {
  if (demo === on) return
  demo = on
  if (current && current.view !== 'docs') history.replaceState(null, '', format(current))
}

export function parse(href = location.hash): Route {
  const hash = href.replace(/^#\/?/, '').replace(/^demo(\/|$)/, '')
  // `#/docs/<page>#<heading>`: a docs page, with the heading to scroll to.
  if (hash === 'docs' || hash.startsWith('docs/') || hash.startsWith('docs#')) {
    const [page, anchor] = hash.slice(4).replace(/^\//, '').split('#').map(decode)
    return { view: 'docs', page: page || 'index', anchor: anchor || undefined }
  }
  const [p, query = ''] = hash.split('?')
  let parts: string[]
  try {
    parts = p.split('/').map(decodeURIComponent)
  } catch {
    return { view: 'runs' } // a hand-edited hash with a broken %-escape
  }
  if (parts[0] !== 'x' || !parts[1]) return { view: 'runs' }
  const q = new URLSearchParams(query)
  // The key's slashes are escaped, but a link with them typed plainly works too.
  const rest = parts.slice(1).filter(Boolean)
  const e = rest.length - 2
  if (e > 0 && rest[e] === 'e' && rest[e + 1]) {
    const t = Number(q.get('t'))
    return {
      view: 'replay',
      exp: rest.slice(0, e).join('/'),
      ep: rest[e + 1],
      t: Number.isFinite(t) && t > 0 ? t : undefined,
      k: q.get('k') || undefined,
    }
  }
  return { view: 'runs', exp: rest.join('/'), scenario: q.get('scenario') || undefined }
}

export const format = (r: Route): string =>
  r.view === 'docs'
    ? `#/docs/${r.page}${r.anchor ? `#${r.anchor}` : ''}`
    : r.view === 'replay'
      ? `#/${demo ? 'demo/' : ''}x/${encodeURIComponent(r.exp)}/e/${encodeURIComponent(r.ep)}${params({
          t: r.t ? String(Math.round(r.t * 1000) / 1000) : undefined,
          k: r.k,
        })}`
      : r.exp
        ? `#/${demo ? 'demo/' : ''}x/${encodeURIComponent(r.exp)}${params({ scenario: r.scenario })}`
        : demo
          ? '#/demo/'
          : '#/'

const listeners = new Set<() => void>()
let current: Route | undefined
const set = (r: Route) => {
  current = r
  listeners.forEach((l) => l())
}

/** The route shown. The first call starts following the hash, so loading this module touches no window. */
function now(): Route {
  if (current) return current
  // The published site has no folder open at first: a visitor lands on the docs. (The dev server
  // opens ../runs, so it starts on the runs page.)
  if (!import.meta.env.DEV && !location.hash.replace(/^#\/?/, '')) history.replaceState(null, '', '#/docs')
  window.addEventListener('hashchange', () => set(parse()))
  // Following a link, or `go`, to the place already shown changes no route (or no hash at all):
  // give it a new identity anyway, so a view that reacts to each visit (the docs scroll to the
  // heading) does so again. Places are compared as routes, so `#/docs` is `#/docs/index`.
  document.addEventListener('click', (e) => {
    const href = e.target instanceof Element ? e.target.closest('a[href^="#"]')?.getAttribute('href') : null
    if (href && shown(parse(href))) set({ ...now() })
  })
  return (current = parse())
}

const shown = (r: Route) => format(r) === format(now())

export function useRoute(): Route {
  return useSyncExternalStore((l) => {
    listeners.add(l)
    return () => listeners.delete(l)
  }, now)
}

/** Show `r` in the address in place of the current entry, so Back skips it. */
export function replace(r: Route) {
  if (shown(r)) return
  history.replaceState(null, '', format(r))
  set(r)
}

export function go(r: Route) {
  if (shown(r)) set({ ...now() })
  else location.hash = format(r)
}
