import type { Episode } from '@/data/types'
import { box, frames, grown, HEADER_H, HEADER_IN, widen, type Frame, type Grow } from './frame'
import { bez, hits, seg, type Box, type P, type Seg } from './geometry'
import { chipWidth, TAG_H, tagWidth } from './pick'
import { orgChips, placed, teamAgents, tileArea, tileBox, toBox, type Placement } from './team'

/** Between neighbouring tags in a row. */
const GAP = 10
/** From one row's bottom to the next row's top: where the lines between them run, with room for a message. */
const ROW_GAP = 28
const PITCH = TAG_H + ROW_GAP
/** How far the first row sits in from the org's chip, so the lines down to it read as a tree. */
const INDENT = 18
/** From the chart's last row to the top of the devices under it, for the wires between them. */
const CLEAR = 30
/** The bottom of an org's chip, from its frame's top. */
const CHIP_BOTTOM = HEADER_H - HEADER_IN
/**
 * How much a frame may widen on each side so that its first layer fits on one row: the auto layout
 * leaves more than twice this between orgs.
 */
const SPARE = 24
/** Between the chart and a link that crosses its frame's header. */
const PAD = 12

/** A stretch of x, from its left end to its right. */
type Span = [number, number]

/** A part of the chart: an agent's tag with its team under it. `rows`: each of its rows' ends, from its left. */
interface Block {
  rows: Span[]
  place(x: number, y: number, out: Map<string, Frame>): void
}

const right = (rows: Span[]) => Math.max(0, ...rows.map((r) => r[1]))
const shift = (rows: Span[], dx: number): Span[] => rows.map(([lo, hi]) => [lo + dx, hi + dx])

/**
 * Blocks side by side, each as far left as its rows allow without touching the ones before it, so a
 * narrow tag can sit over a wide team's edge: where each starts, and the rows they make together.
 */
function pack(bs: Block[]) {
  const rows: Span[] = []
  const at = bs.map((b, i) => {
    const x = i ? Math.max(...b.rows.map(([lo], d) => (rows[d] ? rows[d][1] + GAP - lo : -Infinity))) : 0
    b.rows.forEach(([lo, hi], d) => (rows[d] = [rows[d]?.[0] ?? x + lo, x + hi]))
    return x
  })
  const m = Math.min(...rows.map((r) => r[0]))
  return { at: at.map((x) => x - m), rows: shift(rows, -m) }
}

/** Blocks side by side in one row, each block's rows under it. */
function row(bs: Block[]) {
  const p = pack(bs)
  return { rows: p.rows, spots: bs.map((b, i) => ({ b, x: p.at[i], depth: 0 })), list: false }
}

/** Blocks one under another, each from the left, so the line to each can run down the channel left of them. */
function list(bs: Block[]) {
  const rows: Span[] = []
  const spots = bs.map((b) => {
    const s = { b, x: 0, depth: rows.length }
    rows.push(...b.rows)
    return s
  })
  return { rows, spots, list: true }
}

/**
 * Blocks in one row when it fits in `max`; else one under another, as a list (see `channelLine`),
 * so no line to a later one crosses an earlier one's tag.
 */
const stack = (bs: Block[], max: number) => (bs.length > 1 && right(pack(bs).rows) > max ? list(bs) : row(bs))

/**
 * How far a team listed under its manager sits in from the manager's tag: past where an idle tag
 * begins (it is drawn narrower than it is laid out), so the line down the channel left of the team
 * leaves the manager and clears every tag in the list.
 */
const NEST = INDENT + (tagWidth('', 'waiting') - tagWidth('')) / 2

/**
 * An agent's tag and, a row further down per layer, the agents it manages: in one row with the tag
 * centred over it, or, when that is wider than `max`, listed under the tag's left end.
 */
function block(ep: Episode, id: string, max: number): Block {
  const tw = tagWidth(id, 'waiting') // room for the longest state word, so nothing moves as states change
  const kids = (m: number) => ep.agents.filter((a) => a.manager === id).map((a) => block(ep, a.id, m))
  const first = stack(kids(max), max)
  const team = first.list ? list(kids(max - NEST)) : first
  const dx = team.list ? NEST : 0
  const c = !team.list && team.rows.length ? (team.rows[0][0] + team.rows[0][1]) / 2 : tw / 2
  const all: Span[] = [[c - tw / 2, c + tw / 2], ...shift(team.rows, dx)]
  const m = Math.min(...all.map((r) => r[0]))
  return {
    rows: shift(all, -m),
    place(x, y, out) {
      out.set(id, box(x + c - tw / 2 - m, y, tw, TAG_H))
      for (const s of team.spots) s.b.place(x - m + dx + s.x, y + (1 + s.depth) * PITCH, out)
    },
  }
}

/**
 * The org chart's line from a manager down to an agent it manages: out of the manager's bottom (spread
 * along it towards the agent, so its team's lines part there) into the top of the agent's tag. Between
 * two dragged side by side, the plain curve between their sides.
 */
export function chartLine(up: Box, down: Box): Seg {
  if (down.y - down.hy < up.y + up.hy + 6) return seg(up, down)
  const spread = Math.max(0, up.hx - 10)
  const p0 = { x: up.x + Math.max(-spread, Math.min(spread, (down.x - up.x) / 2)), y: up.y + up.hy }
  const p1 = { x: down.x, y: down.y - down.hy }
  const m = (p0.y + p1.y) / 2
  return { p0, c1: { x: p0.x, y: m }, c2: { x: p1.x, y: m }, p1 }
}

/**
 * The line from a manager down the channel left of its listed team into the left side of an agent's
 * tag, so it passes none of the tags listed before it; null when the tag starts too near the
 * manager's left end for a channel.
 */
export function channelLine(up: Box, down: Box): Seg | null {
  const x = up.x - up.hx + 8
  const p1 = { x: down.x - down.hx, y: down.y }
  if (p1.x < x + 6 || p1.y < up.y + up.hy + 6) return null
  return { p0: { x, y: up.y + up.hy }, c1: { x, y: p1.y }, c2: { x, y: p1.y }, p1 }
}

/**
 * Each team agent's line up to its manager: from the manager's bottom into the top of the tag, or,
 * for a team listed in several rows, down the channel left of it, whichever runs through fewer of
 * the other agents. A tag is drawn as wide as its state word makes it, so a line meets it where it
 * is at its narrowest.
 */
export function reportLines(ep: Episode, p: Placement): Map<string, Seg> {
  const at = (id: string, f: Frame): Box => {
    const b = toBox(f)
    return p.tags.has(id) ? { ...b, hx: Math.min(b.hx, tagWidth(id) / 2) } : b
  }
  const marks = [...p.chips, ...p.tags]
  const out = new Map<string, Seg>()
  for (const a of teamAgents(ep)) {
    const up = placed(p, a.manager!)
    const down = placed(p, a.id)
    if (!up || !down) continue
    const others = marks.filter(([id]) => id !== a.id && id !== a.manager).map(([, f]) => toBox(f))
    const [u, d] = [at(a.manager!, up), at(a.id, down)]
    const plain = chartLine(u, d)
    const channel = channelLine(u, d)
    const rows = new Set(
      teamAgents(ep)
        .filter((b) => b.manager === a.manager)
        .map((b) => p.tags.get(b.id)?.y),
    )
    const lines = channel ? (rows.size > 1 ? [channel, plain] : [plain, channel]) : [plain]
    out.set(
      a.id,
      lines.reduce((best, s) => (hits(s, others, 2) < hits(best, others, 2) ? s : best)),
    )
  }
  return out
}

/** Where links cross the band from y0 to y1 between x0 and x1: for each that does, the x it spans there. */
function crossings(ep: Episode, pos: Map<string, P>, y0: number, y1: number, x0: number, x1: number): Span[] {
  const out: Span[] = []
  for (const l of ep.topology.links ?? []) {
    const a = pos.get(l.a.node)
    const b = pos.get(l.b.node)
    if (!a || !b) continue
    const s = seg(tileBox(a), tileBox(b))
    const xs = Array.from({ length: 65 }, (_, i) => bez(s, i / 64))
      .filter((p) => p.y >= y0 && p.y <= y1 && p.x > x0 && p.x < x1)
      .map((p) => p.x)
    if (xs.length) out.push([Math.min(...xs), Math.max(...xs)])
  }
  return out
}

/** The leftmost x from `lo` where `w` fits before `hi`, `PAD` clear of every span; `lo` when none is. */
function slot(spans: Span[], lo: number, hi: number, w: number): number {
  let x = lo
  for (const [a, b] of [...spans].sort((p, q) => p[0] - q[0])) {
    if (b + PAD <= x) continue
    if (a - PAD >= x + w) break
    x = b + PAD
  }
  return x + w <= hi ? x : lo
}

/**
 * The org chart, for a run with teams: the network inside each org stays flat, and the org's team is a small tree in
 * its frame's header, under the org's own chip: a row of tags per layer, each manager centred over the
 * agents it manages. A first layer too wide for its frame widens it a little, and past that is listed
 * one under another (and so is any team too wide for the frame). The frame grows upward until the chart
 * clears every device under it of its org or of none (hosts fanned above its switches), but never past
 * another org's frame, and the chart moves right of any link that crosses the header. `grow` is what
 * the user dragged the frame out, added after the frame's own widening so that only the dragged edge
 * moves, and the room it gives can let a list unwrap.
 */
export function chartLayout(ep: Episode, pos: Map<string, P>, grow: Record<string, Grow> = {}): Placement {
  const F = new Map<string, Frame>()
  const tags = new Map<string, Frame>()
  const heads = new Map<string, P>()
  const team = teamAgents(ep)
  const base = frames(ep, pos, true)
  const orgOf = new Map(ep.topology.devices.map((d) => [d.id, d.org]))
  for (const [org, f0] of base) {
    const mine = team.filter((a) => a.org === org)
    // At least as wide as its widest tag, which no wrapping makes narrower.
    const need = 2 * HEADER_IN + INDENT + Math.max(0, ...mine.map((a) => tagWidth(a.id, 'waiting')))
    let f = widen(f0, need)
    // The chart's first layer: the org's team agents whose manager is not in the same team.
    const top = mine.filter((a) => !mine.some((m) => m.id === a.manager))
    if (!top.length) {
      F.set(org, grown(f, grow[org]))
      continue
    }
    const room = (f: Frame) => f.w - 2 * HEADER_IN - INDENT
    const whole = right(pack(top.map((a) => block(ep, a.id, Infinity))).rows)
    f = grown(widen(f, Math.min(whole, room(f) + 2 * SPARE) + 2 * HEADER_IN + INDENT), grow[org])
    const chart = stack(
      top.map((a) => block(ep, a.id, room(f))),
      room(f),
    )
    // A team listed deeper than the frame is wide widens it, so no tag sticks out.
    f = widen(f, right(chart.rows) + 2 * HEADER_IN + INDENT)
    const h = chart.rows.length * PITCH
    // Never up past the bottom of another org's frame above it.
    const ceiling = Math.max(
      -Infinity,
      ...[...base]
        .map(([o, g]) => (o === org ? null : grown(g, grow[o])))
        .filter((g): g is Frame => !!g && g.y + g.h <= f0.y && g.x < f.x + f.w && f.x < g.x + g.w)
        .map((g) => g.y + g.h + PAD),
    )
    // Up until the chart clears the top of every device of its own or of no org under it.
    for (let y = f.y; ;) {
      const under = [...pos]
        .filter(([id]) => (orgOf.get(id) ?? org) === org)
        .map(([, p]) => tileArea(p))
        .filter((b) => b.y + b.hy > y && Math.abs(b.x - f.cx) < f.w / 2)
      const t = Math.max(ceiling, Math.min(...under.map((b) => b.y - b.hy)) - CLEAR - h - CHIP_BOTTOM)
      if (t >= y) break
      f = box(f.x, t, f.w, f.y + f.h - t)
      y = t
    }
    const own = ep.agents.find((a) => a.org === org && !a.manager)
    const w = Math.max(own ? chipWidth(own.id) : 0, INDENT + right(chart.rows))
    const across = crossings(ep, pos, f.y + HEADER_IN, f.y + CHIP_BOTTOM + h, f.x, f.x + f.w)
    const x = slot(across, f.x + HEADER_IN, f.x + f.w - HEADER_IN, w)
    heads.set(org, { x, y: f.y + HEADER_IN })
    for (const s of chart.spots) s.b.place(x + INDENT + s.x, f.y + CHIP_BOTTOM + ROW_GAP + s.depth * PITCH, tags)
    F.set(org, f)
  }
  const chips = orgChips(ep, F)
  for (const a of ep.agents) {
    const c = chips.get(a.id)
    const at = !a.manager && a.org ? heads.get(a.org) : undefined
    if (c && at) chips.set(a.id, box(at.x, at.y, c.w, c.h))
  }
  return { F, chips, tags }
}
