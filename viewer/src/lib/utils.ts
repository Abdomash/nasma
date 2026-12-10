import { clsx, type ClassValue } from 'clsx'
import { twMerge } from 'tailwind-merge'

export const cn = (...inputs: ClassValue[]) => twMerge(clsx(inputs))

/** `1.5 s`, `42 s`, `3:20` for episode seconds. */
export function fmtSeconds(s: number | null | undefined, digits = 1): string {
  if (s == null || !Number.isFinite(s)) return '—'
  const fine = round(s, digits)
  if (fine < 10) return `${fine.toFixed(digits)} s`
  const whole = Math.round(s)
  if (whole < 60) return `${whole} s`
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`
}

/** `s` to `digits` decimals. A time splits into minutes after this, so `59.997` reads `1:00.00`, never `0:60.00`. */
const round = (s: number, digits: number) => Math.round(s * 10 ** digits) / 10 ** digits

/** Clock for the transport: `0:04.69`. */
export function fmtClock(s: number): string {
  const r = round(s, 2)
  const m = Math.floor(r / 60)
  return `${m}:${(r - m * 60).toFixed(2).padStart(5, '0')}`
}

/** Event list time: seconds with two decimals, minutes past a minute. */
export const fmtT = (s: number) => (round(s, 2) < 60 ? s.toFixed(2) : fmtClock(s))

/** A time in a sentence: `4.69 s`, or `1:06.94` past a minute, which needs no unit. */
export const fmtAt = (s: number) => (round(s, 2) < 60 ? `${s.toFixed(2)} s` : fmtClock(s))

/** 950, 1.2k, 34k, 1.5M. */
export function fmtCount(n: number): string {
  if (n < 1000) return String(Math.round(n))
  if (n < 10_000) return `${(n / 1000).toFixed(1)}k`
  if (n < 1_000_000) return `${Math.round(n / 1000)}k`
  return `${(n / 1_000_000).toFixed(1)}M`
}
