import { useEffect, useRef, useState } from 'react'

/** Puts `text` on the clipboard; false when the browser refuses (an http origin, a denied permission). */
export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    return false
  }
}

/** Copies, then for a moment labels the result ('Copied', 'Copy failed') instead of `label`. */
export function useCopy(label: string) {
  const [state, setState] = useState<'copied' | 'failed'>()
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined)
  useEffect(() => () => clearTimeout(timer.current), [])
  const copy = async (text: string) => {
    setState((await copyText(text)) ? 'copied' : 'failed')
    clearTimeout(timer.current) // a second copy restarts the moment
    timer.current = setTimeout(() => setState(undefined), 1200)
  }
  return {
    copied: state === 'copied',
    label: state === 'copied' ? 'Copied' : state === 'failed' ? 'Copy failed' : label,
    copy,
  }
}
