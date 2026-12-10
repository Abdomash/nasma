import { ChevronDown, ChevronRight, ChevronUp } from 'lucide-react'
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { OrgMark } from '@/components/OrgMark'
import type { Episode, Item } from '@/data/types'
import { agentOrg } from '@/lib/orgs'
import { cn, fmtClock, fmtT } from '@/lib/utils'
import { groupItems } from './groups'
import { look } from './look'
import { shortName } from './pick'

/** An agent's name with its org's marker. */
function Who({ id, ep }: { id: string | null | undefined; ep: Episode }) {
  if (!id) return null
  return (
    <span className="inline-flex items-center gap-1">
      <OrgMark org={agentOrg(ep.agents, id)} />
      <span title={id}>{shortName(id)}</span>
    </span>
  )
}

export function Sub({ it, ep }: { it: Item; ep: Episode }) {
  if (it.kind === 'message')
    return (
      <>
        <Who id={it.actor} ep={ep} /> → <Who id={it.peer} ep={ep} />
      </>
    )
  if (it.kind === 'action' || it.kind === 'turn')
    return (
      <>
        <Who id={it.actor} ep={ep} />
        {it.node && it.kind === 'action' ? ` · ${it.node}` : it.kind === 'turn' ? ` · ${it.sub}` : ''}
      </>
    )
  if (it.kind === 'ticket' || it.kind === 'alert') return it.actor ? <Who id={it.actor} ep={ep} /> : <>{it.sub}</>
  return <>{it.sub}</>
}

/**
 * The round event icon: shape says what happened, colour says who. Filled once it has happened,
 * hollow while it is still to come.
 */
export function EventDot({ it, ep, past = true }: { it: Item; ep: Episode; past?: boolean }) {
  const { icon: Icon, color } = look(it, ep)
  return (
    <span
      className="relative z-10 grid size-8 flex-none place-items-center rounded-full border-2"
      style={
        past
          ? { background: color, borderColor: color, color: 'var(--on-hue)' }
          : { background: 'var(--panel)', borderColor: color, color }
      }
    >
      <Icon size={16} />
    </span>
  )
}

/** The rule at the current time, between what has happened and what is to come. */
function NowRule({ now }: { now: number }) {
  return (
    <div
      data-now
      className="flex items-center gap-2 py-1 pr-1 pl-2 text-xs font-semibold"
      aria-label={`now, ${fmtClock(now)}`}
    >
      <span className="h-0.5 flex-1 bg-fg" />
      now {fmtClock(now)}
    </div>
  )
}

/** One row: the dot, what and who, the time, and a button on the right (details, or unfold a group). */
function Row({
  dot,
  title,
  sub,
  t,
  sel,
  bold,
  onPick,
  side,
  rowKey,
}: {
  dot: ReactNode
  title: ReactNode
  sub: ReactNode
  t: number
  sel: boolean
  bold?: boolean
  onPick(): void
  side: ReactNode
  rowKey: string
}) {
  return (
    <div
      data-k={rowKey}
      className={cn(
        'relative grid grid-cols-[1fr_24px] items-center gap-x-1 rounded-md pr-1',
        sel ? 'bg-hover' : 'hover:bg-hover',
      )}
    >
      {/* Selection: a solid Ink bar on the leading edge, so the row's colours stay on the panel. */}
      {sel && <span className="absolute inset-y-1 left-0 w-1 rounded-full bg-fg" />}
      <button
        aria-current={sel ? 'true' : undefined}
        onClick={onPick}
        className="grid min-w-0 grid-cols-[32px_1fr_auto] items-center gap-x-3 rounded-md py-2 pl-3 text-left -outline-offset-2"
      >
        {dot}
        <span className="min-w-0">
          <span className={cn('block truncate', (sel || bold) && 'font-semibold')}>{title}</span>
          <span className="block truncate text-dim">{sub}</span>
        </span>
        <span className="text-xs text-dim">{fmtT(t)}</span>
      </button>
      {side}
    </div>
  )
}

const sideButton = 'grid size-6 place-items-center rounded-sm text-dim hover:bg-hover hover:text-fg'

/**
 * The episode as a vertical line of events. Click a row to go to that moment; › opens its details.
 * Several of the same command made at once (a probe of every device) are one row, `6× HTTP probe`,
 * that unfolds into the single events.
 */
export function EventList({
  ep,
  items,
  current,
  now,
  selected,
  onPick,
  onOpen,
}: {
  ep: Episode
  items: Item[]
  current: number
  now: number
  selected: string | null
  onPick(it: Item): void
  onOpen(it: Item): void
}) {
  const box = useRef<HTMLDivElement>(null)
  const entries = useMemo(() => groupItems(ep, items), [ep, items])
  const [unfolded, setUnfolded] = useState<Set<string>>(() => new Set())
  const flip = (key: string) =>
    setUnfolded((u) => {
      const next = new Set(u)
      if (!next.delete(key)) next.add(key)
      return next
    })
  const focusKey = selected ?? items[current]?.key
  // A folded group stands for each of its events: selecting one highlights and scrolls to the group.
  const shownAs = (key: string | undefined) => {
    for (const e of entries)
      if (e.kind === 'group' && !unfolded.has(e.key) && e.items.some((i) => i.key === key)) return e.key
    return key
  }
  const focusRow = shownAs(focusKey)
  useEffect(() => {
    const el = box.current?.querySelector<HTMLElement>(focusRow ? `[data-k="${CSS.escape(focusRow)}"]` : '[data-now]')
    el?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
  }, [focusRow])

  const details = (it: Item) => (
    <button aria-label={`Details of ${it.title}`} onClick={() => onOpen(it)} className={sideButton}>
      <ChevronRight size={16} />
    </button>
  )

  return (
    <div ref={box} className="flex-1 overflow-auto px-2 pb-2" role="list" aria-label="Events">
      {current < 0 && <NowRule now={now} />}
      {entries.map((e, n) => {
        // The line joining the dots: from the first row's centre to the last row's centre.
        const line = (
          <span
            className="absolute left-[27px] w-0.5 bg-line"
            style={n === entries.length - 1 ? { top: 0, height: 28 } : { top: n === 0 ? 28 : 0, bottom: 0 }}
          />
        )
        if (e.kind === 'one') {
          const it = e.item
          return (
            <div key={it.key} role="listitem" className="relative">
              {entries.length > 1 && line}
              <Row
                rowKey={it.key}
                dot={<EventDot it={it} ep={ep} past={e.at <= current} />}
                title={it.title}
                sub={<Sub it={it} ep={ep} />}
                t={it.t}
                sel={it.key === focusRow}
                onPick={() => onPick(it)}
                side={details(it)}
              />
              {e.at === current && <NowRule now={now} />}
            </div>
          )
        }
        const open = unfolded.has(e.key)
        const last = e.at + e.items.length - 1
        const first = e.items[0]
        // A denial inside a folded group still shows: the row takes its look, and says how many.
        const denied = e.items.filter((i) => i.denied)
        const face = denied[0] ?? first
        return (
          <div key={e.key} role="listitem" className="relative">
            {entries.length > 1 && line}
            <Row
              rowKey={e.key}
              dot={<EventDot it={face} ep={ep} past={e.at <= current} />}
              title={e.title}
              bold
              sub={
                <>
                  <Sub it={{ ...first, node: null }} ep={ep} />
                  {denied.length > 0 && ` · ${denied.length} denied`}
                  {e.nodes.length > 0 && ` · ${e.nodes.join(', ')}`}
                </>
              }
              t={first.t}
              sel={e.key === focusRow}
              onPick={() => onPick(first)}
              side={
                <button
                  aria-label={`${open ? 'Fold' : 'Unfold'} ${e.title}`}
                  aria-expanded={open}
                  onClick={() => flip(e.key)}
                  className={sideButton}
                >
                  {open ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
                </button>
              }
            />
            {open ? (
              <div role="list" aria-label={e.title} className="ml-12 border-l border-line pl-1">
                {e.items.map((it, k) => (
                  <div key={it.key} role="listitem">
                    <Row
                      rowKey={it.key}
                      dot={<EventDot it={it} ep={ep} past={e.at + k <= current} />}
                      title={it.title}
                      sub={it.node ?? it.sub}
                      t={it.t}
                      sel={it.key === focusRow}
                      onPick={() => onPick(it)}
                      side={details(it)}
                    />
                    {e.at + k === current && <NowRule now={now} />}
                  </div>
                ))}
              </div>
            ) : (
              current >= e.at && current <= last && <NowRule now={now} />
            )}
          </div>
        )
      })}
      {!items.length && <div className="p-6 text-center text-dim">No events match the filter.</div>}
    </div>
  )
}
