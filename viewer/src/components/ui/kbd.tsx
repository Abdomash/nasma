import { cn } from '@/lib/utils'

/** A key hint, `Ctrl B`: the keys in semibold, in the tone of the text around them. */
export function Kbd({ keys, className }: { keys: string[]; className?: string }) {
  return (
    <span className={cn('inline-flex flex-none gap-1 font-semibold whitespace-nowrap', className)}>
      {keys.map((k) => (
        <kbd key={k}>{k}</kbd>
      ))}
    </span>
  )
}

/** Keys drawn as caps, for the shortcuts sheet, where they stand alone. */
export function Keycaps({ keys }: { keys: string[] }) {
  return (
    <span className="inline-flex flex-none gap-1">
      {keys.map((k) => (
        <kbd
          key={k}
          className="grid h-6 min-w-6 place-items-center rounded-sm border border-edge bg-bg px-1.5 text-xs font-semibold whitespace-nowrap"
        >
          {k}
        </kbd>
      ))}
    </span>
  )
}
