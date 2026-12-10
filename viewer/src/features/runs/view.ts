import { create } from 'zustand'
import type { Filters, Sort } from './list'

const KEY = 'nasma-runs-view'

interface Saved {
  open: string[]
  hideControls: boolean
  sort: Sort
  filters: Filters
  openFolders: string[]
}
const saved = (): Partial<Saved> => {
  try {
    const s = JSON.parse(sessionStorage.getItem(KEY) ?? '{}') as Partial<Saved>
    // Lists become sets, so anything else left there (by an older version, or a hand) would throw.
    const list = (x: unknown) => (Array.isArray(x) ? x : undefined)
    return { ...s, open: list(s.open), openFolders: list(s.openFolders), sort: s.sort === 'name' ? 'name' : 'run' }
  } catch {
    return {}
  }
}

interface RunsView {
  /** Open scenarios, as `<experiment key>/<scenario>`: one per experiment. */
  open: Set<string>
  hideControls: boolean
  /** The sidebar's experiments: their order, the filters on, and the folders open. */
  sort: Sort
  filters: Filters
  openFolders: Set<string>
  toggle(row: string): void
  expand(row: string): void
  setHideControls(h: boolean): void
  setSort(s: Sort): void
  setFilters(f: Filters): void
  setFolder(folder: string, open: boolean): void
}

/**
 * How the runs page is set out: which scenario is open, the filter, and the sidebar's
 * list. It outlives the page, so going to a replay and back finds the same rows open (and survives
 * a reload in the tab).
 */
export const useRunsView = create<RunsView>((set, get) => {
  const s = saved()
  return {
    open: new Set(s.open ?? []),
    hideControls: s.hideControls ?? false,
    sort: s.sort ?? 'run',
    filters: s.filters ?? {},
    openFolders: new Set(s.openFolders ?? []),
    toggle: (row) => {
      const open = new Set(get().open)
      if (!open.delete(row)) {
        // One open scenario per experiment: opening one closes the other.
        const exp = row.slice(0, row.lastIndexOf('/') + 1)
        for (const o of open) if (o.slice(0, o.lastIndexOf('/') + 1) === exp) open.delete(o)
        open.add(row)
      }
      set({ open })
    },
    expand: (row) => {
      if (!get().open.has(row)) get().toggle(row)
    },
    setHideControls: (hideControls) => set({ hideControls }),
    setSort: (sort) => set({ sort }),
    // A filter set to any is no filter: its key goes.
    setFilters: (f) => set({ filters: Object.fromEntries(Object.entries(f).filter(([, v]) => v)) }),
    setFolder: (folder, open) => {
      const openFolders = new Set(get().openFolders)
      if (open) openFolders.add(folder)
      else openFolders.delete(folder)
      set({ openFolders })
    },
  }
})

// Every change is remembered for the tab.
useRunsView.subscribe(({ open, hideControls, sort, filters, openFolders }) => {
  const saved: Saved = { open: [...open], hideControls, sort, filters, openFolders: [...openFolders] }
  try {
    sessionStorage.setItem(KEY, JSON.stringify(saved))
  } catch {
    /* not remembered past this page */
  }
})
