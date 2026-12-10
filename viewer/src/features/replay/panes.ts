import { create } from 'zustand'
import { useNarrow } from '@/lib/narrow'
import { read, write } from '@/lib/storage'

export const EVENTS_MIN = 272
const EVENTS_MAX = 560
const clamp = (w: number) => Math.round(Math.min(EVENTS_MAX, Math.max(EVENTS_MIN, w)))

interface Panes {
  eventsOpen: boolean
  eventsWidth: number
  legend: boolean
  toggleEvents(): void
  setEventsWidth(w: number, remember?: boolean): void
  toggleLegend(): void
  /** On a narrow screen both start hidden, and that choice is not remembered. */
  narrowEvents: boolean
  narrowLegend: boolean
}

/** The replay's docked panes: the events column (folded or not, and its width) and the legend. Remembered. */
export const usePanes = create<Panes>((set, get) => ({
  eventsOpen: read('nasma-events') !== 'folded',
  eventsWidth: clamp(Number(read('nasma-events-width')) || 336),
  legend: read('nasma-legend') !== 'hidden',
  toggleEvents: () => {
    write('nasma-events', get().eventsOpen ? 'folded' : 'open')
    set({ eventsOpen: !get().eventsOpen })
  },
  setEventsWidth: (w, remember = true) => {
    const eventsWidth = clamp(w)
    if (remember) write('nasma-events-width', String(eventsWidth))
    set({ eventsWidth })
  },
  toggleLegend: () => {
    write('nasma-legend', get().legend ? 'hidden' : 'shown')
    set({ legend: !get().legend })
  },
  narrowEvents: false,
  narrowLegend: false,
}))

/** The panes as this screen has them: a phone's own choice, or the remembered one. */
export function useShownPanes() {
  const narrow = useNarrow()
  const p = usePanes()
  if (!narrow)
    return {
      narrow,
      eventsOpen: p.eventsOpen,
      legend: p.legend,
      toggleEvents: p.toggleEvents,
      toggleLegend: p.toggleLegend,
    }
  return {
    narrow,
    eventsOpen: p.narrowEvents,
    legend: p.narrowLegend,
    toggleEvents: () => usePanes.setState({ narrowEvents: !usePanes.getState().narrowEvents }),
    toggleLegend: () => usePanes.setState({ narrowLegend: !usePanes.getState().narrowLegend }),
  }
}
