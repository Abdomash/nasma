import type { Agent, Episode } from '@/data/types'
import { box, frames, grown, HALF, HEADER_IN, type Frame, type Grow } from './frame'
import type { Box, P } from './geometry'
import { CHIP_H, chipWidth } from './pick'

/** The agents of teams: every agent that has a manager. An org's own agent keeps its chip on the org's frame. */
export const teamAgents = (ep: Episode) => ep.agents.filter((a) => a.manager)
export const hasTeams = (ep: Episode) => ep.agents.some((a) => a.manager)

/** The agent that operates a device: in a team the one it is listed under, else its org's own, else the one over every org. */
export function operator(ep: Episode, device: string): Agent | undefined {
  const org = ep.topology.devices.find((d) => d.id === device)?.org
  return (
    ep.agents.find((a) => a.manager && a.nodes?.includes(device)) ??
    (org ? ep.agents.find((a) => a.org === org && !a.manager) : undefined) ??
    ep.agents.find((a) => !a.org)
  )
}

/**
 * Where the orgs and their agents go: the org chart for a run with teams (`chartLayout`), else
 * `plainLayout`. Whatever moves an agent changes it here, and everything drawn from it follows.
 */
export interface Placement {
  /** Each org's frame. */
  F: Map<string, Frame>
  /** The agents drawn as a chip (a robot, the org's marker, the name): the box each takes. */
  chips: Map<string, Frame>
  /** The team agents, drawn as a tag (a robot and the short name): the box each takes. */
  tags: Map<string, Frame>
}

/** The pair a message or reporting line joins, either way round. */
export const pairKey = (a: string, b: string) => [a, b].sort().join('>')

/** The box an agent takes in a placement: its chip or its tag. */
export const placed = (p: Placement, id: string): Frame | undefined => p.chips.get(id) ?? p.tags.get(id)
export const toBox = (f: Frame): Box => ({ x: f.cx, y: f.cy, hx: f.w / 2, hy: f.h / 2 })

/** A device's tile. */
export const tileBox = (p: P): Box => ({ ...p, hx: HALF, hy: HALF })
/** A device's tile with its name under it, as a box for lines and marks to keep off. */
export const tileArea = (p: P): Box => ({ x: p.x, y: p.y + 7, hx: HALF + 4, hy: HALF + 11 })

/** Every agent's chip and tag. */
export const agentMarks = (p: Placement): Frame[] => [...p.chips.values(), ...p.tags.values()]

/** What lines, wires and dragged agents keep clear of: every device, and every agent's chip and tag but those `skip` names. */
export const obstacles = (p: Placement, pos: Map<string, P>, skip: (id: string) => boolean = () => false): Box[] => [
  ...[...pos.values()].map(tileArea),
  ...[...p.chips, ...p.tags].filter(([id]) => !skip(id)).map(([, f]) => toBox(f)),
]

/** The top-left of all the frames, which an agent over every org sits above. */
export function overAll(F: Map<string, Frame>): P | null {
  if (!F.size) return null
  const fs = [...F.values()]
  return { x: Math.min(...fs.map((f) => f.x)), y: Math.min(...fs.map((f) => f.y)) }
}

/** Each org's own agent at the top-left of its frame; an agent over every org above them all. */
export function orgChips(ep: Episode, F: Map<string, Frame>): Map<string, Frame> {
  const chips = new Map<string, Frame>()
  const top = overAll(F)
  for (const a of ep.agents.filter((a) => !a.manager)) {
    const f = a.org ? F.get(a.org) : undefined
    const at = f
      ? { x: f.x + HEADER_IN, y: f.y + HEADER_IN }
      : !a.org && top && { x: top.x + HEADER_IN, y: top.y - 70 - CHIP_H / 2 }
    if (at) chips.set(a.id, box(at.x, at.y, chipWidth(a.id), CHIP_H))
  }
  return chips
}

/** The placement of a run without teams: each org's frame round its devices, its agent's chip in the header. */
export const plainLayout = (ep: Episode, pos: Map<string, P>, grow: Record<string, Grow> = {}): Placement => {
  const F = new Map([...frames(ep, pos)].map(([org, f]) => [org, grown(f, grow[org])]))
  return { F, chips: orgChips(ep, F), tags: new Map() }
}
