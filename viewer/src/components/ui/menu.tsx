import { Menu as M } from '@base-ui/react/menu'
import { Check, ChevronRight } from 'lucide-react'
import type * as React from 'react'
import { cn } from '@/lib/utils'

export const Menu = M.Root
export const MenuTrigger = M.Trigger
export const MenuRadioGroup = M.RadioGroup
export const MenuSubmenu = M.SubmenuRoot

/** A menu's popup. `sub` places it beside the row that opened it, its first item level with that row. */
export function MenuContent({
  children,
  align = 'end',
  sub = false,
  className,
}: {
  children: React.ReactNode
  align?: 'start' | 'center' | 'end'
  sub?: boolean
  className?: string
}) {
  return (
    <M.Portal>
      <M.Positioner
        sideOffset={sub ? 2 : 6}
        align={sub ? 'start' : align}
        alignOffset={sub ? -5 : 0}
        className="z-50 outline-none"
      >
        <M.Popup
          className={cn(
            // As tall as the window leaves it room for; longer lists scroll.
            'float max-h-(--available-height) min-w-44 origin-[var(--transform-origin)] overflow-y-auto p-1 text-sm outline-none transition-[scale,opacity] duration-100 data-ending-style:scale-95 data-ending-style:opacity-0 data-starting-style:scale-95 data-starting-style:opacity-0',
            className,
          )}
        >
          {children}
        </M.Popup>
      </M.Positioner>
    </M.Portal>
  )
}

const item =
  'flex h-8 cursor-default items-center gap-2 rounded-md px-2 text-fg -outline-offset-2 select-none data-disabled:text-mut data-highlighted:bg-hover'

export function MenuItem({ className, ...props }: React.ComponentProps<typeof M.Item>) {
  return <M.Item className={cn(item, className)} {...props} />
}

/** A choice of one. `count` sits right-aligned before the check, in the same place on every row. */
export function MenuRadioItem({
  children,
  count,
  ...props
}: React.ComponentProps<typeof M.RadioItem> & { count?: number }) {
  return (
    <M.RadioItem className={cn(item, 'relative pr-8')} {...props}>
      <span className="min-w-0 flex-1 truncate" title={typeof children === 'string' ? children : undefined}>
        {children}
      </span>
      {count != null && <span className="text-xs text-dim tabular-nums in-data-disabled:text-mut">{count}</span>}
      <M.RadioItemIndicator className="absolute right-2">
        <Check size={16} />
      </M.RadioItemIndicator>
    </M.RadioItem>
  )
}

export function MenuCheckboxItem({ children, ...props }: React.ComponentProps<typeof M.CheckboxItem>) {
  return (
    <M.CheckboxItem className={cn(item, 'relative pr-8')} {...props}>
      <span className="flex-1">{children}</span>
      <M.CheckboxItemIndicator className="absolute right-2">
        <Check size={16} />
      </M.CheckboxItemIndicator>
    </M.CheckboxItem>
  )
}

/** A row that opens a submenu: its name, then its current value right-aligned, then a chevron. */
export function MenuSubmenuTrigger({
  children,
  value,
  ...props
}: React.ComponentProps<typeof M.SubmenuTrigger> & { value?: React.ReactNode }) {
  return (
    <M.SubmenuTrigger className={cn(item, 'data-popup-open:bg-hover')} {...props}>
      <span className="flex-1">{children}</span>
      {value != null && (
        <span className="max-w-28 truncate text-xs text-dim" title={typeof value === 'string' ? value : undefined}>
          {value}
        </span>
      )}
      <ChevronRight size={16} className="-mr-0.5 text-dim" />
    </M.SubmenuTrigger>
  )
}

export function MenuLabel({ children }: { children: React.ReactNode }) {
  return <div className="px-2 pt-2 pb-1 text-xs text-dim">{children}</div>
}

export function MenuSeparator() {
  return <M.Separator className="-mx-1 my-1 h-px bg-line" />
}
