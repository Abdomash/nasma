import { describe, expect, it } from 'vitest'
import type { Topology } from '@/data/types'
import {
  layoutFile,
  layoutJSON,
  noAgents,
  parseLayout,
  readLayoutFile,
  staleLayouts,
  LAYOUT_VERSION,
  type Layout,
} from './layout'

describe('saved layouts', () => {
  it('reads back what was saved', () => {
    const l: Layout = {
      devices: new Map([['g1', { x: 1, y: 2 }]]),
      agents: { chart: { 'ran/west': { x: 3, y: 4 } }, plain: { ran: { x: 5, y: 6 } } },
      frames: { ran: { l: 0, r: 7, b: 8 } },
    }
    expect(parseLayout(layoutJSON(l))).toEqual(l)
  })

  it('reads nothing from nothing or from a broken record', () => {
    expect(parseLayout(null)).toBeNull()
    expect(parseLayout('{')).toBeNull()
    expect(parseLayout('{"devices":{}}')).toEqual({ devices: new Map(), agents: noAgents(), frames: {} })
  })

  it('finds the layouts saved under an older version, and only those', () => {
    const ks = [
      'nasma-layout:v2:small:a,b',
      'nasma-layout:v6:twin:c',
      `nasma-layout:v${LAYOUT_VERSION}:small:a,b`,
      'nasma-theme',
    ]
    expect(staleLayouts(ks)).toEqual(ks.slice(0, 2))
  })
})

describe('layout files', () => {
  const topo = { name: 'small', orgs: [], links: [], devices: [{ id: 'b' }, { id: 'a' }] } as unknown as Topology
  const l: Layout = { devices: new Map([['a', { x: 1, y: 2 }]]), agents: noAgents(), frames: {} }
  const full: Layout = { ...l, devices: new Map([...l.devices, ['b', { x: 3, y: 4 }]]) }

  it('loads what was saved, for the same topology', () => {
    expect(readLayoutFile(layoutFile(topo, full), topo)).toEqual(full)
  })

  it('refuses another topology, or a file that is not a layout', () => {
    const other = { ...topo, devices: [{ id: 'a' }] } as unknown as Topology
    expect(readLayoutFile(layoutFile(other, full), topo)).toMatch(/for small, with other devices/)
    expect(readLayoutFile('{"devices":{}}', topo)).toMatch(/not a NASMA layout/)
    expect(readLayoutFile('{', topo)).toMatch(/not a NASMA layout/)
  })

  it('refuses a layout it could not draw', () => {
    const file = (o: object) => JSON.stringify({ ...JSON.parse(layoutFile(topo, full)), ...o })
    expect(readLayoutFile(layoutFile(topo, full), topo)).toEqual(full)
    expect(readLayoutFile(file({ devices: { a: { x: 1, y: 2 } } }), topo)).toMatch(/device b/)
    expect(readLayoutFile(file({ devices: { a: { x: 1, y: 2 }, b: { x: 'far', y: 0 } } }), topo)).toMatch(/device b/)
    expect(readLayoutFile(file({ devices: { a: { x: 1, y: 2 }, b: { x: 1, y: null } } }), topo)).toMatch(/device b/)
    expect(
      readLayoutFile(file({ devices: { a: { x: 1, y: 2 }, b: { x: 1, y: 2 }, z: { x: 0, y: 0 } } }), topo),
    ).toMatch(/device z/)
    expect(readLayoutFile(file({ agents: { chart: { ran: { x: 1 } }, plain: {} } }), topo)).toMatch(/agent ran/)
    expect(readLayoutFile(file({ agents: [] }), topo)).toMatch(/agents/)
    expect(readLayoutFile(file({ frames: { ran: { l: -1, r: 0, b: 0 } } }), topo)).toMatch(/frame ran/)
  })
})
