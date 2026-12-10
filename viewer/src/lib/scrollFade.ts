/** How far a faded edge reaches, in px. */
export const FADE = 32

/**
 * A ref for a scrolling list (with the `scroll-fade` class): fades its top or bottom edge
 * while there is more to see that way, so it reads as scrollable without a scrollbar.
 */
export function scrollFade(el: HTMLElement | null) {
  if (!el) return
  const update = () => {
    el.style.setProperty('--fade-top', el.scrollTop > 2 ? `${FADE}px` : '0px')
    el.style.setProperty('--fade-bottom', el.scrollTop + el.clientHeight < el.scrollHeight - 2 ? `${FADE}px` : '0px')
  }
  const ro = new ResizeObserver(update)
  // Observing calls `update` once for each element, and again whenever one is resized.
  const observe = () => {
    ro.disconnect() // children since removed are let go
    ro.observe(el)
    for (const c of el.children) ro.observe(c)
  }
  observe()
  // Items added later (another folder's experiments) change the scroll height, not the list's size.
  const mo = new MutationObserver(observe)
  mo.observe(el, { childList: true })
  el.addEventListener('scroll', update, { passive: true })
  return () => {
    el.removeEventListener('scroll', update)
    ro.disconnect()
    mo.disconnect()
  }
}
