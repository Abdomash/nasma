import {
  BookOpen,
  FlaskConical,
  FolderOpen,
  Keyboard,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  RefreshCw,
  Search,
  Sun,
  X,
  type LucideIcon,
} from 'lucide-react'
import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from 'react'
import { pickFolder } from '@/app/open'
import { format } from '@/app/route'
import { queryClient, refresh, showsKept, useExperiments } from '@/app/queries'
import { KEYS, typing, type Shortcut } from '@/app/shortcuts'
import { DEFAULT_WIDTH, MIN_WIDTH, RAIL_WIDTH, useSidebar } from '@/app/sidebar'
import { useApp } from '@/app/store'
import { toggleTheme, useTheme } from '@/app/theme'
import { useHelp } from '@/app/help'
import { FilesSource } from '@/data/source'
import { usePalette } from '@/features/search/store'
import { useNarrow } from '@/lib/narrow'
import { cn } from '@/lib/utils'
import { Logo } from './Logo'
import { Button } from './ui/button'
import { Tooltip } from './ui/tooltip'

// The Runs tab's link is made when shown, so in the demo it names the demo (`#/demo/`).
const TABS = [
  { key: 'runs', label: 'Runs', href: () => format({ view: 'runs' }), icon: FlaskConical },
  { key: 'docs', label: 'Docs', href: () => '#/docs', icon: BookOpen },
] as const

export type RailAction = { label: string; icon: LucideIcon; onClick: () => void; shortcut?: Shortcut }

const iconButton = 'grid size-8 flex-none place-items-center rounded-md text-fg transition-colors hover:bg-hover'

/** A square icon button with its label and shortcut in a tooltip. */
export function IconButton({
  label,
  shortcut,
  side,
  onClick,
  children,
  className,
}: {
  label: string
  shortcut?: Shortcut
  side?: 'right' | 'bottom' | 'top'
  onClick: () => void
  children: ReactNode
  className?: string
}) {
  return (
    <Tooltip label={label} keys={shortcut && [...KEYS[shortcut].keys]} side={side}>
      <button className={cn(iconButton, className)} onClick={onClick} aria-label={label}>
        {children}
      </button>
    </Tooltip>
  )
}

/**
 * The left side of every page: the logo with the theme and fold toggles, the Runs/Docs switch,
 * the page's own list, and the open folder. It folds to an icon rail (Ctrl/⌘+B) on every page at once.
 */
export function Sidebar({
  active,
  rail = [],
  children,
}: {
  active: 'runs' | 'docs'
  /** The page's actions, as icons on the folded rail. */
  rail?: RailAction[]
  children?: ReactNode
}) {
  const { collapsed, toggle, width, setWidth, setCollapsed, drawer, setDrawer } = useSidebar()
  const narrow = useNarrow()
  const theme = useTheme()
  const { source, sourceId, open, close } = useApp()
  const { isFetching: reading, data: experiments } = useExperiments()
  // Shown from the folder's last visit while it is read again: the numbers may still change.
  const updating = reading && showsKept(experiments)
  const showHelp = useHelp((s) => s.show)
  // On a phone the drawer gives way to the palette.
  const search = () => {
    setDrawer(false)
    usePalette.getState().show()
  }
  const [dragging, setDragging] = useState(false)
  const left = useRef(0) // the sidebar's left edge, measured once per drag

  // Drag the right edge to resize; past half the minimum width it folds to the rail, and
  // dragging out from the rail opens it again. Double-click resets the width.
  // Moves can arrive before the render after pointerdown, so `dragging` and `collapsed` may be stale
  // here: pointer capture and the store say whether a drag is on and whether it is folded now.
  const drag = (e: PointerEvent<HTMLDivElement>) => {
    if (!e.currentTarget.hasPointerCapture(e.pointerId)) return
    const w = e.clientX - left.current
    const fold = w < MIN_WIDTH / 2 + RAIL_WIDTH / 2
    if (fold !== useSidebar.getState().collapsed) setCollapsed(fold)
    if (!fold) setWidth(w, false)
  }
  const stopDrag = () => {
    setWidth(useSidebar.getState().width) // remembered once, now
    setDragging(false)
    document.body.style.cursor = ''
  }
  // From the keyboard: arrows resize, Enter folds or unfolds.
  const keyResize = (e: KeyboardEvent) => {
    if (e.key === 'Enter') toggle()
    else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      const w = useSidebar.getState().width + (e.key === 'ArrowLeft' ? -16 : 16)
      if (collapsed) setCollapsed(false)
      else if (w < MIN_WIDTH) setCollapsed(true)
      else setWidth(w)
    } else return
    e.preventDefault()
  }

  // On a narrow screen Ctrl/⌘+B opens and closes the drawer instead, and Escape closes it.
  useEffect(() => {
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key === 'b' && (e.metaKey || e.ctrlKey)) {
        e.preventDefault()
        if (narrow) setDrawer(!useSidebar.getState().drawer)
        else toggle()
      } else if (e.key === 'Escape' && useSidebar.getState().drawer) setDrawer(false)
      else if (e.key === 'T' && e.shiftKey && !e.metaKey && !e.ctrlKey && !typing(e)) toggleTheme()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [narrow, toggle, setDrawer])
  // Going to another page closes the drawer.
  useEffect(() => {
    const close = () => setDrawer(false)
    window.addEventListener('hashchange', close)
    return () => window.removeEventListener('hashchange', close)
  }, [setDrawer])

  const openFolder = async () => {
    const s = await pickFolder()
    if (s) open(s)
  }
  const themeIcon = theme === 'dark' ? <Sun size={16} /> : <Moon size={16} />
  const themeLabel = theme === 'dark' ? 'Light theme' : 'Dark theme'
  const folderLabel = source ? `Open another folder (now ${source.label})` : 'Open a runs folder'

  const body = (
    <div className="fade flex w-full min-w-0 flex-col overflow-hidden">
      <div className="flex h-14 flex-none items-center gap-1 border-b border-line pr-3 pl-4">
        <a href={format({ view: 'runs' })} aria-label="nasma: runs" className="flex h-8 items-center rounded-sm">
          <Logo className="h-6 flex-none text-fg" />
        </a>
        <span className="flex-1" />
        <IconButton label={themeLabel} shortcut="theme" side="bottom" onClick={toggleTheme}>
          {themeIcon}
        </IconButton>
        {narrow ? (
          <IconButton label="Close sidebar" side="bottom" onClick={() => setDrawer(false)}>
            <X size={16} />
          </IconButton>
        ) : (
          <IconButton label="Fold sidebar" shortcut="sidebar" side="bottom" onClick={toggle}>
            <PanelLeftClose size={16} />
          </IconButton>
        )}
      </div>
      <nav aria-label="Pages" className="flex flex-none gap-1 p-3">
        {TABS.map(({ key, label, href, icon: Icon }) => (
          <a
            key={key}
            href={href()}
            aria-current={key === active ? 'page' : undefined}
            className={cn(
              'flex h-8 flex-1 items-center justify-center gap-2 rounded-md border border-line text-sm text-fg transition-colors hover:bg-hover',
              key === active && 'border-fg bg-fg font-semibold text-bg hover:bg-fg',
            )}
          >
            <Icon size={16} />
            {label}
          </a>
        ))}
      </nav>
      <div className="flex min-h-0 flex-1 flex-col px-3">{children}</div>
      <div className="flex flex-none flex-col gap-2 border-t border-line p-3">
        <div className="flex h-6 items-center gap-1">
          <div className="flex min-w-0 flex-1 text-xs text-dim" title={source?.label}>
            <span className="truncate">{source ? `Folder: ${source.label}` : 'No runs folder open'}</span>
            {/* Its own span, so a long folder name is cut rather than this. */}
            {updating && <span className="flex-none whitespace-pre"> · updating…</span>}
          </div>
          {/* Files picked or dropped are a snapshot: only a folder read in place has news. */}
          {source && !(source instanceof FilesSource) && (
            <IconButton label="Refresh folder" className="size-6" onClick={() => void refresh(sourceId)}>
              <RefreshCw size={14} className={cn(reading && 'animate-spin')} />
            </IconButton>
          )}
          {source && (
            <IconButton
              label="Close folder"
              className="size-6"
              onClick={() => {
                close()
                queryClient.removeQueries({ queryKey: ['runs-index'] }) // its index goes with it
              }}
            >
              <X size={14} />
            </IconButton>
          )}
        </div>
        <div className="flex gap-2">
          <Button variant={source ? 'default' : 'primary'} className="flex-1" onClick={openFolder}>
            <FolderOpen size={16} />
            Open folder
          </Button>
          <IconButton label="Search" shortcut="search" className="border border-edge" onClick={search}>
            <Search size={16} />
          </IconButton>
          <IconButton label="Shortcuts" shortcut="help" className="border border-edge" onClick={showHelp}>
            <Keyboard size={16} />
          </IconButton>
        </div>
      </div>
    </div>
  )

  if (narrow)
    return drawer ? (
      <>
        <div className="fade fixed inset-0 z-40 bg-black/40" onClick={() => setDrawer(false)} />
        <aside
          aria-label="Sidebar"
          className="fade fixed inset-y-0 left-0 z-40 flex w-[min(320px,calc(100vw-48px))] border-r border-line bg-panel shadow-float select-none"
        >
          {body}
        </aside>
      </>
    ) : null

  return (
    <aside
      className={cn(
        // However wide it was dragged, it leaves the page 30rem.
        'relative flex max-w-[max(12.5rem,calc(100vw-30rem))] flex-none border-r border-line bg-panel select-none',
        !dragging && 'transition-[width] duration-200 ease-out',
      )}
      style={{ width: collapsed ? RAIL_WIDTH : width }}
    >
      <div
        role="separator"
        tabIndex={0}
        aria-orientation="vertical"
        aria-label="Resize sidebar: arrows resize, Enter folds"
        aria-valuenow={collapsed ? RAIL_WIDTH : width}
        title="Drag to resize, double-click to reset"
        onKeyDown={keyResize}
        onPointerDown={(e) => {
          e.preventDefault()
          e.currentTarget.setPointerCapture(e.pointerId)
          left.current = e.currentTarget.parentElement!.getBoundingClientRect().left
          setDragging(true)
          document.body.style.cursor = 'col-resize'
        }}
        onPointerMove={drag}
        onPointerUp={stopDrag}
        onPointerCancel={stopDrag}
        onDoubleClick={() => {
          setCollapsed(false)
          setWidth(DEFAULT_WIDTH)
        }}
        className={cn(
          'group absolute inset-y-0 -right-1 z-10 w-2 cursor-col-resize touch-none focus-visible:outline-offset-0',
          'after:absolute after:inset-y-0 after:left-[3px] after:w-0.5 after:transition-colors hover:after:bg-edge',
          dragging && 'after:bg-fg',
        )}
      />
      {collapsed ? (
        <div className="fade flex w-full flex-col items-center gap-1 overflow-hidden pb-3">
          {/* In the same row as the open sidebar's fold button, so the toggle doesn't move. */}
          <div className="flex h-14 flex-none items-center">
            <IconButton label="Unfold sidebar" shortcut="sidebar" side="right" onClick={toggle}>
              <PanelLeftOpen size={16} />
            </IconButton>
          </div>
          {TABS.map(({ key, label, href, icon: Icon }) => (
            <Tooltip key={key} label={label} side="right">
              <a
                href={href()}
                aria-label={label}
                aria-current={key === active ? 'page' : undefined}
                className={cn(iconButton, key === active && 'bg-fg text-bg hover:bg-fg')}
              >
                <Icon size={16} />
              </a>
            </Tooltip>
          ))}
          {rail.length > 0 && <div className="my-1 h-px w-6 bg-line" />}
          {rail.map(({ label, icon: Icon, onClick, shortcut }) => (
            <IconButton key={label} label={label} shortcut={shortcut} side="right" onClick={onClick}>
              <Icon size={16} />
            </IconButton>
          ))}
          <span className="flex-1" />
          <IconButton label="Search" shortcut="search" side="right" onClick={search}>
            <Search size={16} />
          </IconButton>
          <IconButton label={folderLabel} side="right" onClick={openFolder}>
            <FolderOpen size={16} />
          </IconButton>
          <IconButton label="Shortcuts" shortcut="help" side="right" onClick={showHelp}>
            <Keyboard size={16} />
          </IconButton>
          <IconButton label={themeLabel} shortcut="theme" side="right" onClick={toggleTheme}>
            {themeIcon}
          </IconButton>
        </div>
      ) : (
        body
      )}
    </aside>
  )
}
