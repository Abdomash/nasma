// Small episodes for the layout tests: one org, `ran`, unless the test says otherwise.
import type { Agent, Episode } from '@/data/types'
import type { P } from './geometry'

/** An agent: its org is the first part of its id. */
export const agent = (id: string, manager: string | null, nodes: string[], below: string[] = []): Agent => ({
  id,
  org: id.split('/')[0],
  manager,
  nodes,
  below,
  access: 'read',
  finishedAt: null,
})

/** Devices at x, y. */
export const at = (places: Record<string, [number, number]>) =>
  new Map<string, P>(Object.entries(places).map(([id, [x, y]]) => [id, { x, y }]))

/** An episode of these agents, with these devices in org `ran`, and these links between them. */
export const episode = (agents: Agent[], devices: string[], links: [string, string][] = []) =>
  ({
    agents,
    topology: {
      orgs: ['ran'],
      devices: devices.map((id) => ({ id, org: 'ran' as string | null, kind: 'switch', role: '', label: id })),
      links: links.map(([a, b]) => ({ id: [a, b].sort().join('|'), a: { node: a }, b: { node: b } })),
    },
  }) as unknown as Episode
