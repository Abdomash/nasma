import { describe, expect, it } from 'vitest'
import type { Agent } from '@/data/types'
import { channelLine, chartLayout, chartLine, reportLines } from './chart'
import { frames, HALF, HEADER_IN, within } from './frame'
import { bez, hits } from './geometry'
import { TAG_H, tagWidth } from './pick'
import { agent, at, episode } from './test-utils'
import { agentMarks, placed, tileArea, toBox } from './team'

// ran's own agent manages west (which manages c1 and c2) and east (which manages c3).
const team = [
  agent('ran', null, []),
  agent('ran/west', 'ran', []),
  agent('ran/west/c1', 'ran/west', ['g1']),
  agent('ran/west/c2', 'ran/west', ['g2']),
  agent('ran/east', 'ran', []),
  agent('ran/east/c3', 'ran/east', ['g3']),
]
const wide = at({ g1: [0, 0], g2: [300, 0], g3: [800, 0] })
// The same team, two layers deeper under c1.
const deep = [...team, agent('ran/west/c1/d1', 'ran/west/c1', ['g1']), agent('ran/west/c1/d1/e1', 'ran/west/c1/d1', [])]
// fabric's own agent manages probe and core, which manages f1-agent and f2-agent (SMALL's fabric).
const fabric = [
  agent('ran', null, []),
  agent('ran/probe', 'ran', ['g1']),
  agent('ran/core', 'ran', []),
  agent('ran/core/f1-agent', 'ran/core', ['g1']),
  agent('ran/core/f2-agent', 'ran/core', ['g2']),
]
const pair = at({ g1: [0, 0], g2: [184, 0] })
const chart = (agents: Agent[], ps = wide, grow = {}) => chartLayout(episode(agents, [...ps.keys()]), ps, grow)
const tagOf = (t: ReturnType<typeof chart>, id: string) => t.tags.get(id)!

describe('chartLayout', () => {
  it('puts the team under the org chip, one row per layer', () => {
    const t = chart(team)
    const chip = t.chips.get('ran')!
    const [west, east, c1, c2, c3] = ['ran/west', 'ran/east', 'ran/west/c1', 'ran/west/c2', 'ran/east/c3'].map((id) =>
      tagOf(t, id),
    )
    expect(west.y).toBe(east.y)
    expect(west.y).toBeGreaterThan(chip.y + chip.h)
    expect(c1.y).toBe(c2.y)
    expect(c1.y).toBe(c3.y)
    expect(c1.y - west.y).toBe(c3.y - east.y) // the same pitch under every manager
    expect(c1.y).toBeGreaterThan(west.y + TAG_H)
  })

  it('centres each manager over the agents it manages', () => {
    const t = chart(team)
    const [west, c1, c2] = ['ran/west', 'ran/west/c1', 'ran/west/c2'].map((id) => tagOf(t, id))
    expect(west.cx).toBeCloseTo((c1.x + c2.x + c2.w) / 2)
    expect(tagOf(t, 'ran/east').cx).toBeCloseTo(tagOf(t, 'ran/east/c3').cx)
    expect(west.x).toBeGreaterThan(t.chips.get('ran')!.x) // indented under the chip
  })

  it('wraps a row too wide for its frame, keeping every tag inside it', () => {
    const many = [agent('ran', null, []), ...[1, 2, 3, 4, 5, 6].map((i) => agent(`ran/cluster-${i}`, 'ran', ['g1']))]
    const narrow = at({ g1: [0, 0], g2: [200, 0] })
    const t = chart(many, narrow)
    const f = t.F.get('ran')!
    const ys = new Set([...t.tags.values()].map((b) => b.y))
    expect(ys.size).toBeGreaterThan(1)
    for (const b of t.tags.values()) expect(within(b, f)).toBe(true)
    // Dragged wider, the frame has room to unwrap them.
    const out = chart(many, narrow, { ran: { l: 0, r: 800, b: 0 } })
    expect(new Set([...out.tags.values()].map((b) => b.y)).size).toBe(1)
  })

  it('lists a team too wide for its frame, each line clear of the tags before it', () => {
    const ids = [1, 2, 3, 4, 5, 6].map((i) => `cluster-${i}`)
    for (const agents of [
      [agent('ran', null, []), ...ids.map((i) => agent(`ran/${i}`, 'ran', ['g1']))],
      // A manager under the org's own agent, with a team that does not fit under it either.
      [
        agent('ran', null, []),
        agent('ran/west', 'ran', []),
        ...ids.map((i) => agent(`ran/west/${i}`, 'ran/west', ['g1'])),
      ],
    ]) {
      const ps = at({ g1: [0, 0] })
      const t = chart(agents, ps)
      const f = t.F.get('ran')!
      for (const b of agentMarks(t)) expect(within(b, f)).toBe(true)
      const lines = reportLines(episode(agents, [...ps.keys()]), t)
      expect(lines.size).toBe(agents.length - 1)
      for (const [id, s] of lines) {
        const up = agents.find((a) => a.id === id)!.manager
        const others = [...t.chips, ...t.tags].filter(([o]) => o !== id && o !== up).map(([, b]) => toBox(b))
        expect(hits(s, others, 0)).toBe(0)
      }
    }
  })

  it("runs a channel line down the manager's left and into the tag's left side", () => {
    const up = { x: 100, y: 0, hx: 60, hy: 14 }
    const s = channelLine(up, { x: 120, y: 200, hx: 40, hy: 9 })!
    expect(s.p0).toEqual({ x: 48, y: 14 })
    expect(s.p1).toEqual({ x: 80, y: 200 })
    expect(bez(s, 0.5).x).toBeLessThan(60) // down the channel, then across
    expect(channelLine(up, { x: 80, y: 200, hx: 40, hy: 9 })).toBeNull() // no room left of the tag
  })

  it('moves only the dragged edge of a frame that widened itself for its first layer', () => {
    const f0 = chart(fabric, pair).F.get('ran')!
    for (const r of [10, 30, 200]) {
      const f = chart(fabric, pair, { ran: { l: 0, r, b: 0 } }).F.get('ran')!
      expect(f.x).toBeCloseTo(f0.x)
      expect(f.x + f.w).toBeCloseTo(f0.x + f0.w + r)
    }
    const l = chart(fabric, pair, { ran: { l: 30, r: 0, b: 0 } }).F.get('ran')!
    expect(l.x + l.w).toBeCloseTo(f0.x + f0.w)
  })

  it("grows upward no further than the bottom of another org's frame above it", () => {
    const ps = at({ k1: [100, -300], g1: [0, 0], g2: [300, 0] })
    const ep = episode([...deep, agent('core', null, [])], [...ps.keys()])
    ep.topology.orgs.push('core')
    ep.topology.devices[0].org = 'core'
    const t = chartLayout(ep, ps)
    const core = t.F.get('core')!
    const ran = t.F.get('ran')!
    expect(ran.y).toBeGreaterThanOrEqual(core.y + core.h)
    expect(ran.y).toBeLessThan(frames(ep, ps, true).get('ran')!.y) // it still grew
  })

  it('grows its frame upward only when the chart needs more room than the header has', () => {
    const ep = (agents: Agent[]) => episode(agents, [...wide.keys()])
    const base = frames(ep(team), wide, true).get('ran')!
    expect(chart([agent('ran', null, []), agent('ran/c1', 'ran', ['g1'])]).F.get('ran')!.y).toBe(base.y) // one layer fits
    const t = chart(deep)
    const f = t.F.get('ran')!
    expect(f.y).toBeLessThan(base.y)
    expect(f.y + f.h).toBe(base.y + base.h) // the bottom stays
    const e1 = tagOf(t, 'ran/west/c1/d1/e1')
    expect(e1.y + e1.h).toBeLessThanOrEqual(0 - HALF - 24) // clear of the devices under it
    expect(t.chips.get('ran')!.y).toBe(f.y + HEADER_IN)
  })

  it('keeps a first layer that nearly fits on one row, widening its frame a little', () => {
    const t = chart(fabric, pair)
    const [probe, core, f1, f2] = ['ran/probe', 'ran/core', 'ran/core/f1-agent', 'ran/core/f2-agent'].map((id) =>
      tagOf(t, id),
    )
    expect(core.y).toBe(probe.y) // siblings stay on one row
    expect(f1.y).toBe(f2.y)
    expect(f1.y).toBeGreaterThan(core.y)
    expect(core.cx).toBeCloseTo((f1.x + f2.x + f2.w) / 2) // over its team, which reaches under probe
    expect(f1.x).toBeLessThan(probe.x + probe.w)
    const f = t.F.get('ran')!
    const f0 = frames(episode(fabric, [...pair.keys()]), pair, true).get('ran')!
    expect(f.w - f0.w).toBeLessThanOrEqual(48)
    for (const b of agentMarks(t)) expect(within(b, f)).toBe(true)
  })

  it('grows over a device of no org above its own, so the chart clears it and its name', () => {
    const ps = at({ h1: [0, -190], g1: [0, 0], g2: [300, 0] })
    const ep = episode(
      [agent('ran', null, []), agent('ran/west', 'ran', []), agent('ran/west/c1', 'ran/west', ['g1'])],
      [...ps.keys()],
    )
    ep.topology.devices[0].org = null
    const t = chartLayout(ep, ps)
    const host = tileArea(ps.get('h1')!)
    for (const b of agentMarks(t)) expect(b.y + b.h).toBeLessThan(host.y - host.hy)
    expect(t.F.get('ran')!.y).toBeLessThan(host.y - host.hy)
  })

  it('moves the chart right of a link that crosses the header', () => {
    // A link from x1 far above comes down into g1, through where the header would start.
    const ps = at({ x1: [-60, -700], g1: [0, 0], g2: [600, 0] })
    const ep = episode(team, [...ps.keys()], [['x1', 'g1']])
    ep.topology.devices[0].org = null
    const t = chartLayout(ep, ps)
    const f = t.F.get('ran')!
    const chip = t.chips.get('ran')!
    expect(chip.x).toBeGreaterThan(f.x + HEADER_IN)
    expect(chip.y).toBe(f.y + HEADER_IN)
    const link = { ...ps.get('x1')!, hx: HALF, hy: HALF }
    const s = { p0: link, c1: link, c2: ps.get('g1')!, p1: ps.get('g1')! } // near enough: straight
    for (const b of agentMarks(t))
      for (let i = 0; i <= 64; i++) {
        const p = bez(s, i / 64)
        if (p.y > b.y && p.y < b.y + b.h) expect(p.x < b.x || p.x > b.x + b.w).toBe(true)
      }
  })

  it('is at least as wide as its widest tag', () => {
    const t = chart(
      [agent('ran', null, []), agent('ran/an-agent-with-a-very-long-name', 'ran', ['g1'])],
      at({ g1: [0, 0] }),
    )
    expect(within(tagOf(t, 'ran/an-agent-with-a-very-long-name'), t.F.get('ran')!)).toBe(true)
  })

  it("runs a line out of the manager's bottom into the top of the tag under it", () => {
    const t = chart(team)
    const up = toBox(placed(t, 'ran/west')!)
    const down = toBox(placed(t, 'ran/west/c2')!)
    const s = chartLine(up, down)
    expect(s.p0.y).toBe(up.y + up.hy)
    expect(s.p0.x).toBeGreaterThan(up.x) // parted towards the agent
    expect(s.p0.x).toBeLessThan(up.x + up.hx)
    expect(s.p1).toEqual({ x: down.x, y: down.y - down.hy })
  })

  it("leaves an idle manager's tag from under it, as narrow as it is drawn", () => {
    const t = chart(team)
    const west = tagOf(t, 'ran/west')
    const half = tagWidth('ran/west') / 2 // no state word
    for (const id of ['ran/west/c1', 'ran/west/c2']) {
      const p0 = reportLines(episode(team, [...wide.keys()]), t).get(id)!.p0
      expect(Math.abs(p0.x - west.cx)).toBeLessThan(half)
      expect(p0.y).toBe(west.y + west.h)
    }
  })
})
