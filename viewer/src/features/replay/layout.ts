import type { Topology } from '@/data/types'
import { keys, read, remove, write } from '@/lib/storage'
import type { Grow } from './frame'
import type { P } from './geometry'

/** One topology's identity for layouts: its name and its devices. */
export const layoutId = (topo: Topology) =>
  `${topo.name}:${topo.devices
    .map((d) => d.id)
    .sort()
    .join(',')}`

/** How a run is drawn: as an org chart when it has teams, else plainly. */
export type Picture = 'chart' | 'plain'

/** No agents dragged, in either picture. */
export const noAgents = (): Layout['agents'] => ({ chart: {}, plain: {} })

/** How a topology is laid out on the canvas: where its devices are, and what the user moved or resized. */
export interface Layout {
  devices: Map<string, P>
  /**
   * The agents the user dragged: each mark's top-left, from its org's devices' top-left (see `origin`).
   * Kept apart for the org chart (`chart`) and the plain picture (`plain`), whose frames differ in height,
   * so a drag in a run with teams leaves the same topology's runs without teams as they were.
   */
  agents: Record<Picture, Record<string, P>>
  /** Per org, how far the user dragged its frame out past what it needs (see `grown`). */
  frames: Record<string, Grow>
}

/**
 * Bump when the auto layout or the saved shape changes: a saved layout holds every device's position,
 * not just the ones dragged, so one saved under an older layout would hide the new one for good.
 */
export const LAYOUT_VERSION = 7
const PREFIX = 'nasma-layout:v'
const keyOf = (topo: Topology) => `${PREFIX}${LAYOUT_VERSION}:${layoutId(topo)}`

/** The layouts saved under an older version, which nothing reads any more. */
export const staleLayouts = (ks: string[]) =>
  ks.filter((k) => k.startsWith(PREFIX) && !k.startsWith(`${PREFIX}${LAYOUT_VERSION}:`))

export const layoutJSON = (l: Layout) =>
  JSON.stringify({ devices: Object.fromEntries(l.devices), agents: l.agents, frames: l.frames })

export function parseLayout(raw: string | null): Layout | null {
  if (!raw) return null
  try {
    const o = JSON.parse(raw)
    return {
      devices: new Map(Object.entries(o.devices ?? {})),
      agents: { ...noAgents(), ...o.agents },
      frames: o.frames ?? {},
    }
  } catch {
    return null
  }
}

/** The layout the user made for a topology, if any. */
export const savedLayout = (topo: Topology) => parseLayout(read(keyOf(topo)))
/** Saves the layout the user made for a topology, and drops any saved under an older version. */
export function saveLayout(topo: Topology, l: Layout) {
  write(keyOf(topo), layoutJSON(l))
  for (const k of staleLayouts(keys())) remove(k)
}
export const clearLayout = (topo: Topology) => remove(keyOf(topo))

/**
 * A layout as a file, to load in another browser or to redraw a published figure: the topology it
 * is for, and the layout version it was made under (a file outlives a version bump, and still
 * holds every device where the user had it).
 */
export const layoutFile = (topo: Topology, l: Layout) =>
  JSON.stringify(
    { nasma: 'layout', version: LAYOUT_VERSION, topology: layoutId(topo), ...JSON.parse(layoutJSON(l)) },
    null,
    2,
  ) + '\n'

/** The layout in a file made by `layoutFile`, or why it cannot be used for this topology. */
export function readLayoutFile(text: string, topo: Topology): Layout | string {
  let o: any = null // eslint-disable-line @typescript-eslint/no-explicit-any
  try {
    o = JSON.parse(text)
  } catch {
    // reported below
  }
  if (o?.nasma !== 'layout') return 'This file is not a NASMA layout.'
  if (o.topology !== layoutId(topo))
    return `This layout is for ${String(o.topology ?? '').split(':')[0] || 'another topology'}, with other devices than ${topo.name}.`
  return invalid(o, topo) ?? parseLayout(text) ?? 'This file is not a NASMA layout.'
}

const isObject = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v)
const finite = (v: unknown) => typeof v === 'number' && Number.isFinite(v)
const isPoint = (v: unknown) => isObject(v) && finite(v.x) && finite(v.y)

/** What in a layout file the canvas could not draw, or null: checked before anything is changed. */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
function invalid(o: any, topo: Topology): string | null {
  if (!isObject(o.devices)) return 'This layout has no devices.'
  for (const d of topo.devices)
    if (!isPoint(o.devices[d.id])) return `This layout has no usable position for device ${d.id}.`
  const known = new Set(topo.devices.map((d) => d.id))
  for (const id of Object.keys(o.devices))
    if (!known.has(id)) return `This layout places device ${id}, which ${topo.name} does not have.`
  const agents = o.agents ?? {}
  if (!isObject(agents)) return 'This layout’s agents are not a map.'
  for (const picture of ['chart', 'plain'] as const) {
    const marks = agents[picture] ?? {}
    if (!isObject(marks)) return `This layout’s agents (${picture}) are not a map.`
    for (const [id, p] of Object.entries(marks))
      if (!isPoint(p)) return `This layout has no usable position for agent ${id}.`
  }
  const frames = o.frames ?? {}
  if (!isObject(frames)) return 'This layout’s frames are not a map.'
  for (const [org, g] of Object.entries(frames))
    if (!isObject(g) || ![g.l, g.r, g.b].every((v) => finite(v) && (v as number) >= 0))
      return `This layout has no usable size for the frame ${org}.`
  return null
}
