import { Menu, Search } from 'lucide-react'
import type { ReactNode } from 'react'
import { useSidebar } from '@/app/sidebar'
import { usePalette } from '@/features/search/store'
import { useNarrow } from '@/lib/narrow'
import { cn } from '@/lib/utils'
import { IconButton, Sidebar, type RailAction } from './Sidebar'

/**
 * The one frame every page has: the sidebar, then a column with the page header on top.
 * `header` is the title on the left; `actions` sit on the right.
 */
export function Page({
  active,
  sidebar,
  rail,
  title,
  actions,
  children,
  className,
  bare,
}: {
  active: 'runs' | 'docs'
  sidebar?: ReactNode
  rail?: RailAction[]
  title: ReactNode
  actions?: ReactNode
  children: ReactNode
  className?: string
  /** Full screen: the page's content alone, without the sidebar and the header. */
  bare?: boolean
}) {
  const narrow = useNarrow()
  const openDrawer = useSidebar((s) => s.setDrawer)
  return (
    <div className="flex h-full">
      {/* Same tree either way, so going full screen doesn't remount the page. */}
      {!bare && (
        <Sidebar active={active} rail={rail}>
          {sidebar}
        </Sidebar>
      )}
      <div className="flex min-w-0 flex-1 flex-col">
        <header hidden={bare} className="flex h-14 flex-none items-center gap-2 border-b border-line px-6 max-md:px-3">
          {narrow && (
            <IconButton label="Open sidebar" shortcut="sidebar" side="bottom" onClick={() => openDrawer(true)}>
              <Menu size={16} />
            </IconButton>
          )}
          <div className="@container flex min-w-0 flex-1 items-center gap-2">{title}</div>
          {actions}
          {/* A phone has no ⌘K, and the sidebar's Search is in the drawer. */}
          {narrow && (
            <IconButton label="Search" shortcut="search" side="bottom" onClick={() => usePalette.getState().show()}>
              <Search size={16} />
            </IconButton>
          )}
        </header>
        <div className={cn('min-h-0 flex-1', className)}>{children}</div>
      </div>
    </div>
  )
}

/** The page's title in its header (where the header leaves it under 28rem, smaller and on up to two lines); a page whose content has its own h1 (the docs) passes `as="div"`. */
export const PageTitle = ({ children, as: Tag = 'h1' }: { children: ReactNode; as?: 'h1' | 'div' }) => (
  <Tag className="m-0 truncate text-xl font-semibold @max-md:line-clamp-2 @max-md:text-base @max-md:leading-tight @max-md:whitespace-normal">
    {children}
  </Tag>
)
