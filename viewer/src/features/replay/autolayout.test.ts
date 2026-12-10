import { describe, expect, it } from 'vitest'
import type { Device, Topology } from '@/data/types'
import { autoLayout } from './autolayout'
import { FRAME_PAD, HALF } from './frame'
import type { P } from './geometry'

/** Room under a tile for its label. */
const LABEL = 16

/** A topology from org-tagged devices and `a-b` links; ids starting with h are hosts. */
function topo(devices: Record<string, string | null>, links: string[], ends: Partial<Topology> = {}): Topology {
  const ds: Device[] = Object.entries(devices).map(([id, org]) => ({
    id,
    org,
    kind: id.startsWith('h') ? 'host' : 'switch',
    role: '',
    label: id,
  }))
  return {
    name: 't',
    orgs: [...new Set(Object.values(devices).filter((o): o is string => !!o))],
    devices: ds,
    links: links.map((l) => {
      const [a, b] = l.split('-')
      return { id: [a, b].sort().join('|'), a: { node: a, port: 1 }, b: { node: b, port: 1 } }
    }),
    ...ends,
  }
}

/** A mobile network like NetFaultBed's: RAN clusters with org-less subscribers, transport, core. */
function mobile(clusters: number, subs: number): Topology {
  const d: Record<string, string | null> = { T1: 'transport', T2: 'transport', C1: 'core', hweb: 'core' }
  const l = ['T1-T2', 'T2-C1', 'C1-hweb']
  for (let c = 0; c < clusters; c++) {
    d[`g${c}`] = 'ran'
    l.push(`g${c}-T${(c % 2) + 1}`)
    for (let b = 0; b < 3; b++) {
      d[`b${c}${b}`] = 'ran'
      l.push(`g${c}-b${c}${b}`)
      if (b) l.push(`b${c}${b - 1}-b${c}${b}`)
      for (let s = 0; s < subs; s++) {
        d[`h${c}${b}${s}`] = null
        l.push(`b${c}${b}-h${c}${b}${s}`)
      }
    }
  }
  return topo(d, l, { customer: 'h000', service: 'hweb' })
}

/** Layout invariants the canvas relies on. */
function check(t: Topology, pos: Map<string, P>) {
  for (const d of t.devices) {
    const p = pos.get(d.id)
    expect(p && Number.isFinite(p.x) && Number.isFinite(p.y), d.id).toBe(true)
  }
  const ids = t.devices.map((d) => d.id)
  for (let i = 0; i < ids.length; i++)
    for (let j = i + 1; j < ids.length; j++) {
      const a = pos.get(ids[i])!
      const b = pos.get(ids[j])!
      // A tile with its label is about 64 x 80.
      expect(Math.abs(a.x - b.x) >= 64 || Math.abs(a.y - b.y) >= 80, `${ids[i]} on ${ids[j]}`).toBe(true)
    }
  // No device's tile or label reaches into another org's frame, so frames never overlap either.
  for (const org of t.orgs) {
    const ps = t.devices.filter((d) => d.org === org).map((d) => pos.get(d.id)!)
    if (!ps.length) continue
    const x0 = Math.min(...ps.map((p) => p.x)) - FRAME_PAD.l
    const x1 = Math.max(...ps.map((p) => p.x)) + FRAME_PAD.r
    const y0 = Math.min(...ps.map((p) => p.y)) - FRAME_PAD.t
    const y1 = Math.max(...ps.map((p) => p.y)) + FRAME_PAD.b
    for (const d of t.devices)
      if (d.org !== org) {
        const p = pos.get(d.id)!
        const into = p.x + HALF > x0 && p.x - HALF < x1 && p.y + HALF + LABEL > y0 && p.y - HALF < y1
        expect(into, `${d.id} reaches into ${org}`).toBe(false)
      }
  }
}

/** A random topology from a seed: a few orgs, some org-less hosts, a connected core plus extra links. */
function random(seed: number): Topology {
  let s = seed
  const rnd = () => (s = (s * 1103515245 + 12345) % 2147483648) / 2147483648
  const n = 3 + Math.floor(rnd() * 40)
  const orgs = 1 + Math.floor(rnd() * 5)
  const d: Record<string, string | null> = {}
  const l: string[] = []
  for (let i = 0; i < n; i++) {
    const host = rnd() < 0.3
    const id = `${host ? 'h' : 's'}${i}`
    d[id] = rnd() < 0.7 ? `o${Math.floor(rnd() * orgs)}` : null
    if (i) l.push(`${Object.keys(d)[Math.floor(rnd() * i)]}-${id}`)
  }
  const ids = Object.keys(d)
  for (let k = 0; k < n / 4; k++) {
    const a = ids[Math.floor(rnd() * n)]
    const b = ids[Math.floor(rnd() * n)]
    if (a !== b) l.push(`${a}-${b}`)
  }
  return topo(d, l, { customer: ids[0], service: ids[n - 1] })
}

describe('autoLayout', () => {
  it('keeps orgs apart and subscribers beside their base station', async () => {
    const t = mobile(4, 3)
    const pos = await autoLayout(t)
    check(t, pos)
    for (const l of t.links)
      if (l.b.node.startsWith('h') && l.b.node !== 'hweb') {
        const a = pos.get(l.a.node)!
        const b = pos.get(l.b.node)!
        expect(Math.hypot(a.x - b.x, a.y - b.y), l.id).toBeLessThan(300)
      }
  })

  it('is deterministic', async () => {
    const t = mobile(3, 2)
    expect([...(await autoLayout(t))]).toEqual([...(await autoLayout(t))])
  })

  it('handles odd inputs', async () => {
    expect((await autoLayout(topo({}, []))).size).toBe(0)
    const cases = [
      topo({ a: null }, []),
      topo({ a: null, b: null, c: null, h1: null }, ['a-b', 'b-c', 'c-h1']),
      // Two parts, a device with no links, and no customer or service.
      topo({ a: 'x', b: 'x', c: 'y', d: 'y', e: null }, ['a-b', 'c-d']),
      // A link to an unknown device and a customer that doesn't exist.
      topo({ a: 'x', b: 'y' }, ['a-b', 'b-zz'], { customer: 'nope' }),
      // A full mesh of orgs.
      topo({ a: 'p', b: 'q', c: 'r', d: 's' }, ['a-b', 'a-c', 'a-d', 'b-c', 'b-d', 'c-d']),
    ]
    for (const t of cases) check(t, await autoLayout(t))
  })

  it('fans a big star of hosts without overlaps', async () => {
    const d: Record<string, string | null> = { s: 'x' }
    const l: string[] = []
    for (let i = 0; i < 40; i++) {
      d[`h${i}`] = null
      l.push(`s-h${i}`)
    }
    const t = topo(d, l)
    check(t, await autoLayout(t))
  })

  it('holds on random topologies', async () => {
    for (let seed = 1; seed <= 60; seed++) {
      const t = random(seed)
      check(t, await autoLayout(t))
    }
  })
})
