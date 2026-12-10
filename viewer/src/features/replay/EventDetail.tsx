import { ChevronDown, ChevronLeft, ChevronRight } from 'lucide-react'
import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { CopyButton } from '@/components/ui/copy-button'
import type { Episode, Item } from '@/data/types'
import { fmtAt } from '@/lib/utils'
import { EventDot, Sub } from './EventList'

/* eslint-disable @typescript-eslint/no-explicit-any */

/** Fields shown first when present, in this order; the rest follow alphabetically. */
const FIRST = [
  'operation',
  'actor',
  'ok',
  'writes',
  'denied_by',
  'seconds',
  'arguments',
  'output',
  'kind',
  'sender',
  'recipient',
  'text',
  'observation',
  'fault',
  'class',
  'owner',
  'targets',
  'params',
  'reason',
  'diff',
]
/** Fields too noisy for the detail view; they stay in the raw event. */
const HIDE = new Set(['briefs', 'data', 'transcript'])

const isLong = (v: unknown) => typeof v === 'string' && (v.length > 48 || v.includes('\n'))
const scalar = (v: unknown) => v == null || ['string', 'number', 'boolean'].includes(typeof v)

function show(v: unknown): string {
  if (v == null) return '—'
  if (typeof v === 'boolean') return v ? 'yes' : 'no'
  if (typeof v === 'number') return String(Number(v.toFixed(4)))
  if (typeof v === 'string') return v
  return JSON.stringify(v, null, 2)
}

/** The actor object becomes "hosting (agent)". */
function normalise(data: Record<string, any>): [string, unknown][] {
  const entries = Object.entries(data).filter(([k]) => !HIDE.has(k))
  return entries
    .map(([k, v]): [string, unknown] =>
      k === 'actor' && v && typeof v === 'object'
        ? [k, `${v.name} (${v.kind})`]
        : k === 'diff' && Array.isArray(v)
          ? [k, v.join('\n')]
          : [k, v],
    )
    .sort(([a], [b]) => {
      const ia = FIRST.indexOf(a)
      const ib = FIRST.indexOf(b)
      return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || a.localeCompare(b)
    })
}

function Block({ label, value }: { label: string; value: unknown }) {
  const text = show(value)
  return (
    <div className="px-4 pb-3">
      <div className="mb-1 flex items-center justify-between text-xs text-dim">
        {label.replace(/_/g, ' ')}
        <CopyButton text={text} label={`Copy ${label.replace(/_/g, ' ')}`} className="size-6" />
      </div>
      <pre className="m-0 max-h-56 overflow-auto rounded-lg border border-line bg-bg p-2.5 font-mono text-xs leading-relaxed whitespace-pre-wrap break-words text-dim">
        {text}
      </pre>
    </div>
  )
}

/** Everything known about one event: its fields, long values in full, and the raw event to copy. */
export function EventDetail({
  ep,
  item,
  onBack,
  onPrev,
  onNext,
}: {
  ep: Episode
  item: Item
  onBack(): void
  onPrev?: () => void
  onNext?: () => void
}) {
  const [raw, setRaw] = useState(false)
  const rawText = JSON.stringify(item.raw, null, 2)
  const synthetic = item.kind === 'recovered'
  const data = item.raw.data ?? {}
  // A ticket from before triggers had `text`: what the agent was told is in its brief, which is hidden.
  const fields = synthetic
    ? []
    : normalise(item.kind === 'ticket' && data.text == null && item.detail ? { ...data, text: item.detail } : data)
  const rows = fields.filter(([, v]) => scalar(v) && !isLong(v))
  const blocks = fields.filter(([, v]) => !scalar(v) || isLong(v))

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-center gap-1 px-2 pb-2">
        <Button variant="ghost" size="icon" onClick={onBack} aria-label="Back to events">
          <ChevronLeft size={16} />
        </Button>
        <span className="flex-1" />
        <Button variant="ghost" size="icon" onClick={onPrev} disabled={!onPrev} aria-label="Previous event">
          <ChevronLeft size={16} />
        </Button>
        <Button variant="ghost" size="icon" onClick={onNext} disabled={!onNext} aria-label="Next event">
          <ChevronRight size={16} />
        </Button>
        {!synthetic && <CopyButton text={rawText} label="Copy raw event" className="size-8" />}
      </div>
      <div className="flex items-center gap-3 px-4 pb-4">
        <EventDot it={item} ep={ep} />
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm font-semibold">{item.title}</div>
          <div className="truncate text-xs text-dim">
            <Sub it={item} ep={ep} />
          </div>
        </div>
        <span className="text-xs text-dim tabular-nums">{fmtAt(item.t)}</span>
      </div>

      <div className="min-h-0 flex-1 overflow-auto pb-3">
        {item.inferred && <p className="m-0 px-4 pb-3 text-dim">{item.inferred}</p>}
        {synthetic ? (
          <p className="m-0 px-4 text-dim">
            The evaluator verified the service healthy again at {fmtAt(item.t)} ({item.sub}). This comes from the run's
            results, not from one event.
          </p>
        ) : (
          <>
            <dl className="m-0 grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1.5 border-t border-line px-4 py-3 text-xs">
              <dt className="text-dim">type</dt>
              <dd className="m-0 font-mono text-dim">{item.raw.type.replace(/^nasma\./, '')}</dd>
              <dt className="text-dim">source</dt>
              <dd className="m-0 font-mono text-dim">{item.raw.source}</dd>
              {item.raw.subject && (
                <>
                  <dt className="text-dim">subject</dt>
                  <dd className="m-0 font-mono text-dim">{item.raw.subject}</dd>
                </>
              )}
              <dt className="text-dim">visible to</dt>
              <dd className="m-0 font-mono text-dim">{item.raw.visibility}</dd>
              {rows.map(([k, v]) => (
                <div key={k} className="contents">
                  <dt className="text-dim">{k.replace(/_/g, ' ')}</dt>
                  <dd className={k === 'denied_by' && v ? 'm-0 text-bad' : 'm-0 break-words text-fg'}>{show(v)}</dd>
                </div>
              ))}
            </dl>
            {blocks.map(([k, v]) => (
              <Block key={k} label={k} value={v} />
            ))}
            <div className="border-t border-line pt-1">
              <button
                className="flex w-full items-center gap-1.5 px-4 py-2 text-left text-xs text-dim hover:text-fg"
                onClick={() => setRaw(!raw)}
              >
                {raw ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                Raw event
              </button>
              {raw && <Block label="event" value={rawText} />}
            </div>
          </>
        )}
      </div>
    </div>
  )
}
