import { create } from 'zustand'
import { forget } from '@/data/kept'
import { DirectorySource, StaticSource, type Source } from '@/data/source'
import { remember, type Handle } from './open'
import { linkDemo } from './route'

/** Which folder is open. What is in it is read through queries (see queries.ts). */
interface AppState {
  source: Source | null
  /** Changes on every open, so queries for a reopened folder start fresh. */
  sourceId: number
  /** Open a folder and show its runs; `show: false` opens it without leaving the page. */
  open(src: Source, show?: boolean): void
  /** Close the folder, and forget it for the next visit (the demo, or runs over HTTP, leave the remembered one). */
  close(): void
  /** Last visit's folder, waiting for the user to allow reading it again. */
  remembered: Handle | null
}

export const useApp = create<AppState>((set, get) => ({
  source: null,
  sourceId: 0,
  remembered: null,
  open: (source, show = true) => {
    // First, so what renders for the new folder makes its links for it (the sidebar's Runs link).
    linkDemo(source instanceof StaticSource)
    set({ source, sourceId: get().sourceId + 1, remembered: null })
    if (show && location.hash.replace(/^#\/?/, '').startsWith('docs')) location.hash = '#/'
  },
  close: () => {
    if (get().source instanceof DirectorySource) {
      remember(null)
      void forget()
    }
    linkDemo(false)
    set({ source: null, sourceId: get().sourceId + 1, remembered: null })
  },
}))
