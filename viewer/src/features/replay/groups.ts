import { operationTitle } from '@/data/parse'
import type { Episode, Item } from '@/data/types'

/** One line of the events list: an event, or several of the same command made at once. */
export type Entry =
  | { kind: 'one'; item: Item; at: number }
  | { kind: 'group'; key: string; items: Item[]; at: number; title: string; nodes: string[] }

/** For each item, how many model calls its agent had made by then: the attempt it belongs to. */
function attempts(ep: Episode): Map<string, number> {
  const calls = new Map<string, number>()
  const out = new Map<string, number>()
  for (const i of ep.items) {
    if (i.kind === 'turn' && i.actor) calls.set(i.actor, (calls.get(i.actor) ?? 0) + 1)
    else out.set(i.key, calls.get(i.actor ?? '') ?? 0)
  }
  return out
}

/**
 * Which items go together: the same operation by the same agent in one model call (a probe of
 * every device), or by a monitor at the same moment. Anything else stands alone.
 */
function together(i: Item, attempt: number | undefined): string | null {
  if (!i.operation || !i.actor) return null
  if (i.kind === 'action') return `${i.actor}|${i.operation}|${attempt}`
  if (i.kind === 'monitor') return `${i.actor}|${i.operation}|${i.t}`
  return null
}

/**
 * The list's lines: runs of two or more items that go together, next to each other in `items`,
 * become one group. `at` is the index of the line's first item in `items`.
 */
export function groupItems(ep: Episode, items: Item[]): Entry[] {
  const attempt = attempts(ep)
  const out: Entry[] = []
  let i = 0
  while (i < items.length) {
    const k = together(items[i], attempt.get(items[i].key))
    let j = i + 1
    while (k && j < items.length && together(items[j], attempt.get(items[j].key)) === k) j++
    if (j - i < 2) out.push({ kind: 'one', item: items[i], at: i })
    else {
      const run = items.slice(i, j)
      const titles = new Set(run.map((r) => r.title))
      const name = titles.size === 1 ? run[0].title : operationTitle(run[0].operation!, {})
      out.push({
        kind: 'group',
        // Its own key: the first event's row, when unfolded, keeps that one.
        key: `group:${run[0].key}`,
        items: run,
        at: i,
        title: `${run.length}× ${name}`,
        nodes: [...new Set(run.map((r) => r.node).filter((n): n is string => !!n))],
      })
    }
    i = j
  }
  return out
}
