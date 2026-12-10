import { X } from 'lucide-react'
import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import type { Episode, Item } from '@/data/types'
import { OrgMark } from '@/components/OrgMark'
import { StatusMark } from '@/components/StatusMark'
import { className as faultName } from '@/lib/faults'
import { agentColor, agentOrg } from '@/lib/orgs'
import { cn, fmtAt, fmtCount, fmtT } from '@/lib/utils'
import type { Box } from './geometry'
import { DEVICE_LABEL, PATHS } from './icon-paths'
import { agentSummary, deviceSummary, STATE_LABEL, type Selection } from './inspect'
import type { AgentState } from './scene'
import { shortName } from './pick'
import { operator } from './team'

/**
 * A card beside what was clicked: to its right, or to its left when there is no room, kept inside
 * the canvas so it never covers the thing it describes. When that covers any of `keep` (the devices a
 * selected agent operates), it goes left of them or right of them all instead, where that fits.
 */
export function Floating({
  at,
  keep = [],
  view,
  bounds,
  onClose,
  label,
  children,
}: {
  /** What the card is about, for a screen reader: the device's, agent's or link's name. */
  label: string
  /** The clicked thing in world coordinates: centre and half sizes. */
  at: Box
  keep?: Box[]
  view: { k: number; tx: number; ty: number }
  /** The canvas's size. */
  bounds: { w: number; h: number }
  onClose(): void
  children: ReactNode
}) {
  const ref = useRef<HTMLDivElement>(null)
  const [height, setHeight] = useState(0)
  useLayoutEffect(() => {
    const el = ref.current!
    const ro = new ResizeObserver(() => setHeight(el.offsetHeight))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  const W = 288
  const gap = 18
  const cx = at.x * view.k + view.tx
  const cy = at.y * view.k + view.ty
  const right = cx + at.hx * view.k + gap
  const top = Math.max(12, Math.min(cy - 48, bounds.h - height - 12))
  const shown = [at, ...keep].map((b) => ({
    x0: (b.x - b.hx) * view.k + view.tx,
    x1: (b.x + b.hx) * view.k + view.tx,
    y0: (b.y - b.hy) * view.k + view.ty,
    y1: (b.y + b.hy) * view.k + view.ty,
  }))
  const clear = (x: number) =>
    x >= 12 &&
    x + W <= bounds.w - 12 &&
    shown.every((r) => r.x1 < x || r.x0 > x + W || r.y1 < top || r.y0 > top + height)
  const beside = [
    right,
    cx - at.hx * view.k - gap - W,
    Math.max(...shown.map((r) => r.x1)) + gap,
    Math.min(...shown.map((r) => r.x0)) - gap - W,
  ]
  const left = beside.find(clear) ?? (right + W <= bounds.w ? right : beside[1])
  return (
    <div
      ref={ref}
      className="float absolute z-20 overflow-hidden"
      style={{ left: Math.max(12, left), top, width: W, maxHeight: bounds.h - 24, overflowY: 'auto' }}
      onPointerDown={(e) => e.stopPropagation()}
      role="dialog"
      aria-label={label}
    >
      <button
        aria-label="Close card (Esc)"
        onClick={onClose}
        className="absolute top-2 right-2 z-10 grid size-6 place-items-center rounded-sm text-fg hover:bg-hover"
      >
        <X size={16} />
      </button>
      {children}
    </div>
  )
}

const Icon = ({ name, size = 16, className }: { name: string; size?: number; className?: string }) => (
  <svg
    width={size}
    height={size}
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth={1.8}
    strokeLinecap="round"
    strokeLinejoin="round"
    className={className}
    dangerouslySetInnerHTML={{ __html: PATHS[name] ?? PATHS.host }}
  />
)

function Chip({ label, org, onClick }: { label: string; org?: string | null; onClick?: () => void }) {
  return (
    <button
      onClick={onClick}
      disabled={!onClick}
      className="inline-flex h-6 items-center gap-1 rounded-sm border border-edge px-2 text-xs text-fg enabled:hover:bg-hover disabled:border-line"
    >
      {org !== undefined && <OrgMark org={org} />}
      {label}
    </button>
  )
}

const Section = ({ label, children }: { label: string; children: ReactNode }) => (
  <div className="border-t border-line px-4 py-3">
    <div className="mb-2 text-xs text-dim">{label}</div>
    {children}
  </div>
)

const Stat = ({ value, label }: { value: string; label: string }) => (
  <div>
    <div className="text-xl font-semibold">{value}</div>
    <div className="text-xs text-dim">{label}</div>
  </div>
)

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`

/** An agent: what it runs on, what it has spent, what it has done, and what it controls. */
export function AgentCard({
  ep,
  id,
  now,
  state,
  onPick,
}: {
  ep: Episode
  id: string
  now: number
  state: AgentState
  onPick(s: Selection): void
}) {
  const s = agentSummary(ep, id, now)
  const model = [ep.model, ep.modelInfo.id && ep.modelInfo.id !== ep.model ? ep.modelInfo.id : null]
    .filter(Boolean)
    .join(' · ')
  const did = [
    s.reads && plural(s.reads, 'read'),
    s.changes && plural(s.changes, 'change'),
    s.sent && `${s.sent} sent`,
    s.received && `${s.received} received`,
  ].filter(Boolean)
  return (
    <>
      <div className="flex items-center gap-3 px-4 pt-3.5 pb-3">
        <span className="relative flex-none" style={{ color: agentColor(ep.agents, id) }}>
          <Icon name="agent" size={28} />
          <OrgMark org={agentOrg(ep.agents, id)} size={10} className="absolute -right-0.5 -bottom-0.5" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm font-semibold" title={id}>
            {shortName(id)}
          </div>
          <div className="text-xs text-dim">
            {!s.org
              ? 'One agent for every org'
              : [
                  s.manager ? `${s.org} team` : `Agent of ${s.org}`,
                  s.manager && s.manager !== s.org && `reports to ${shortName(s.manager)}`,
                  s.team.length > 0 && `manages ${plural(s.team.length, 'agent')}`,
                ]
                  .filter(Boolean)
                  .join(', ')}
          </div>
        </div>
        <span
          className={cn(
            'mr-6 rounded-full border px-2 text-xs',
            state === 'acting' ? 'border-fg font-semibold' : 'border-line text-dim',
          )}
        >
          {STATE_LABEL[state]}
        </span>
      </div>
      <Section label={`Model · ${model || 'unknown'}`}>
        <div className="grid grid-cols-3 gap-2">
          <Stat value={String(s.calls)} label="calls" />
          <Stat value={fmtCount(s.input)} label="tokens in" />
          <Stat value={fmtCount(s.output)} label="tokens out" />
        </div>
        {(!!s.context || s.costUsd > 0) && (
          <div className="mt-2.5 flex justify-between text-xs text-dim">
            {!!s.context && <span>context now {fmtCount(s.context)} tokens</span>}
            {s.costUsd > 0 && <span>${s.costUsd.toFixed(3)}</span>}
          </div>
        )}
      </Section>
      <Section label="Did so far">
        {did.length || s.denied ? (
          <div className="text-dim">
            {did.join(' · ')}
            {s.denied > 0 && (
              <span className="text-bad">
                {did.length ? ' · ' : ''}
                {s.denied} denied
              </span>
            )}
          </div>
        ) : (
          <div className="text-dim">Nothing yet</div>
        )}
        {s.last && (
          <div className="mt-1.5 truncate text-xs text-dim">
            last: <span className="text-dim">{s.last.title}</span>
            {s.last.node ? ` on ${s.last.node}` : s.last.peer ? ` to ${s.last.peer}` : ''} at {fmtAt(s.last.t)}
          </div>
        )}
      </Section>
      <Section label={s.org ? 'Controls' : 'Controls every org'}>
        <div className="flex flex-wrap gap-1.5">
          {s.controls.slice(0, 8).map((d) => (
            <Chip key={d.id} label={d.id} org={d.org} onClick={() => onPick({ kind: 'device', id: d.id })} />
          ))}
          {s.controls.length > 8 && <span className="self-center text-xs text-dim">+{s.controls.length - 8}</span>}
          {!s.controls.length && <span className="text-dim">No devices of its own</span>}
        </div>
      </Section>
      {s.readOnly.length > 0 && (
        <Section label="Reads, cannot change">
          <div className="flex flex-wrap gap-1.5">
            {s.readOnly.slice(0, 8).map((d) => (
              <Chip key={d.id} label={d.id} org={d.org} onClick={() => onPick({ kind: 'device', id: d.id })} />
            ))}
            {s.readOnly.length > 8 && <span className="self-center text-xs text-dim">+{s.readOnly.length - 8}</span>}
          </div>
        </Section>
      )}
      {ep.budget?.modelCalls != null && (
        <div className="border-t border-line px-4 py-2 text-xs text-dim">
          {ep.budget.mode === 'per_agent' ? 'Budget per agent' : 'Shared budget'}: {ep.budget.modelCalls} calls
          {ep.budget.deadlineS ? `, ${ep.budget.deadlineS} s` : ''}
          {ep.budget.mode === 'per_agent' ? '' : ' for all agents'}
        </div>
      )}
    </>
  )
}

/** A device: what it is, who runs it, what is wrong with it, and who touched it. */
export function DeviceCard({
  ep,
  id,
  now,
  onPick,
  onEvent,
}: {
  ep: Episode
  id: string
  now: number
  onPick(s: Selection): void
  onEvent(i: Item): void
}) {
  const s = deviceSummary(ep, id, now)
  const d = s.device
  const owner = operator(ep, d.id)
  // Topology labels like "customer premises" repeat what the owner line says.
  const description = d.label && d.label !== d.id && !/^customer premises$/i.test(d.label) ? d.label : null
  return (
    <>
      <div className="flex items-center gap-3 px-4 pt-3.5 pb-3">
        <span className="grid size-10 flex-none place-items-center rounded-lg border border-edge text-dim">
          <Icon name={d.kind} size={18} />
        </span>
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm font-semibold">{d.id}</div>
          <div className="truncate text-xs text-dim">
            {DEVICE_LABEL[d.kind]}
            {d.ip ? ` · ${d.ip}` : ''}
          </div>
        </div>
      </div>
      {description && <p className="m-0 px-4 pb-3 text-dim">{description}</p>}
      <div className="flex items-center gap-2 border-t border-line px-4 py-2.5 text-dim">
        {d.org ? (
          <>
            Run by{' '}
            <Chip
              label={d.org}
              org={d.org}
              onClick={owner ? () => onPick({ kind: 'agent', id: owner.id }) : undefined}
            />
          </>
        ) : (
          'Customer premises: no agent runs it'
        )}
      </div>
      {(s.fault || s.changedBy) && (
        <Section label="Now">
          {s.fault && (
            <div className="flex items-center gap-2 text-bad">
              <StatusMark status="failed" />
              {faultName(s.fault.cls)} <span className="text-dim">since {fmtAt(s.fault.start)}</span>
            </div>
          )}
          {s.changedBy && (
            <div className="mt-1 flex flex-wrap items-center gap-1 text-dim">
              Changed by{' '}
              <span className="inline-flex items-center gap-1 text-fg">
                <OrgMark org={agentOrg(ep.agents, s.changedBy.actor)} />
                {s.changedBy.actor}
              </span>{' '}
              <span className="text-dim">at {fmtAt(s.changedBy.t)}</span>
            </div>
          )}
        </Section>
      )}
      {s.workloads.length > 0 && (
        <Section label="Traffic">
          {s.workloads.map((w) => (
            <div key={w.name} className="flex items-center gap-2">
              <StatusMark status={w.healthy == null ? 'pending' : w.healthy ? 'recovered' : 'failed'} />
              <span className="flex-1">
                {w.name} <span className="text-dim">{w.role === 'from' ? 'sent from here' : 'served here'}</span>
              </span>
              <span className="text-xs text-dim tabular-nums">
                {w.ok}/{w.total} ok
              </span>
            </div>
          ))}
        </Section>
      )}
      {s.recent.length > 0 && (
        <Section label="Recent">
          {s.recent.map((i) => (
            <button
              key={i.key}
              onClick={() => onEvent(i)}
              className="-mx-1 flex w-[calc(100%+8px)] items-center gap-2 rounded-sm px-1 py-0.5 text-left hover:bg-hover"
            >
              {i.kind === 'fault' ? <StatusMark status="failed" /> : <OrgMark org={agentOrg(ep.agents, i.actor)} />}
              <span className="flex-1 truncate">{i.title}</span>
              <span className="text-xs text-dim tabular-nums">{fmtT(i.t)}</span>
            </button>
          ))}
        </Section>
      )}
      <Section label="Connects to">
        <div className="flex flex-wrap gap-1.5">
          {s.neighbours.map((n) => (
            <Chip
              key={n}
              label={n}
              org={ep.topology.devices.find((x) => x.id === n)?.org ?? null}
              onClick={() => onPick({ kind: 'device', id: n })}
            />
          ))}
        </div>
      </Section>
    </>
  )
}
