import { create } from 'zustand'
import { read, write } from '@/lib/storage'

/** How shortcuts are written here: ⌘ on Apple devices, Ctrl elsewhere. */
export const MOD_KEY = /Mac|iPhone|iPad/.test(navigator.platform) ? '⌘' : 'Ctrl'

export const RAIL_WIDTH = 56
export const DEFAULT_WIDTH = 256
export const MIN_WIDTH = 200
const MAX_WIDTH = 480

const clamp = (w: number) => Math.round(Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, w)))

interface SidebarState {
  /** Folded to the icon rail. */
  collapsed: boolean
  /** Width when open, in px. */
  width: number
  /** On a narrow screen the sidebar is a drawer over the page: open or not, never remembered. */
  drawer: boolean
  setDrawer(open: boolean): void
  toggle(): void
  setCollapsed(collapsed: boolean): void
  /** `remember: false` while dragging, so the width is stored once, when the drag ends. */
  setWidth(width: number, remember?: boolean): void
}

/** The sidebar's fold and width, shared by every page and remembered. */
export const useSidebar = create<SidebarState>((set, get) => ({
  collapsed: read('nasma-sidebar') === 'collapsed',
  width: clamp(Number(read('nasma-sidebar-width')) || DEFAULT_WIDTH),
  drawer: false,
  setDrawer: (drawer) => set({ drawer }),
  toggle: () => get().setCollapsed(!get().collapsed),
  setCollapsed: (collapsed) => {
    write('nasma-sidebar', collapsed ? 'collapsed' : 'open')
    set({ collapsed })
  },
  setWidth: (w, remember = true) => {
    const width = clamp(w)
    if (remember) write('nasma-sidebar-width', String(width))
    set({ width })
  },
}))
