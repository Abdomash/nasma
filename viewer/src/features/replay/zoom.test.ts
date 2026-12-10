import { describe, expect, it } from 'vitest'
import { tweenView, wheelZoom, zoomAbout } from './zoom'

describe('wheelZoom', () => {
  it('steps about 1.15x per mouse-wheel notch', () => {
    expect(wheelZoom({ deltaY: -100, deltaMode: 0 })).toEqual({ f: expect.closeTo(1.15, 5), step: true })
    expect(wheelZoom({ deltaY: 100, deltaMode: 0 }).f).toBeCloseTo(1 / 1.15, 5)
  })
  it('reads 3 lines or a page as one notch, as Firefox sends them', () => {
    expect(wheelZoom({ deltaY: -3, deltaMode: 1 }).f).toBeCloseTo(1.15, 5)
    expect(wheelZoom({ deltaY: 3, deltaMode: 1 }).f).toBeCloseTo(1 / 1.15, 5)
    expect(wheelZoom({ deltaY: 1, deltaMode: 2 }).f).toBeCloseTo(1 / 1.15, 5)
  })
  it('never jumps more than 1.5x on a fast flick', () => {
    expect(wheelZoom({ deltaY: -1000, deltaMode: 0 }).f).toBeCloseTo(1.5, 5)
    expect(wheelZoom({ deltaY: 1000, deltaMode: 0 }).f).toBeCloseTo(1 / 1.5, 5)
  })
  it('zooms continuously, without a step, on a trackpad pinch', () => {
    const z = wheelZoom({ deltaY: -10, deltaMode: 0 })
    expect(z.step).toBe(false)
    expect(z.f).toBeCloseTo(Math.exp(0.12), 5)
  })
  it('zooms more, never less, for a faster pinch or flick', () => {
    let last = 1
    for (let d = 0; d <= 300; d++) {
      const f = wheelZoom({ deltaY: -d, deltaMode: 0 }).f
      expect(f).toBeGreaterThanOrEqual(last)
      expect(f).toBeLessThanOrEqual(1.5)
      last = f
    }
  })
})

describe('tweenView', () => {
  it('keeps the zoom point still on the way', () => {
    const a = { k: 1, tx: 10, ty: 20 }
    const p = { x: 300, y: 200 }
    const b = zoomAbout(a, p, 2)
    const m = tweenView(a, b, 0.5)
    expect(m.k).toBeCloseTo(Math.SQRT2, 5)
    // The world point under p stays under p.
    expect((p.x - m.tx) / m.k).toBeCloseTo((p.x - a.tx) / a.k, 5)
    expect(tweenView(a, b, 1)).toMatchObject({ k: expect.closeTo(2, 5), tx: expect.closeTo(b.tx, 5) })
  })
  it('pans in a straight line at the same zoom', () => {
    expect(tweenView({ k: 1, tx: 0, ty: 0 }, { k: 1, tx: 100, ty: -50 }, 0.5)).toEqual({ k: 1, tx: 50, ty: -25 })
  })
})
