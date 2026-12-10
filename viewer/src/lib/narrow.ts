import { useSyncExternalStore } from 'react'

/** Below Tailwind's `md`: a phone, or a window as narrow as one. */
const QUERY = '(max-width: 767px)'

// Made once; outside a browser (the tests) there is none, and the screen counts as wide.
const media = typeof matchMedia === 'function' ? matchMedia(QUERY) : null
const subscribe = (cb: () => void) => {
  media?.addEventListener('change', cb)
  return () => media?.removeEventListener('change', cb)
}
const isNarrow = () => media?.matches ?? false

/** True on a narrow screen, where the sidebar is a drawer and panes overlay the canvas. */
export const useNarrow = () => useSyncExternalStore(subscribe, isNarrow)
