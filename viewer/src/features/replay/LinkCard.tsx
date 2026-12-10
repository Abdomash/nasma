import type { Episode } from '@/data/types'
import { fmtAt } from '@/lib/utils'
import type { Scene } from './scene'

/** A link: its state now, its configured limits, and what its port sensors saw. */
export function LinkCard({ ep, id, scene, now }: { ep: Episode; id: string; scene: Scene; now: number }) {
  // `~a|b` is the bundle of links between two orgs (collapsed view).
  const orgOf = (n: string) => ep.topology.devices.find((d) => d.id === n)?.org ?? n
  const members = id.startsWith('~')
    ? ep.topology.links.filter((l) => [orgOf(l.a.node), orgOf(l.b.node)].sort().join('|') === id.slice(1))
    : ep.topology.links.filter((l) => l.id === id)
  const link = members.find((l) => scene.degraded.has(l.id)) ?? members[0]
  if (!link) return null
  const fault = scene.degraded.get(link.id)
  const name = id.startsWith('~')
    ? `${id.slice(1).replace('|', ' — ')}${members.length > 1 ? ` · ${members.length} links` : ''}`
    : `${link.a.node} — ${link.b.node}`
  const limits = [link.rateMbit ? `${link.rateMbit} Mbit/s` : null, link.delayMs ? `${link.delayMs} ms` : null]
    .filter(Boolean)
    .join(' · ')
  const atEnd = (m: { labels: Record<string, string> }, e: { node: string; port: number }) =>
    m.labels.switch === e.node && Number(m.labels.port) === e.port
  // One series: the first end with a port sensor. Both ends in one line would zigzag between them.
  const series = (e: { node: string; port: number }) =>
    ep.metrics.filter((m) => m.name === 'drop_ps' && m.t <= now && atEnd(m, e)).sort((x, y) => x.t - y.t)
  const fromA = series(link.a)
  const drops = fromA.length ? fromA : series(link.b)
  const max = Math.max(1, ...drops.map((m) => m.value))
  return (
    <>
      <div className="px-4 pt-3 text-xs text-dim">{name}</div>
      <div className="px-4 pt-3 pb-3.5">
        {fault ? (
          <div className="flex items-center gap-2 text-xl font-semibold text-warn">
            <svg width={18} height={18} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}>
              <path d="M2 12c2-4 4-4 6 0s4 4 6 0 4-4 6 0" />
            </svg>
            {fault.short}
          </div>
        ) : (
          <div className="text-xl font-semibold">Healthy</div>
        )}
        <div className="mt-1.5 flex justify-between text-xs text-dim">
          <span>{fault ? `since ${fmtAt(fault.start)}` : 'no fault'}</span>
          <b className="font-semibold text-dim">{limits || 'no limits set'}</b>
        </div>
      </div>
      {drops.length > 1 && (
        <div className="border-t border-line px-4 pt-3 pb-3.5">
          <div className="mb-2 text-xs text-dim" title={`from ${drops[0].org}'s port sensor`}>
            Drops per second
          </div>
          <svg className="block h-[34px] w-full" viewBox="0 0 100 30" preserveAspectRatio="none">
            <polyline
              fill="none"
              stroke="var(--warn)"
              strokeWidth={1.6}
              vectorEffect="non-scaling-stroke"
              points={drops.map((m, i) => `${(i / (drops.length - 1)) * 100},${28 - (m.value / max) * 26}`).join(' ')}
            />
          </svg>
        </div>
      )}
    </>
  )
}
