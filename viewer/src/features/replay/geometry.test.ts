import { describe, expect, it } from 'vitest'
import { segRoute, spot, tail } from './geometry'

/** A straight line down from the bottom of box `a` (at y 0) to the top of box `b`, `l` long. */
const line = (l: number) => {
  const a = { x: 0, y: -9, hx: 40, hy: 9 }
  const b = { x: 0, y: l + 9, hx: 40, hy: 9 }
  const s = { p0: { x: 0, y: 0 }, c1: { x: 0, y: l / 3 }, c2: { x: 0, y: (2 * l) / 3 }, p1: { x: 0, y: l } }
  return { a, b, r: segRoute(s) }
}

describe('spot', () => {
  it('keeps clear of both ends on a long line', () => {
    const { a, b, r } = line(200)
    // The route is sampled every 200 / 24 units.
    expect(spot(r, a, b, 0, 0, [14, 18])!.y).toBeGreaterThanOrEqual(14)
    expect(spot(r, a, b, 0, 0, [14, 18])!.y).toBeLessThan(14 + 9)
    expect(spot(r, a, b, 1, 0, [14, 18])!.y).toBeLessThanOrEqual(182)
    expect(spot(r, a, b, 1, 0, [14, 18])!.y).toBeGreaterThan(182 - 9)
  })

  it('still travels along a line too short for both clearances', () => {
    const { a, b, r } = line(28)
    const from = spot(r, a, b, 0, 0, [14, 18])!
    const to = spot(r, a, b, 1, 0, [14, 18])!
    expect(to.y - from.y).toBeGreaterThan(10)
    expect(from.y).toBeGreaterThan(0)
    expect(to.y).toBeLessThan(28)
  })
})

describe('tail', () => {
  it('boxes the last stretch of a curve', () => {
    const s = { p0: { x: 0, y: 0 }, c1: { x: 40, y: 0 }, c2: { x: 80, y: 0 }, p1: { x: 120, y: 0 } }
    const b = tail(s, 24)
    expect(b.x + b.hx).toBeCloseTo(120)
    expect(b.x - b.hx).toBeGreaterThanOrEqual(96 - 1e-9)
    expect(b.x - b.hx).toBeLessThan(110)
    expect(b.hy).toBe(0)
  })
})
