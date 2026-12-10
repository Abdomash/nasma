import { queryOptions } from '@tanstack/react-query'
import { useEffect } from 'react'
import { queryClient } from '@/app/queries'
import { idle } from '@/lib/idle'
import { usePalette } from './store'

/** The docs index, loaded once (its chunk shares the Markdown with the docs page). */
export const docsIndex = queryOptions({
  queryKey: ['docs-index'],
  queryFn: () => import('@/features/docs/records').then((m) => ({ engine: m.docsEngine(), recs: m.records() })),
  gcTime: Infinity,
})

let loading: Promise<void> | undefined

/**
 * The palette's chunk (MiniSearch), then, at idle, the docs index, so the first open
 * doesn't build it. The shell renders the component from the store once it is here, never through
 * `lazy`: a suspending lazy component is held back about 300 ms, and swapping one for the other
 * later would remount it.
 */
const loadPalette = () =>
  (loading ??= import('./Palette').then(
    (m) => {
      usePalette.setState({ Palette: m.Palette })
      idle(() => void queryClient.prefetchQuery(docsIndex))
    },
    (err: unknown) => {
      // Nothing is shown to close, so close it, and say why: a failure here (a dependency missing
      // after a pull without `pnpm install`, a chunk gone after a deploy) is otherwise invisible.
      // The next open tries again, which helps when offline; a chunk that threw is cached until a reload.
      console.error('The search palette failed to load:', err)
      loading = undefined
      usePalette.setState({ open: false })
    },
  ))

/** The K key, by its letter or, on a layout without one (Russian, Greek), by where it is. */
export const isK = (e: { key: string; code: string }) => e.key.toLowerCase() === 'k' || e.code === 'KeyK'

/**
 * Ctrl/⌘+K opens the palette, from anywhere, even a text field: it is the one search shortcut.
 * Inside the palette the input takes it (it selects the query). The chunk is fetched when the
 * browser is idle, so the first open doesn't wait on the network, or on any open if it hasn't.
 */
export function usePaletteHotkey() {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!isK(e) || !(e.metaKey || e.ctrlKey) || e.altKey || e.shiftKey) return
      e.preventDefault()
      if (!usePalette.getState().open) usePalette.getState().show()
    }
    window.addEventListener('keydown', onKey)
    const unsubscribe = usePalette.subscribe((s) => void (s.open && loadPalette()))
    idle(() => void loadPalette())
    return () => {
      window.removeEventListener('keydown', onKey)
      unsubscribe()
    }
  }, [])
}
