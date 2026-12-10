import { Tooltip as T } from '@base-ui/react/tooltip'
import type * as React from 'react'
import { Kbd } from './kbd'

export const TooltipProvider = T.Provider

/**
 * A small label on hover and on keyboard focus, with the control's shortcut beside it.
 * `children` must be a single element that can take a ref.
 */
export function Tooltip({
  label,
  keys,
  children,
  side = 'top',
}: {
  label: React.ReactNode
  /** The shortcut, as written on the `?` sheet: `['Ctrl', 'B']`. */
  keys?: string[]
  children: React.ReactElement
  side?: 'top' | 'bottom' | 'left' | 'right'
}) {
  return (
    <T.Root>
      <T.Trigger render={children} />
      <T.Portal>
        <T.Positioner side={side} sideOffset={8} className="z-50">
          <T.Popup className="flex items-center gap-2 rounded-sm bg-fg px-2 py-1 text-xs text-bg shadow-float transition-opacity data-ending-style:opacity-0 data-starting-style:opacity-0">
            {label}
            {keys && <Kbd keys={keys} />}
          </T.Popup>
        </T.Positioner>
      </T.Portal>
    </T.Root>
  )
}
