import { useEffect } from 'react'

/** The window title names the page: `Architecture · Docs · NASMA`. */
export function useTitle(...parts: (string | null | undefined)[]) {
  const title = [...parts.filter(Boolean), 'NASMA'].join(' · ')
  useEffect(() => {
    document.title = title
  }, [title])
}
