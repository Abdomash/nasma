import type { Ref } from 'react'
import { useHelp } from '@/app/help'
import { KEYS, type Shortcut } from '@/app/shortcuts'
import { Button } from '@/components/ui/button'
import { Kbd } from '@/components/ui/kbd'
import { Tooltip } from '@/components/ui/tooltip'
import { cn } from '@/lib/utils'
import { zoomActions } from './zoom'

/** Zoom in, out and fit, stacked in the canvas's bottom-right corner. */
export function ZoomControls({
  onZoom,
  onFit,
  className,
  ref,
}: {
  onZoom(f: number): void
  onFit(): void
  className?: string
  ref?: Ref<HTMLDivElement>
}) {
  return (
    <div
      ref={ref}
      className={cn(
        'absolute right-4 bottom-4 flex flex-col gap-0.5 rounded-xl border border-line bg-panel p-1',
        className,
      )}
    >
      {zoomActions(onZoom, onFit).map(([k, label, run, Icon]) => (
        <Tooltip key={k} label={label} keys={[...KEYS[k].keys]} side="left">
          <Button variant="ghost" size="icon" aria-label={label} onClick={run}>
            <Icon size={16} />
          </Button>
        </Tooltip>
      ))}
    </div>
  )
}

const HINTS: [Shortcut, string][] = [
  ['play', 'play'],
  ['step', 'events'],
  ['fit', 'fit'],
]

/** The replay's main keys in a quiet line, and the way to the sheet of all of them. */
export function KeyHints({ className }: { className?: string }) {
  const show = useHelp((s) => s.show)
  return (
    <div
      className={cn(
        'flex h-8 items-center gap-3 rounded-lg border border-line bg-panel pr-1 pl-3 text-xs whitespace-nowrap text-dim',
        className,
      )}
      role="group"
      aria-label="Shortcuts"
    >
      {HINTS.map(([k, what]) => (
        <span key={k} className="inline-flex items-center gap-1.5">
          <Kbd keys={[...KEYS[k].keys]} className="text-fg" />
          {what}
        </span>
      ))}
      <button onClick={show} className="inline-flex h-6 items-center gap-1.5 rounded-sm px-2 text-dim hover:bg-hover">
        <Kbd keys={[...KEYS.help.keys]} className="text-fg" />
        all shortcuts
      </button>
    </div>
  )
}
