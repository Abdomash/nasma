import { cva, type VariantProps } from 'class-variance-authority'
import type * as React from 'react'
import { cn } from '@/lib/utils'

/**
 * Buttons. Corners are a quarter of the height (24 → 6 px, 32 → 8 px); only the play button is round.
 * `primary` is the solid Ink fill, for the one main action of a view.
 */
const button = cva(
  'inline-flex items-center justify-center gap-2 whitespace-nowrap select-none transition-colors disabled:cursor-default disabled:text-mut [&_svg]:shrink-0',
  {
    variants: {
      variant: {
        default: 'border border-edge bg-panel text-fg hover:bg-hover active:bg-press',
        primary: 'bg-fg text-bg hover:bg-fg/90 disabled:bg-hover',
        ghost: 'text-fg hover:bg-hover active:bg-press',
      },
      size: {
        default: 'h-8 rounded-md px-3 text-sm',
        sm: 'h-6 rounded-sm px-2 text-xs',
        icon: 'size-8 rounded-md',
        round: 'size-8 rounded-full',
      },
    },
    defaultVariants: { variant: 'default', size: 'default' },
  },
)

export function Button({
  className,
  variant,
  size,
  ...props
}: React.ComponentProps<'button'> & VariantProps<typeof button>) {
  return <button className={cn(button({ variant, size }), className)} {...props} />
}
