/** Where the wires between agents and devices run: out of one box's side facing the other, round what is in the way. */
import type { Item } from '@/data/types'
import { bez, facing, hits, holds, type Box, type P, type Seg } from './geometry'
import { tileBox } from './team'

const plus = (p: P, v: P, k: number): P => ({ x: p.x + v.x * k, y: p.y + v.y * k })

/** Where a wire comes into a box from its left (-1) or right (1) side. */
const side = (b: Box, sx: number) => ({ e: { x: b.x + sx * b.hx, y: b.y }, n: { x: sx, y: 0 } })

/** A point just off a box's bottom (sy 1) or top (-1), as far towards `p` as half the way there, inside the side. */
const toward = (b: Box, p: P, sy: number): P => {
  const r = Math.max(0, b.hx - 8)
  return { x: b.x + Math.max(-r, Math.min(r, (p.x - b.x) / 2)), y: b.y + sy * (b.hy + 3) }
}

/** Which way a wire runs (see `wireWay`): its curve, the direction its arrowhead points into, and where along it its badge sits. */
export interface Way {
  w: Seg
  n: P
  t: number
}

/**
 * The way of a flowing wire out of one box's side facing the other, into the other's, which an
 * arrowhead points into; from one above the other, out of the upper one's bottom into the lower one's
 * top. `from`/`to` say where along a top or bottom side it leaves and lands otherwise. When that runs
 * through something in `avoid`, it lands at an end of that side or on the box's left or right, and may
 * leave from a side, if that way runs clear; its badge sits where it covers nothing.
 */
export function wireWay(a: Box, b: Box, from: number, to: number, avoid: Box[]): Way {
  const others = avoid.filter((o) => !holds(o, a) && !holds(o, b))
  const starts = [facing(a, b, from), side(a, -1), side(a, 1)]
  const ends = [facing(b, a, to), facing(b, a, 0.08), facing(b, a, 0.92), side(b, -1), side(b, 1)]
  const ways = ends.flatMap((e) =>
    starts.map((s) => {
      const p0 = plus(s.e, s.n, 3)
      const p1 = plus(e.e, e.n, 3)
      const k = Math.max(24, Math.hypot(p1.x - p0.x, p1.y - p0.y) * 0.4)
      const w: Seg = { p0, c1: plus(p0, s.n, k), c2: plus(p1, e.n, k), p1 }
      return { n: e.n, w, hit: hits(w, others) }
    }),
  )
  // One wholly above the other: first try straight down out of the upper one's bottom and into the
  // lower one's top, each end spread along its side towards the other, as the reporting lines part.
  const sy = a.y + a.hy < b.y - b.hy ? 1 : b.y + b.hy < a.y - a.hy ? -1 : 0
  if (sy) {
    const p0 = toward(a, b, sy)
    const p1 = toward(b, a, -sy)
    const m = (p0.y + p1.y) / 2
    const w: Seg = { p0, c1: { x: p0.x, y: m }, c2: { x: p1.x, y: m }, p1 }
    ways.unshift({ n: { x: 0, y: -sy }, w, hit: hits(w, others) })
  }
  // The first way that runs clear of everything; when none does, the direct one.
  const { n, w } = ways.find((c) => !c.hit) ?? ways[0]
  const t = [0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8].find((t) => !others.some((o) => holds(o, bez(w, t), 10))) ?? 0.5
  return { w, n, t }
}

/** The way of each action's wire, from the agent to the device it acts on, out of the agent's side facing it. */
export function actionWays(
  actions: Item[],
  pos: Map<string, P>,
  agentBox: (agent: string) => Box | null,
  /** What the wires keep clear of: devices and agents. */
  avoid: Box[],
): { item: Item; way: Way }[] {
  return actions.flatMap((item) => {
    const from = item.actor ? agentBox(item.actor) : null
    const n = item.node ? pos.get(item.node) : null
    return from && n ? [{ item, way: wireWay(from, tileBox(n), 0.62, 0.5, avoid) }] : []
  })
}
