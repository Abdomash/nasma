import { useEffect, useSyncExternalStore } from 'react'
import { read, write } from '@/lib/storage'

export type Theme = 'dark' | 'light'

const KEY = 'nasma-theme'
const media = window.matchMedia('(prefers-color-scheme: dark)')

const stored = (): Theme | null => {
  const t = read(KEY)
  return t === 'dark' || t === 'light' ? t : null
}

/** A choice made here; until then the system's theme applies. */
let chosen = stored()

/** The theme shown. index.html applies the same rule before the first paint. */
const current = (): Theme => chosen ?? (media.matches ? 'dark' : 'light')

const listeners = new Set<() => void>()
const notify = () => listeners.forEach((l) => l())
media.addEventListener('change', notify)

function subscribe(l: () => void) {
  listeners.add(l)
  return () => listeners.delete(l)
}

/** Switch to the other theme and remember it; the system's changes no longer apply after that. */
export function toggleTheme() {
  chosen = current() === 'dark' ? 'light' : 'dark'
  write(KEY, chosen) // private mode: switched for this visit only
  notify()
}

export function useTheme(): Theme {
  const theme = useSyncExternalStore(subscribe, current)
  useEffect(() => {
    document.documentElement.classList.toggle('dark', theme === 'dark')
  }, [theme])
  return theme
}
