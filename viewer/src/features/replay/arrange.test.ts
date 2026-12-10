import { describe, expect, it } from 'vitest'
import type { Episode } from '@/data/types'
import { dragged, origin, placement, resize, type Target } from './arrange'
import { chartLayout } from './chart'
import { box, grown, HEADER_IN, within } from './frame'
import { noAgents, type Layout } from './layout'
import type { Box } from './geometry'
import { placed, tileArea, toBox } from './team'
import { agent, at, episode } from './test-utils'

// ran's own agent manages west, which manages c1 (on g1 and g2).
const pos = at({ g1: [0, 0], g2: [100, 0] })
const ep = episode(
  [agent('ran', null, []), agent('ran/west', 'ran', []), agent('ran/west/c1', 'ran/west', ['g1', 'g2'])],
  [...pos.keys()],
)
const overlaps = (a: Box, b: Box) => Math.abs(a.x - b.x) < a.hx + b.hx && Math.abs(a.y - b.y) < a.hy + b.hy
const start: Layout = { devices: pos, agents: noAgents(), frames: {} }
/** The org chart of a layout, with its dragged agents. */
const chart = (l: Layout, e: Episode = ep) => placement(e, l)
const drag = (l: Layout, t: Target, dx: number, dy: number, e: Episode = ep) => dragged(l, chart(l, e), e, t, dx, dy)

describe('resize', () => {
  it('grows the dragged edge and leaves the others', () => {
    expect(resize(undefined, 'r', 30, 50)).toEqual({ l: 0, r: 30, b: 0 })
    expect(resize(undefined, 'l', -30, 0)).toEqual({ l: 30, r: 0, b: 0 }) // dragged left: wider
    expect(resize({ l: 5, r: 10, b: 0 }, 'rb', 20, 40)).toEqual({ l: 5, r: 30, b: 40 })
  })

  it('never makes a frame smaller than it needs', () => {
    expect(resize({ l: 0, r: 30, b: 10 }, 'rb', -100, -100)).toEqual({ l: 0, r: 0, b: 0 })
    expect(resize(undefined, 'l', 100, 0).l).toBe(0)
  })

  it('grows a frame left, right and down, never up', () => {
    expect(grown(box(0, 0, 100, 50), { l: 10, r: 20, b: 30 })).toEqual(box(-10, 0, 130, 80))
    expect(grown(box(0, 0, 100, 50), undefined)).toEqual(box(0, 0, 100, 50))
  })
})

describe('chartLayout with a frame dragged bigger', () => {
  it('keeps the header, with the chart under it, on the left edge', () => {
    const before = chartLayout(ep, pos)
    const after = chartLayout(ep, pos, { ran: { l: 40, r: 60, b: 20 } })
    const [f0, f1] = [before.F.get('ran')!, after.F.get('ran')!]
    expect(f1).toEqual(grown(f0, { l: 40, r: 60, b: 20 }))
    expect(after.chips.get('ran')!.x).toBe(f1.x + HEADER_IN)
    for (const id of ['ran/west', 'ran/west/c1'])
      expect(after.tags.get(id)!.x - f1.x).toBeCloseTo(before.tags.get(id)!.x - f0.x)
  })
})

describe('dragging', () => {
  it('moves one device, and an org with all its devices', () => {
    const two = episode([agent('ran', null, []), agent('core', null, [])], ['g1', 'g2', 'k1'])
    two.topology.orgs.push('core')
    two.topology.devices[2].org = 'core'
    const l = { ...start, devices: at({ g1: [0, 0], g2: [100, 0], k1: [600, 0] }) }
    expect(drag(l, { kind: 'device', id: 'g2' }, 10, 20, two).devices.get('g2')).toEqual({ x: 110, y: 20 })
    const moved = drag(l, { kind: 'org', id: 'ran' }, 10, 20, two).devices
    expect([moved.get('g1'), moved.get('g2'), moved.get('k1')]).toEqual([
      { x: 10, y: 20 },
      { x: 110, y: 20 },
      { x: 600, y: 0 }, // another org's stays
    ])
  })

  it("resizes a frame by its edge, and keeps the frame's agents in it", () => {
    const l = drag(start, { kind: 'edge', org: 'ran', edge: 'rb' }, 200, 150)
    expect(l.frames.ran).toEqual({ l: 0, r: 200, b: 150 })
  })

  it('puts a dragged agent where it was left, relative to its org frame, and carries it along with the org', () => {
    const p = chart(start)
    const tag = p.tags.get('ran/west')!
    const l = drag(start, { kind: 'agent', id: 'ran/west' }, 40, -20)
    expect(placed(chart(l), 'ran/west')).toMatchObject({ x: tag.x + 40, y: tag.y - 20 })
    const there = drag(l, { kind: 'org', id: 'ran' }, 500, -70)
    const b = placed(chart(there), 'ran/west')!
    expect([b.x, b.y]).toEqual([expect.closeTo(tag.x + 540), tag.y - 90])
    expect(chart(l).tags.get('ran/west/c1')).toEqual(p.tags.get('ran/west/c1')) // not dragged
  })

  it("keeps a dragged agent where it was left when its org's frame is resized", () => {
    const l = drag(start, { kind: 'agent', id: 'ran/west' }, 30, 20)
    const b = placed(chart(l), 'ran/west')!
    const wider = drag(l, { kind: 'edge', org: 'ran', edge: 'l' }, -80, 0)
    expect(placed(chart(wider), 'ran/west')).toEqual(b)
  })

  it('keeps an agent dragged in the org chart out of the plain picture', () => {
    const l = drag(start, { kind: 'agent', id: 'ran' }, 30, 20)
    expect(Object.keys(l.agents.chart)).toEqual(['ran'])
    expect(l.agents.plain).toEqual({})
  })

  it("keeps a dragged agent inside its org's frame", () => {
    const f = chart(start).F.get('ran')!
    const l = drag(start, { kind: 'agent', id: 'ran' }, -900, -900)
    const chip = chart(l).chips.get('ran')!
    expect([chip.x, chip.y]).toEqual([f.x + 4, f.y + 4])
  })

  it('moves an agent dropped on a device off it', () => {
    const tag = chart(start).tags.get('ran/west')!
    const g1 = tileArea(pos.get('g1')!)
    const l = drag(start, { kind: 'agent', id: 'ran/west' }, -tag.cx, g1.y - tag.cy)
    const b = toBox(placed(chart(l), 'ran/west')!)
    expect(overlaps(b, g1)).toBe(false)
  })

  it('keeps an agent dragged past the top of its frame off the agents in the header', () => {
    const p = chart(start)
    const tag = p.tags.get('ran/west')!
    const l = drag(start, { kind: 'agent', id: 'ran/west' }, p.chips.get('ran')!.cx - tag.cx, -900)
    const q = chart(l)
    const b = toBox(placed(q, 'ran/west')!)
    expect(within(placed(q, 'ran/west')!, q.F.get('ran')!)).toBe(true)
    for (const [id, f] of [...q.chips, ...q.tags]) if (id !== 'ran/west') expect(overlaps(b, toBox(f))).toBe(false)
  })

  it('moves an agent dropped among tightly packed devices beside them', () => {
    // A column of devices too tight to fit a tag between them.
    const col = at({ g1: [0, 0], g2: [0, 60], g3: [0, 120], g4: [0, 180], g5: [0, 240] })
    const e = episode(
      [agent('ran', null, []), agent('ran/west', 'ran', []), agent('ran/west/c1', 'ran/west', ['g1'])],
      [...col.keys()],
    )
    const l0 = { ...start, devices: col }
    const tag = chart(l0, e).tags.get('ran/west')!
    const l = drag(l0, { kind: 'agent', id: 'ran/west' }, -tag.cx, 120 - tag.cy, e)
    const b = toBox(placed(chart(l, e), 'ran/west')!)
    for (const p of col.values()) expect(overlaps(b, tileArea(p))).toBe(false)
  })

  it('keeps an agent over every org relative to all the frames', () => {
    const F = new Map([
      ['a', box(100, 50, 10, 10)],
      ['b', box(0, 80, 10, 10)],
    ])
    const over = { agents: [{ id: 'boss', org: null }] } as unknown as Episode
    expect(origin(over, pos, F, 'boss')).toEqual({ x: 0, y: 50 })
    expect(origin(over, pos, new Map(), 'boss')).toBeNull()
  })
})
