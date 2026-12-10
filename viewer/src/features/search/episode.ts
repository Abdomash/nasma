import { Clock } from 'lucide-react'
import { format, type Route } from '@/app/route'
import type { Episode, Item as EventItem, ItemKind } from '@/data/types'
import { look } from '@/features/replay/look'
import { usePlayback } from '@/features/replay/playback'
import { fmtClock, fmtT } from '@/lib/utils'
import { createEngine, type Engine, type Rec } from './engine'
import type { Item, Provider } from './model'

// The `:` mode: the open episode's events, searched where they already are (the replay's query
// cache), so nothing is read again. Monitor samples are left out: thousands of probes that say
// the same few things would drown the events people look for.

export type EventRec = Rec & { item: EventItem }

/** What to search an event by: its title, who and where (`keys`), its line and its text. */
const eventRecs = (ep: Episode): EventRec[] =>
  ep.items
    .filter((i) => i.kind !== 'monitor')
    .map((item) => ({
      id: item.key,
      kind: item.kind,
      title: item.title,
      keys: [item.kind, item.actor, item.peer, item.node, item.operation].filter((k): k is string => !!k),
      crumb: item.sub || undefined,
      body: item.detail || undefined,
      item,
    }))

// One index per loaded episode, made on the first search (a few ms for thousands of events) and
// dropped with the episode.
const engines = new WeakMap<Episode, Engine<EventRec>>()

/** The events to offer with nothing typed: the story of the episode, in order. */
const LANDMARKS = new Set<ItemKind>(['fault', 'fault-cleared', 'ticket', 'alert', 'recovered', 'stop'])
const landmarks = (ep: Episode) => ep.items.filter((i) => LANDMARKS.has(i.kind))

/**
 * A time typed to jump to, in seconds: `90`, `90s`, `1:30`, `1:30.5`, `1:02:03`. Undefined when
 * `q` is not one (minutes and seconds past the first part must be under 60).
 */
export function parseTime(q: string): number | undefined {
  const m = /^(\d+(?::\d{1,2})*(?:\.\d+)?)s?$/.exec(q.trim())
  if (!m) return undefined
  const ps = m[1].split(':').map(Number)
  if (ps.length > 3 || ps.slice(1).some((p) => p >= 60)) return undefined
  return ps.reduce((t, p) => t * 60 + p, 0)
}

/**
 * The open episode's events. Picking one seeks to it and selects it, as a click in the events
 * column does (⌘Enter and ⇧Enter still have its `?k=` link). In `:` mode a time (`90`, `1:30`)
 * offers a jump there first. Its events are this episode's alone: never a recent pick.
 */
export function episodeProvider(ep: Episode, route: Extract<Route, { view: 'replay' }>): Provider {
  let engine = engines.get(ep)
  if (!engine) engines.set(ep, (engine = createEngine(eventRecs(ep))))
  const jump = (t: number, key?: string) => () => usePlayback.getState().seekTo(t, key)
  const item = (it: EventItem, terms: string[] = []): Item => ({
    id: `episode:${it.key}`,
    group: 'episode',
    title: it.title,
    crumb: it.sub || undefined,
    body: it.detail,
    terms,
    icon: look(it, ep).icon,
    meta: fmtT(it.t),
    href: format({ view: 'replay', exp: route.exp, ep: route.ep, k: it.key }),
    run: jump(it.t, it.key),
  })
  return {
    id: 'episode',
    label: 'This episode',
    search(text, _, only) {
      const t = only ? parseTime(text) : undefined
      const { hits, partial } = engine.search(text)
      const items = hits.map((h) => item(h.rec.item, h.terms))
      if (t == null) return { items, partial }
      const at = Math.min(t, ep.duration)
      const to: Item = {
        id: 'episode:@time',
        group: 'episode',
        title: `Go to ${fmtClock(at)}`,
        terms: [],
        icon: Clock,
        meta: `of ${fmtClock(ep.duration)}`,
        href: format({ ...route, t: at, k: undefined }),
        run: jump(at),
      }
      return { items: [to, ...items], partial }
    },
    // Scoped, the episode's landmarks in order; unscoped, the fault to jump to.
    empty: (only) =>
      (only
        ? landmarks(ep)
        : landmarks(ep)
            .filter((i) => i.kind === 'fault')
            .slice(0, 1)
      ).map((i) => item(i)),
    suggest: (text) => engine.suggest(text),
  }
}
