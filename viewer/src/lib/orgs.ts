/**
 * Organizations: each gets a hue and a marker shape, assigned in the order orgs are first seen
 * (topology order). Six hues, none shared with status; the shape steps on once the hues run out,
 * so the first 36 orgs are each a different pair, and the shape alone tells the first six apart
 * in greyscale.
 */
import { useSyncExternalStore } from 'react'

const order: string[] = []
const HUES = 6
const listeners = new Set<() => void>()

export const SHAPES = ['circle', 'square', 'diamond', 'triangle', 'hexagon', 'pentagon'] as const
export type Shape = (typeof SHAPES)[number] | 'ring'

export function registerOrgs(orgs: string[]) {
  const before = order.length
  for (const o of orgs) if (!order.includes(o)) order.push(o)
  if (order.length !== before) listeners.forEach((l) => l())
}

/** Re-render when orgs are registered, so a marker drawn before its topology loaded takes its own colour. */
const subscribe = (l: () => void) => {
  listeners.add(l)
  return () => {
    listeners.delete(l)
  }
}
const orgCount = () => order.length
export const useOrgOrder = () => useSyncExternalStore(subscribe, orgCount)

/** Agents that are not one org's (the native treatment's single agent) are drawn in the text colour. */
export const ALL_ORGS = 'all'

/** An org's place in the palette: its topology order, or, before the topology loads, one from its name. */
function slot(org: string): number {
  const i = order.indexOf(org)
  if (i >= 0) return i
  let h = 0
  for (const ch of org) h = (h * 31 + ch.charCodeAt(0)) >>> 0
  return h % HUES
}

export function orgVar(org: string | null | undefined): string {
  if (!org) return 'var(--dim)'
  if (org === ALL_ORGS) return 'var(--fg)'
  return `var(--o${(slot(org) % HUES) + 1})`
}

export function orgShape(org: string | null | undefined): Shape {
  if (!org || org === ALL_ORGS) return 'ring'
  const i = slot(org)
  return SHAPES[(i + Math.floor(i / HUES)) % SHAPES.length]
}

/** An agent's org: its own, `all` for an agent over every org; a non-agent id is taken as an org name. */
export function agentOrg(agents: { id: string; org: string | null }[], id: string | null | undefined): string | null {
  const a = agents.find((x) => x.id === id)
  return a ? (a.org ?? ALL_ORGS) : (id ?? null)
}

/** An agent's colour: its org's, or the text colour for an agent over every org. */
export const agentColor = (agents: { id: string; org: string | null }[], id: string | null | undefined) =>
  orgVar(agentOrg(agents, id))

/** The marker's outline in a 12-unit box, centred on 6,6. */
export function shapePath(shape: Shape): string {
  switch (shape) {
    case 'square':
      return 'M1.5 1.5h9v9h-9z'
    case 'diamond':
      return 'M6 0.5 11.5 6 6 11.5 0.5 6z'
    case 'triangle':
      return 'M6 0.75 11.5 10.75h-11z'
    case 'hexagon':
      return 'M3 1h6l3 5-3 5H3L0 6z'
    case 'pentagon':
      return 'M6 0.5l5.5 4-2.1 6.75H2.6L0.5 4.5z'
    default:
      return 'M6 0.75a5.25 5.25 0 1 1 0 10.5a5.25 5.25 0 1 1 0-10.5z'
  }
}
