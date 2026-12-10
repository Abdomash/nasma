import { StatusMark } from '@/components/StatusMark'
import type { Episode } from '@/data/types'
import { className } from '@/lib/faults'
import { fmtAt } from '@/lib/utils'
import { lastSample, type Scene } from './scene'

/**
 * The paused frame's first reading, in the canvas's corner: is service up, which traffic is
 * broken, and where the fault is.
 */
export function ServiceState({ ep, scene, now }: { ep: Episode; scene: Scene; now: number }) {
  const states = ep.workloads.map((w) => ({ w, s: lastSample(w.samples, now) }))
  const failing = states.filter((x) => x.s?.ok === false)
  const known = states.filter((x) => x.s)
  const recovered = ep.recoveredAt != null && now >= ep.recoveredAt
  const firstFault = Math.min(...ep.faults.map((f) => f.start))
  const status = failing.length ? 'failed' : known.length ? 'recovered' : 'pending'
  const headline = failing.length
    ? failing.length === known.length
      ? 'Service down'
      : 'Service partly down'
    : recovered
      ? `Service recovered at ${fmtAt(ep.recoveredAt!)}`
      : now >= firstFault && scene.activeFaults.length
        ? 'Service up, fault active'
        : known.length
          ? 'Service up'
          : 'No traffic measured yet'
  return (
    <div className="rounded-xl border border-line bg-panel px-4 py-3" role="status" aria-live="polite">
      <div className="flex items-center gap-2 font-semibold">
        <StatusMark status={failing.length && failing.length < known.length ? 'partial' : status} label={headline} />
        {headline}
      </div>
      {failing.length > 0 && (
        <div className="text-dim">
          {failing.map((x) => x.w.name).join(', ')} failing ({failing.length} of {known.length})
        </div>
      )}
      {scene.activeFaults.map((f) => (
        <div key={f.id} className="text-dim">
          Fault: {className(f.cls)} on {f.targets.map((t) => t.link?.replace('|', '–') ?? t.node).join(', ')}
        </div>
      ))}
    </div>
  )
}
