import { ChevronDown, ChevronUp, Info, Pause, Play, SkipBack, SkipForward } from 'lucide-react'
import { useMemo, useRef, useState, type ReactNode } from 'react'
import { KEYS, type Shortcut } from '@/app/shortcuts'
import { OrgMark } from '@/components/OrgMark'
import { Button } from '@/components/ui/button'
import { Kbd } from '@/components/ui/kbd'
import { Menu, MenuContent, MenuItem, MenuRadioGroup, MenuRadioItem, MenuTrigger } from '@/components/ui/menu'
import { Tooltip } from '@/components/ui/tooltip'
import type { Episode, Item, Sample } from '@/data/types'
import { agentColor, agentOrg } from '@/lib/orgs'
import { cn, fmtAt, fmtClock } from '@/lib/utils'
import { useShownPanes } from './panes'
import { SPEEDS, usePlayback } from './playback'
import { zoomActions } from './zoom'

const BINS = 160
type Health = 'ok' | 'bad' | 'mixed' | null

/** Service health over time: one state per bin, from the workload samples that started in it. */
function health(samples: Sample[], duration: number): Health[] {
  const bins: { ok: number; bad: number }[] = Array.from({ length: BINS }, () => ({ ok: 0, bad: 0 }))
  for (const s of samples) {
    const b = bins[Math.min(BINS - 1, Math.floor((s.start / duration) * BINS))]
    if (s.ok) b.ok++
    else b.bad++
  }
  // Carry the last known state across bins without samples, so the strip reads as a state over time.
  let last: Health = null
  return bins.map((b) => {
    if (b.ok || b.bad) last = b.bad ? (b.ok ? 'mixed' : 'bad') : 'ok'
    return last
  })
}

/** Height says the state as well as hue, so the strip reads in greyscale: low when healthy, full when failing. */
const BAR: Record<'ok' | 'bad' | 'mixed', { color: string; h: string }> = {
  ok: { color: 'var(--ok)', h: '33%' },
  mixed: { color: 'var(--warn)', h: '66%' },
  bad: { color: 'var(--bad)', h: '100%' },
}

function Strip({ states }: { states: Health[] }) {
  return (
    <div className="flex h-full items-end" aria-hidden>
      {states.map((s, i) => (
        <i
          key={i}
          className="flex-1"
          style={s ? { height: BAR[s].h, background: BAR[s].color } : { height: 2, background: 'var(--line)' }}
        />
      ))}
    </div>
  )
}

function Control({
  label,
  shortcut,
  onClick,
  pressed,
  children,
}: {
  label: string
  shortcut?: Shortcut
  onClick(): void
  pressed?: boolean
  children: ReactNode
}) {
  return (
    <Tooltip label={label} keys={shortcut && [...KEYS[shortcut].keys]}>
      <Button
        variant="ghost"
        size="icon"
        aria-label={label}
        aria-pressed={pressed}
        className={cn(pressed && 'bg-fg text-bg hover:bg-fg')}
        onClick={onClick}
      >
        {children}
      </Button>
    </Tooltip>
  )
}

/** The bar under the canvas: transport, the timeline with fault and recovery marked, zoom and the legend. */
export function Timeline({
  ep,
  items,
  onStep,
  zoom,
  onZoom,
  onFit,
}: {
  ep: Episode
  items: Item[]
  onStep(dir: 1 | -1): void
  zoom: number
  onZoom(f: number): void
  onFit(): void
}) {
  const { now, duration, playing, speed, seek, setPlaying, setSpeed } = usePlayback()
  const { legend, toggleLegend } = useShownPanes()
  const [open, setOpen] = useState(false)
  const track = useRef<HTMLDivElement>(null)
  const all = useMemo(
    () =>
      health(
        ep.workloads.flatMap((w) => w.samples),
        duration,
      ),
    [ep, duration],
  )
  const perWorkload = useMemo(
    () => ep.workloads.map((w) => ({ w, states: health(w.samples, duration) })),
    [ep, duration],
  )
  const lanes = useMemo(() => {
    const acting = ep.agents.filter((a) =>
      ep.items.some((i) => i.actor === a.id && (i.kind === 'action' || i.kind === 'message')),
    )
    return { acting, idle: ep.agents.length - acting.length }
  }, [ep])
  const pct = (t: number) => `${(t / duration) * 100}%`

  const scrub = (e: React.PointerEvent) => {
    const r = track.current!.getBoundingClientRect()
    seek(((e.clientX - r.left) / r.width) * duration)
  }

  return (
    <div className="flex flex-none flex-col gap-2 border-t border-line bg-panel px-4 py-2 max-md:px-3">
      {/* On a phone the track takes a row of its own, under the controls. */}
      <div className="flex flex-wrap items-center gap-x-2">
        <Control label="Previous event" shortcut="prev" onClick={() => onStep(-1)}>
          <SkipBack size={16} />
        </Control>
        <Tooltip label={playing ? 'Pause' : 'Play'} keys={[...KEYS.play.keys]}>
          <Button
            variant="primary"
            size="round"
            onClick={() => setPlaying(!playing)}
            aria-label={playing ? 'Pause' : 'Play'}
          >
            {playing ? <Pause size={16} fill="currentColor" /> : <Play size={16} fill="currentColor" />}
          </Button>
        </Tooltip>
        <Control label="Next event" shortcut="next" onClick={() => onStep(1)}>
          <SkipForward size={16} />
        </Control>
        <span className="min-w-32 px-1 whitespace-nowrap max-md:min-w-0 max-md:flex-1">
          <b className="font-semibold">{fmtClock(now)}</b>{' '}
          <span className="text-dim max-md:hidden">/ {fmtClock(duration)}</span>
        </span>
        <div
          ref={track}
          role="slider"
          tabIndex={0}
          aria-label="Time in the episode"
          aria-valuemin={0}
          aria-valuemax={duration}
          aria-valuenow={now}
          aria-valuetext={`${fmtAt(now)} of ${fmtAt(duration)}`}
          className="relative h-12 min-w-40 flex-1 cursor-pointer touch-none rounded-sm max-md:order-last max-md:basis-full"
          onKeyDown={(e) => {
            const step = duration / 100
            const to =
              e.key === 'ArrowRight' || e.key === 'ArrowUp'
                ? now + step
                : e.key === 'ArrowLeft' || e.key === 'ArrowDown'
                  ? now - step
                  : e.key === 'Home'
                    ? 0
                    : e.key === 'End'
                      ? duration
                      : null
            if (to == null) return
            e.preventDefault()
            setPlaying(false)
            seek(to)
          }}
          onPointerDown={(e) => {
            e.currentTarget.setPointerCapture(e.pointerId)
            scrub(e)
          }}
          onPointerMove={(e) => e.buttons && scrub(e)}
        >
          {/* Events: past ones in the text colour, coming ones in the outline grey. */}
          <div className="absolute inset-x-0 top-1 h-2">
            {items.map((i) => (
              <span
                key={i.key}
                className="absolute h-2 w-0.5 -translate-x-1/2"
                style={{ left: pct(i.t), background: i.t <= now ? 'var(--fg)' : 'var(--edge)' }}
              />
            ))}
          </div>
          <div className="absolute inset-x-0 top-4 h-3">
            <Strip states={all} />
          </div>
          {ep.faults.map((f) => (
            <Tooltip key={f.key} label={`Fault injected at ${fmtAt(f.start)}`}>
              <span className="absolute top-[30px] flex -translate-x-1/2 items-center" style={{ left: pct(f.start) }}>
                <svg width={12} height={12} viewBox="0 0 12 12" aria-hidden>
                  <path d="M6 0.5 11.5 11h-11z" fill="var(--bad)" />
                </svg>
              </span>
            </Tooltip>
          ))}
          {ep.recoveredAt != null && (
            <Tooltip label={`Recovered at ${fmtAt(ep.recoveredAt)}`}>
              <span className="absolute top-[30px] -translate-x-1/2" style={{ left: pct(ep.recoveredAt) }}>
                <svg width={12} height={12} viewBox="0 0 12 12" aria-hidden>
                  <circle cx={6} cy={6} r={5.5} fill="var(--ok)" />
                </svg>
              </span>
            </Tooltip>
          )}
          <div className="pointer-events-none absolute top-0 bottom-0 w-0.5 bg-fg" style={{ left: pct(now) }}>
            <span className="absolute top-[18px] -left-[5px] size-3 rounded-full border-2 border-panel bg-fg" />
          </div>
        </div>
        <Menu>
          <MenuTrigger
            render={
              <Button size="sm" aria-label={`Speed ${speed}×`}>
                {speed}×
                <ChevronDown size={16} />
              </Button>
            }
          />
          <MenuContent className="min-w-28">
            <MenuRadioGroup value={speed} onValueChange={(v) => setSpeed(v as number)}>
              {SPEEDS.map((s) => (
                <MenuRadioItem key={s} value={s}>
                  {s}×
                </MenuRadioItem>
              ))}
            </MenuRadioGroup>
          </MenuContent>
        </Menu>
        <Menu>
          <MenuTrigger
            render={
              // On a phone, pinch zooms; the menu's room goes to the time.
              <Button size="sm" aria-label={`Zoom, now ${Math.round(zoom * 100)}%`} className="max-md:hidden">
                {Math.round(zoom * 100)}%
                <ChevronDown size={16} />
              </Button>
            }
          />
          <MenuContent className="min-w-48">
            {zoomActions(onZoom, onFit).map(([k, label, run, Icon]) => (
              <MenuItem key={k} onClick={run} closeOnClick={false}>
                <Icon size={16} />
                <span className="flex-1">{label}</span>
                <Kbd keys={[...KEYS[k].keys]} className="text-xs text-dim" />
              </MenuItem>
            ))}
          </MenuContent>
        </Menu>
        <Control
          label={legend ? 'Hide the legend' : 'Show the legend'}
          shortcut="legend"
          pressed={legend}
          onClick={toggleLegend}
        >
          <Info size={16} />
        </Control>
        <Control label={open ? 'Hide lanes' : 'Show lanes'} pressed={open} onClick={() => setOpen(!open)}>
          {open ? <ChevronDown size={16} /> : <ChevronUp size={16} />}
        </Control>
      </div>
      {open && (
        <div className="grid grid-cols-[160px_1fr] items-center gap-y-1 border-t border-line pt-2 pb-1 max-md:grid-cols-[96px_1fr]">
          {perWorkload.map(({ w, states }) => (
            <Lane
              key={w.name}
              label={
                <>
                  {w.name} <span className="text-dim">{w.client}</span>
                </>
              }
            >
              <div className="absolute inset-y-0.5 inset-x-0">
                <Strip states={states} />
              </div>
            </Lane>
          ))}
          {lanes.acting.map((a) => (
            <Lane
              key={a.id}
              label={
                <span className="inline-flex items-center gap-1">
                  <OrgMark org={agentOrg(ep.agents, a.id)} />
                  {a.id}
                </span>
              }
            >
              {ep.items
                .filter((i) => i.actor === a.id && (i.kind === 'action' || i.kind === 'message'))
                .map((i) => (
                  <i
                    key={i.key}
                    title={i.kind === 'message' ? 'message' : 'action'}
                    className={cn(
                      'absolute -translate-x-1/2',
                      i.kind === 'message' ? 'top-1.5 h-1 w-1' : 'top-0.5 h-3 w-1',
                    )}
                    style={{ left: pct(i.t), background: agentColor(ep.agents, a.id) }}
                  />
                ))}
            </Lane>
          ))}
          {lanes.idle > 0 && (
            <div className="col-span-2 text-dim">
              {lanes.idle} idle {lanes.idle === 1 ? 'agent' : 'agents'}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

function Lane({ label, children }: { label: ReactNode; children: ReactNode }) {
  return (
    <>
      <div className="truncate pr-2">{label}</div>
      <div className="relative h-4">{children}</div>
    </>
  )
}
