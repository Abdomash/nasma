import type { ComponentType } from 'react'
import { create } from 'zustand'

/**
 * What a query searches: everything, or one kind, picked by its first character (see `MODES` in
 * model.ts). `:` (this episode) only on the replay.
 */
export type Mode = 'all' | 'docs' | 'runs' | 'episode'

interface PaletteState {
  open: boolean
  mode: Mode
  q: string
  /** The palette itself, once its chunk is here (hotkey.ts loads it). */
  Palette?: ComponentType
  /** Open, scoped to `mode`, with nothing typed. */
  show(mode?: Mode): void
  close(): void
  set(mode: Mode, q: string): void
}

/** The ⌘K palette's state. Eager and tiny: the palette itself loads at idle or on the first open. */
export const usePalette = create<PaletteState>((set) => ({
  open: false,
  mode: 'all',
  q: '',
  show: (mode = 'all') => set({ open: true, mode, q: '' }),
  close: () => set({ open: false }),
  set: (mode, q) => set({ mode, q }),
}))
