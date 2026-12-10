import type { Episode, Topology } from '@/data/types'
import type { P } from './geometry'
import { CHIP_H, chipWidth } from './pick'

/** Half a device tile's side. */
export const HALF = 20
export const TILE = HALF * 2
export const CARD = { w: 230, h: 130 }
/** How far an org's frame reaches past its devices' centres. The auto layout keeps other devices out of it. */
export const FRAME_PAD = { l: 84, r: 84, t: 96, b: 60 }
/** An org's header: its agent's chip, this far in from the frame's top-left corner. */
export const HEADER_IN = 14
/** How tall an org frame's header is: its agent's chip with HEADER_IN above and below. It is the band that moves the org. */
export const HEADER_H = 2 * HEADER_IN + CHIP_H
/**
 * With its team in it, an org has this much more room on top, between its header and its agents' tags,
 * for the lines to their managers. The auto layout keeps a strip this tall above every frame free.
 */
export const TEAM_HEADER = 80
/** With its team in it, an org has this much more room at the bottom, for the operator's name under each device. */
export const OWNER_LINE = 16
/** Below this zoom, each org collapses into one card. */
export const COLLAPSE_AT = 0.38
/** Room left at the canvas's edges when fitting. */
export const FIT_EDGE = 24

/**
 * The zoom that fits a box, given its width and height ratios to the room. It never magnifies past
 * 1.4, and a fit just under COLLAPSE_AT is raised to it, cropping the edges: the cards are for
 * networks far too big for the screen. The canvas does not raise it past an org's frame.
 */
export function fitZoom(...ratios: number[]): number {
  const k = Math.min(1.4, ...ratios)
  return k < COLLAPSE_AT && k >= COLLAPSE_AT * 0.7 ? COLLAPSE_AT : k
}

/**
 * Each device's org as the zoomed-out view shows it: its own, or, for an org-less device whose links
 * all go to one org (a subscriber on a base station), that org, so it folds into the org's card.
 * The customer and service stay as they are, as the ends of the traffic.
 */
export function viewOrgs(t: Topology): Map<string, string | null> {
  const own = new Map(t.devices.map((d) => [d.id, d.org]))
  const peers = new Map<string, Set<string | null>>()
  const add = (a: string, b: string) => {
    if (!peers.has(a)) peers.set(a, new Set())
    peers.get(a)!.add(own.get(b) ?? null)
  }
  for (const l of t.links) {
    add(l.a.node, l.b.node)
    add(l.b.node, l.a.node)
  }
  return new Map(
    t.devices.map((d) => {
      if (d.org || d.id === t.customer || d.id === t.service) return [d.id, d.org]
      const ps = [...(peers.get(d.id) ?? [])]
      return [d.id, ps.length === 1 ? ps[0] : null]
    }),
  )
}

export interface Frame {
  x: number
  y: number
  w: number
  h: number
  cx: number
  cy: number
}

export const box = (x: number, y: number, w: number, h: number): Frame => ({ x, y, w, h, cx: x + w / 2, cy: y + h / 2 })

/** Whether frame `b` lies wholly inside `f`. */
export const within = (b: Frame, f: Frame) =>
  b.x >= f.x && b.y >= f.y && b.x + b.w <= f.x + f.w && b.y + b.h <= f.y + f.h

/** A frame at least `w` wide, grown evenly on both sides. */
export const widen = (f: Frame, w: number): Frame => (f.w >= w ? f : box(f.cx - w / 2, f.y, w, f.h))

/**
 * The box around an org's devices, with room on top for its agent's chip, which it is at least as wide
 * as. `teams`: an org with a team gets TEAM_HEADER more on top, for the team drawn inside it, and
 * OWNER_LINE more at the bottom.
 */
export function frames(ep: Episode, pos: Map<string, P>, teams = false): Map<string, Frame> {
  const out = new Map<string, Frame>()
  for (const org of ep.topology.orgs) {
    const ps = ep.topology.devices
      .filter((d) => d.org === org)
      .map((d) => pos.get(d.id))
      .filter((p): p is P => !!p)
    if (!ps.length) continue
    const team = teams && ep.agents.some((a) => a.org === org && a.manager)
    const x = Math.min(...ps.map((p) => p.x)) - FRAME_PAD.l
    const y = Math.min(...ps.map((p) => p.y)) - FRAME_PAD.t - (team ? TEAM_HEADER : 0)
    const w = Math.max(...ps.map((p) => p.x)) + FRAME_PAD.r - x
    const h = Math.max(...ps.map((p) => p.y)) + FRAME_PAD.b + (team ? OWNER_LINE : 0) - y
    const own = ep.agents.some((a) => a.org === org && !a.manager)
    out.set(org, widen(box(x, y, w, h), own ? chipWidth(org) + 2 * HEADER_IN : 0))
  }
  return out
}

/** How far a frame was dragged out past what its devices and agents need, on its left, right and bottom. */
export interface Grow {
  l: number
  r: number
  b: number
}

export const grown = (f: Frame, g: Grow | undefined): Frame => (g ? box(f.x - g.l, f.y, f.w + g.l + g.r, f.h + g.b) : f)
