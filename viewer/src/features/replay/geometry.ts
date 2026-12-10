export interface P {
  x: number
  y: number
}
/** A box to route between: centre and half sizes. */
export interface Box extends P {
  hx: number
  hy: number
}
export interface Seg {
  p0: P
  c1: P
  c2: P
  p1: P
}

/**
 * The one curve between two boxes. Links, packets, and the ✕ all use it, so motion
 * follows the drawn link exactly. It leaves and enters at box edges, horizontally
 * when the boxes are side by side, vertically when stacked.
 */
export function seg(a: Box, b: Box): Seg {
  const dx = b.x - a.x
  const dy = b.y - a.y
  if (Math.abs(dx) >= Math.abs(dy)) {
    const s = Math.sign(dx) || 1
    const p0 = { x: a.x + s * a.hx, y: a.y }
    const p1 = { x: b.x - s * b.hx, y: b.y }
    const m = (p0.x + p1.x) / 2
    return { p0, p1, c1: { x: m, y: p0.y }, c2: { x: m, y: p1.y } }
  }
  const s = Math.sign(dy) || 1
  const p0 = { x: a.x, y: a.y + s * a.hy }
  const p1 = { x: b.x, y: b.y - s * b.hy }
  const m = (p0.y + p1.y) / 2
  return { p0, p1, c1: { x: p0.x, y: m }, c2: { x: p1.x, y: m } }
}

export const segD = (s: Seg) => `M ${s.p0.x} ${s.p0.y} C ${s.c1.x} ${s.c1.y}, ${s.c2.x} ${s.c2.y}, ${s.p1.x} ${s.p1.y}`

export function bez(s: Seg, t: number): P {
  const u = 1 - t
  return {
    x: u * u * u * s.p0.x + 3 * u * u * t * s.c1.x + 3 * u * t * t * s.c2.x + t * t * t * s.p1.x,
    y: u * u * u * s.p0.y + 3 * u * u * t * s.c1.y + 3 * u * t * t * s.c2.y + t * t * t * s.p1.y,
  }
}

export const mid = (s: Seg) => bez(s, 0.5)

/** A route sampled into a polyline with cumulative lengths, to place things along it by fraction. */
export interface Route {
  pts: P[]
  cum: number[]
  length: number
  d: string
}

/** Route through box centres; with `stopBefore`, cut on the last link that many px before the last box. */
export function route(boxes: Box[], stopBefore = 0): Route {
  const pts: P[] = [boxes[0]]
  let d = `M ${boxes[0].x} ${boxes[0].y}`
  for (let i = 1; i < boxes.length; i++) {
    const s = seg(boxes[i - 1], boxes[i])
    pts.push(s.p0)
    d += ` L ${s.p0.x} ${s.p0.y} C ${s.c1.x} ${s.c1.y}, ${s.c2.x} ${s.c2.y}, ${s.p1.x} ${s.p1.y}`
    const last = i === boxes.length - 1
    for (let k = 1; k <= 24; k++) pts.push(bez(s, k / 24))
    if (!(last && stopBefore)) {
      pts.push(boxes[i])
      d += ` L ${boxes[i].x} ${boxes[i].y}`
    }
  }
  const cum = [0]
  for (let i = 1; i < pts.length; i++)
    cum.push(cum[i - 1] + Math.hypot(pts[i].x - pts[i - 1].x, pts[i].y - pts[i - 1].y))
  let length = cum[cum.length - 1]
  if (stopBefore) {
    const lastLink =
      boxes.length > 1
        ? (() => {
            const s = seg(boxes[boxes.length - 2], boxes[boxes.length - 1])
            return Math.hypot(s.p1.x - s.p0.x, s.p1.y - s.p0.y)
          })()
        : 0
    length = Math.max(0, length - Math.min(stopBefore, lastLink * 0.45))
  }
  return { pts, cum, length, d }
}

export function along(r: Route, f: number): P {
  const target = Math.max(0, Math.min(1, f)) * r.length
  let i = 1
  while (i < r.cum.length - 1 && r.cum[i] < target) i++
  const a = r.pts[i - 1]
  const b = r.pts[i]
  const span = r.cum[i] - r.cum[i - 1] || 1
  const k = (target - r.cum[i - 1]) / span
  return { x: a.x + (b.x - a.x) * k, y: a.y + (b.y - a.y) * k }
}

export const arc = (a: P, b: P, bend: number) =>
  `M${a.x} ${a.y} Q ${(a.x + b.x) / 2} ${(a.y + b.y) / 2 - bend} ${b.x} ${b.y}`
export const onArc = (a: P, b: P, bend: number, t: number): P => {
  const c = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 - bend }
  const u = 1 - t
  return { x: u * u * a.x + 2 * u * t * c.x + t * t * b.x, y: u * u * a.y + 2 * u * t * c.y + t * t * b.y }
}

/** A curve as a route, to place things along it by length. */
export function segRoute(s: Seg): Route {
  const n = 24
  const pts = Array.from({ length: n + 1 }, (_, i) => bez(s, i / n))
  const cum = [0]
  for (let i = 1; i < pts.length; i++)
    cum.push(cum[i - 1] + Math.hypot(pts[i].x - pts[i - 1].x, pts[i].y - pts[i - 1].y))
  return { pts, cum, length: cum[n], d: segD(s) }
}

export const reverse = (s: Seg): Seg => ({ p0: s.p1, c1: s.c2, c2: s.c1, p1: s.p0 })

/**
 * Where a wire meets a box, on the side facing `p`, and that side's outward direction. On the top or
 * bottom side it meets it `at` along (0 the left end, 1 the right); on the left or right, in the middle.
 */
export function facing(b: Box, p: P, at = 0.5): { e: P; n: P } {
  const dx = p.x - b.x
  const dy = p.y - b.y
  if (Math.abs(dy) - b.hy > Math.abs(dx) - b.hx) {
    const s = Math.sign(dy) || 1
    return { e: { x: b.x - b.hx + 2 * b.hx * at, y: b.y + s * b.hy }, n: { x: 0, y: s } }
  }
  const s = Math.sign(dx) || 1
  return { e: { x: b.x + s * b.hx, y: b.y }, n: { x: s, y: 0 } }
}

/** Whether box `o` holds point `p`, grown by `pad` on every side. */
export const holds = (o: Box, p: P, pad = 0) => Math.abs(p.x - o.x) <= o.hx + pad && Math.abs(p.y - o.y) <= o.hy + pad

/** How far a point lies outside a box (0 inside it), by the larger of the two axes. */
export const outside = (p: P, b: Box) => Math.max(0, Math.abs(p.x - b.x) - b.hx, Math.abs(p.y - b.y) - b.hy)

/** How many of a curve's samples fall in any of the boxes, each grown by `pad`: 0 when it runs clear of them all. */
export function hits(s: Seg, boxes: Box[], pad = 3): number {
  let c = 0
  for (let i = 1; i < 32; i++) {
    const p = bez(s, i / 32)
    if (boxes.some((b) => holds(b, p, pad))) c++
  }
  return c
}

export const unit = (v: P): P => {
  const l = Math.hypot(v.x, v.y) || 1
  return { x: v.x / l, y: v.y / l }
}

/**
 * Where something `ease` of the way along a route sits, `aside` to the right of it: between where it
 * is `clear[0]` off box `a` at the start and `clear[1]` off box `b` at the end. On a line too short for
 * both, the clearances shrink with it, so the thing still travels. Null when no stretch clears both.
 */
export function spot(
  route: Route,
  a: Box,
  b: Box,
  ease: number,
  aside: number,
  clear: readonly [number, number],
): P | null {
  const at = (t: number) => {
    const p = along(route, t)
    const q0 = along(route, t - 0.02)
    const q1 = along(route, t + 0.02)
    const u = unit({ x: q1.x - q0.x, y: q1.y - q0.y })
    return { x: p.x - u.y * aside, y: p.y + u.x * aside }
  }
  // At most half the line, so the other half is left to travel.
  const k = Math.min(1, route.length / (2 * (clear[0] + clear[1])))
  const ts = route.cum.map((c) => c / (route.length || 1))
  const t0 = ts.find((t) => outside(at(t), a) >= clear[0] * k)
  const t1 = ts.findLast((t) => outside(at(t), b) >= clear[1] * k)
  return t0 !== undefined && t1 !== undefined && t1 > t0 ? at(t0 + (t1 - t0) * ease) : null
}

/** The box round a curve's last `len` units. */
export function tail(s: Seg, len: number): Box {
  const r = segRoute(s)
  const pts = r.pts.filter((_, i) => r.length - r.cum[i] <= len)
  const xs = pts.map((p) => p.x)
  const ys = pts.map((p) => p.y)
  const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)]
  return { x: (x0 + x1) / 2, y: (y0 + y1) / 2, hx: (x1 - x0) / 2, hy: (y1 - y0) / 2 }
}
