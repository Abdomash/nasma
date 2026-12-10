import { create } from 'zustand'

/** Whether the `?` sheet of shortcuts is open. */
export const useHelp = create<{ open: boolean; show(): void; set(open: boolean): void }>((set) => ({
  open: false,
  show: () => set({ open: true }),
  set: (open) => set({ open }),
}))
