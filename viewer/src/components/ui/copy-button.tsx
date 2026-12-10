import { Check, Copy } from 'lucide-react'
import { useCopy } from '@/lib/useCopy'
import { cn } from '@/lib/utils'
import { Tooltip } from './tooltip'

/** A small icon button that copies `text` and confirms with a check. */
export function CopyButton({ text, label = 'Copy', className }: { text: string; label?: string; className?: string }) {
  const { copied, label: tip, copy } = useCopy(label)
  return (
    <Tooltip label={tip}>
      <button
        aria-label={label}
        className={cn(
          'grid size-6 flex-none place-items-center rounded-sm text-dim hover:bg-hover hover:text-fg',
          className,
        )}
        onClick={(e) => {
          e.stopPropagation()
          void copy(text)
        }}
      >
        {copied ? <Check size={16} className="text-ok" /> : <Copy size={16} />}
      </button>
    </Tooltip>
  )
}
