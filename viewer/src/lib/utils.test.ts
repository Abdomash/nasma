import { describe, expect, it } from 'vitest'
import { fmtAt, fmtClock, fmtSeconds, fmtT } from './utils'

describe('times', () => {
  it('carries a second that rounds up to a minute', () => {
    expect(fmtClock(119.996)).toBe('2:00.00')
    expect(fmtClock(59.997)).toBe('1:00.00')
    expect(fmtT(59.997)).toBe('1:00.00')
    expect(fmtT(59.994)).toBe('59.99')
    expect(fmtSeconds(59.6)).toBe('1:00')
    expect(fmtSeconds(9.96)).toBe('10 s')
    expect(fmtSeconds(119.6)).toBe('2:00')
  })

  it('gives seconds a unit and a clock none', () => {
    expect(fmtAt(4.691)).toBe('4.69 s')
    expect(fmtAt(66.94)).toBe('1:06.94')
    expect(fmtAt(59.997)).toBe('1:00.00')
  })

  it('reads as before away from the edges', () => {
    expect(fmtSeconds(1.54)).toBe('1.5 s')
    expect(fmtSeconds(42.2)).toBe('42 s')
    expect(fmtSeconds(200)).toBe('3:20')
    expect(fmtClock(4.69)).toBe('0:04.69')
  })
})
