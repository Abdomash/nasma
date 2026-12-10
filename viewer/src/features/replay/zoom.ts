import { Minus, Plus, ScanSearch } from 'lucide-react'

/** The canvas's view: zoom `k`, then a shift in screen pixels. */
export interface View {
  k: number
  tx: number
  ty: number
}

export const MIN_ZOOM = 0.08
export const MAX_ZOOM = 3
/** One press of `+` or `−`, or one click of the zoom buttons. */
export const ZOOM_STEP = 1.25
/** Zoom in, out and fit, with their shortcuts: the canvas's buttons and the timeline's zoom menu. */
export const zoomActions = (onZoom: (f: number) => void, onFit: () => void) =>
  [
    ['zoomIn', 'Zoom in', () => onZoom(ZOOM_STEP), Plus],
    ['zoomOut', 'Zoom out', () => onZoom(1 / ZOOM_STEP), Minus],
    ['fit', 'Fit to view', onFit, ScanSearch],
  ] as const

/** How long a stepped zoom or a fit takes to settle, in ms. */
export const TWEEN_MS = 150

const NOTCH = 1.15
const MAX_JUMP = 1.5
/** A pinch's zoom per pixel of wheel delta. */
const PINCH = 0.012
/** The pixel delta at which a pinch has zoomed one notch; anything larger reads as a notch or more. */
const PINCH_PX = Math.log(NOTCH) / PINCH

/**
 * The zoom factor for one wheel event, and whether it is a step to animate. A trackpad pinch sends
 * small pixel deltas and zooms continuously, up to one notch. A mouse wheel moves in notches, each
 * about 1.15×: about 100 px in most browsers, 3 lines or a page in Firefox. A fast flick never jumps
 * more than 1.5×. The factor only grows with the delta, so a faster pinch never zooms less.
 */
export function wheelZoom(e: { deltaY: number; deltaMode: number }): { f: number; step: boolean } {
  const d = e.deltaY
  if (e.deltaMode === 0 && Math.abs(d) < PINCH_PX) return { f: Math.exp(-d * PINCH), step: false }
  const notches = e.deltaMode === 1 ? d / 3 : e.deltaMode === 2 ? d : Math.sign(d) * Math.max(1, Math.abs(d) / 100)
  const f = NOTCH ** -notches
  return { f: Math.max(1 / MAX_JUMP, Math.min(MAX_JUMP, f)), step: e.deltaMode !== 0 || Math.abs(d) >= 50 }
}

/** The view zoomed by `f` about the screen point `p`, within the zoom limits. */
export function zoomAbout(v: View, p: { x: number; y: number }, f: number): View {
  const k = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, v.k * f))
  return { k, tx: p.x - ((p.x - v.tx) * k) / v.k, ty: p.y - ((p.y - v.ty) * k) / v.k }
}

/**
 * The view a fraction `e` of the way from `a` to `b`. The zoom changes geometrically about the
 * one screen point both views agree on, so a zoom at the pointer keeps the pointer still all the way.
 */
export function tweenView(a: View, b: View, e: number): View {
  const r = b.k / a.k
  if (Math.abs(r - 1) < 1e-6) return { k: b.k, tx: a.tx + (b.tx - a.tx) * e, ty: a.ty + (b.ty - a.ty) * e }
  const p = { x: (b.tx - r * a.tx) / (1 - r), y: (b.ty - r * a.ty) / (1 - r) }
  return zoomAbout(a, p, r ** e)
}

export const easeOut = (f: number) => 1 - (1 - f) ** 3

export const reducedMotion = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false
