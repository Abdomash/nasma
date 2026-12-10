/**
 * What the user changes by hand on top of a view's placement: devices and orgs moved, frames dragged
 * bigger, and agents dragged elsewhere. Agents are kept relative to their org's devices, so moving an
 * org carries them along, and resizing its frame or a view growing it leaves them where they are.
 */
import type { Episode } from '@/data/types'
import { chartLayout } from './chart'
import { box, viewOrgs, within, type Frame, type Grow } from './frame'
import type { Box, P } from './geometry'
import type { Layout, Picture } from './layout'
import { hasTeams, obstacles, overAll, placed, plainLayout, type Placement } from './team'

/** The edge or corner of a frame being dragged: left, right, bottom, or bottom-right. */
export type Edge = 'l' | 'r' | 'b' | 'rb'

/** A frame's growth after dragging `edge` by dx, dy: never below none, so a frame never gets smaller than it needs. */
export function resize(g: Grow | undefined, edge: Edge, dx: number, dy: number): Grow {
  const { l, r, b } = g ?? { l: 0, r: 0, b: 0 }
  return {
    l: edge === 'l' ? Math.max(0, l - dx) : l,
    r: edge.includes('r') ? Math.max(0, r + dx) : r,
    b: edge.includes('b') ? Math.max(0, b + dy) : b,
  }
}

/**
 * What an agent's position is kept relative to: the top-left of its org's devices, or for an agent over
 * every org, of all the frames.
 */
export function origin(ep: Episode, pos: Map<string, P>, F: Map<string, Frame>, id: string): P | null {
  const org = ep.agents.find((a) => a.id === id)?.org
  if (!org) return overAll(F)
  const ps = ep.topology.devices.filter((d) => d.org === org && pos.has(d.id)).map((d) => pos.get(d.id)!)
  return ps.length ? { x: Math.min(...ps.map((p) => p.x)), y: Math.min(...ps.map((p) => p.y)) } : null
}

const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(v, hi))

/**
 * Where a dragged mark comes to rest: kept inside `home`, its org's frame, when it started there, and
 * moved off any device or other agent it was dropped on (`blocks`), so it never hides one: to the
 * nearest free place above, below or beside what it covers, still in the frame. Where nothing is free
 * near, it stays where it was dropped.
 */
function land(b: Frame, home: Frame | undefined, blocks: Box[]): Frame {
  const fit = (x: number, y: number): P =>
    home
      ? { x: clamp(x, home.x + 4, home.x + home.w - b.w - 4), y: clamp(y, home.y + 4, home.y + home.h - b.h - 4) }
      : { x, y }
  const on = (p: P) =>
    blocks.find((t) => Math.abs(t.x - p.x - b.w / 2) < t.hx + b.w / 2 && Math.abs(t.y - p.y - b.h / 2) < t.hy + b.h / 2)
  const start = fit(b.x, b.y)
  const far = (p: P) => Math.hypot(p.x - start.x, p.y - start.y)
  const todo = [start]
  const seen = new Set<string>()
  for (let i = 0; i < 64 && todo.length; i++) {
    todo.sort((p, q) => far(p) - far(q))
    const p = todo.shift()!
    const t = on(p)
    if (!t) return box(p.x, p.y, b.w, b.h)
    for (const q of [
      fit(p.x, t.y - t.hy - b.h - 4),
      fit(p.x, t.y + t.hy + 4),
      fit(t.x - t.hx - b.w - 4, p.y),
      fit(t.x + t.hx + 4, p.y),
    ]) {
      const k = `${Math.round(q.x)},${Math.round(q.y)}`
      if (seen.has(k)) continue
      seen.add(k)
      todo.push(q)
    }
  }
  return box(start.x, start.y, b.w, b.h)
}

/** The frame an agent's mark is kept in: its org's, when the mark `b` lies in it. */
function homeOf(ep: Episode, p: Placement, id: string, b: Frame): Frame | undefined {
  const org = ep.agents.find((a) => a.id === id)?.org
  const f = org ? p.F.get(org) : undefined
  return f && within(b, f) ? f : undefined
}

/** A run with teams is drawn as an org chart, and the agents dragged in it are kept apart. */
const picture = (ep: Episode): Picture => (hasTeams(ep) ? 'chart' : 'plain')

/** Where a layout puts the orgs' frames and the agents: the view's placement, with what the user moved and resized. */
export function placement(ep: Episode, l: Layout): Placement {
  const p = (hasTeams(ep) ? chartLayout : plainLayout)(ep, l.devices, l.frames)
  return placeAgents(p, ep, l.devices, l.agents[picture(ep)])
}

/** A placement with the agents the user dragged where they left them (`at`: each mark's top-left from its origin). */
function placeAgents(p: Placement, ep: Episode, pos: Map<string, P>, at: Record<string, P>): Placement {
  if (!Object.keys(at).length) return p
  // What a dragged mark keeps off: the devices, and the agents left where the layout put them.
  const blocks = obstacles(p, pos, (id) => !!at[id])
  const move = (id: string, f: Frame): Frame => {
    const a = at[id]
    const o = a && origin(ep, pos, p.F, id)
    return o ? land(box(o.x + a.x, o.y + a.y, f.w, f.h), homeOf(ep, p, id, f), blocks) : f
  }
  const moved = (m: Map<string, Frame>) => new Map([...m].map(([id, f]) => [id, move(id, f)]))
  return { ...p, chips: moved(p.chips), tags: moved(p.tags) }
}

/** What the user drags: a device, an org (by its header, or its card zoomed out), an agent's mark, or a frame's edge. */
export type Target =
  | { kind: 'device'; id: string }
  | { kind: 'org'; id: string }
  | { kind: 'agent'; id: string }
  | { kind: 'edge'; org: string; edge: Edge }

/**
 * The layout after dragging `t` by dx, dy (world units) from where it was in `l`, placed as `p`. An org
 * moves with the devices folded into its card, which the layout places beside its frame. An agent is
 * kept where it was dragged only in the picture it was dragged in.
 */
export function dragged(l: Layout, p: Placement, ep: Episode, t: Target, dx: number, dy: number): Layout {
  if (t.kind === 'agent') {
    const f = placed(p, t.id)
    const o = origin(ep, l.devices, p.F, t.id)
    if (!f || !o) return l
    const blocks = obstacles(p, l.devices, (id) => id === t.id)
    const b = land(box(f.x + dx, f.y + dy, f.w, f.h), homeOf(ep, p, t.id, f), blocks)
    const pic = picture(ep)
    return { ...l, agents: { ...l.agents, [pic]: { ...l.agents[pic], [t.id]: { x: b.x - o.x, y: b.y - o.y } } } }
  }
  if (t.kind === 'edge') return { ...l, frames: { ...l.frames, [t.org]: resize(l.frames[t.org], t.edge, dx, dy) } }
  const ids = t.kind === 'device' ? [t.id] : [...viewOrgs(ep.topology)].filter(([, o]) => o === t.id).map(([id]) => id)
  const devices = new Map(l.devices)
  for (const id of ids) {
    const q = l.devices.get(id)
    if (q) devices.set(id, { x: q.x + dx, y: q.y + dy })
  }
  return { ...l, devices }
}
