import { readFileSync, readdirSync, statSync } from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'

/**
 * The design rules that can be checked from the source: contrast of every token pair in both
 * themes, one palette per meaning, and only the five sizes, two weights and four corners.
 */
const css = readFileSync(path.join(import.meta.dirname, 'index.css'), 'utf8')

/** The custom properties set in a block: `:root { … }` or `.dark { … }`. */
function block(selector: string): Record<string, string> {
  const body = new RegExp(`^${selector.replace('.', '\\.')} \\{([^}]*)\\}`, 'm').exec(css)?.[1] ?? ''
  return Object.fromEntries(
    [...body.matchAll(/--([\w-]+):\s*(#[0-9a-f]{6})\b/gi)].map(([, k, v]) => [k, v.toLowerCase()]),
  )
}
const themes = { light: block(':root'), dark: block('.dark') }

const luminance = (hex: string) => {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}
export const contrast = (a: string, b: string) => {
  const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p)
  return (x + 0.05) / (y + 0.05)
}

const SURFACES = ['bg', 'panel']
const TEXT = ['fg', 'dim', 'ok', 'bad', 'warn', 'o1', 'o2', 'o3', 'o4', 'o5', 'o6']
const STATUS = ['ok', 'bad', 'warn']
const ORGS = ['o1', 'o2', 'o3', 'o4', 'o5', 'o6']

describe.each(Object.entries(themes))('%s theme', (_, t) => {
  it('has every token', () => {
    for (const k of [...SURFACES, ...TEXT, 'mut', 'line', 'edge', 'on-hue']) expect(t[k], k).toMatch(/^#/)
  })

  it.each(TEXT.flatMap((fg) => SURFACES.map((bg) => [fg, bg])))('%s text on %s is at least 4.5:1', (fg, bg) => {
    expect(contrast(t[fg], t[bg])).toBeGreaterThanOrEqual(4.5)
  })

  it.each(SURFACES)('Ink text on a status or organization fill, and %s on Ink, is at least 4.5:1', (bg) => {
    expect(contrast(t.fg, t[bg])).toBeGreaterThanOrEqual(4.5)
    for (const h of [...STATUS, ...ORGS]) expect(contrast(t['on-hue'], t[h]), h).toBeGreaterThanOrEqual(4.5)
  })

  it.each(SURFACES)('region borders are at least 1.5:1 and control outlines 3:1 on %s', (bg) => {
    expect(contrast(t.line, t[bg])).toBeGreaterThanOrEqual(1.5)
    expect(contrast(t.edge, t[bg])).toBeGreaterThanOrEqual(3)
  })

  it('keeps the faint grey out of text range', () => {
    // `--mut` is for disabled controls and decorative marks: it must not pass for text.
    for (const bg of SURFACES) expect(contrast(t.mut, t[bg])).toBeLessThan(4.5)
  })

  it('gives status and organizations no shared colour', () => {
    const status = new Set(STATUS.map((k) => t[k]))
    for (const o of ORGS) expect(status.has(t[o]), o).toBe(false)
    expect(new Set(ORGS.map((k) => t[k])).size).toBe(ORGS.length)
  })
})

/** Every source file of the interface. */
function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((f) => {
    const p = path.join(dir, f)
    if (statSync(p).isDirectory()) return sources(p)
    return /\.tsx?$/.test(f) && !/\.test\.tsx?$/.test(f) ? [p] : []
  })
}
const code = sources(import.meta.dirname).map((p) => [path.relative(import.meta.dirname, p), readFileSync(p, 'utf8')])
const offenders = (re: RegExp) => code.flatMap(([p, s]) => [...s.matchAll(re)].map((m) => `${p}: ${m[0]}`))

describe('the interface', () => {
  it('uses only the five sizes', () => {
    expect(offenders(/\btext-(\[\d[^\]]*\]|lg|2xl|4xl|5xl)/g)).toEqual([])
    // On the canvas, at 100% zoom: 12, 14, 16, 20 or 28.
    expect(offenders(/fontSize=\{(?!(?:12|14|16|20|28)\})[^}]+\}/g)).toEqual([])
  })

  it('uses only two weights', () => {
    expect(offenders(/\bfont-(thin|light|medium|bold|extrabold|black)\b/g)).toEqual([])
    expect(offenders(/fontWeight=\{(?!(?:400|600)\})[^}]+\}/g)).toEqual([])
  })

  it('takes corners from the radius scale only', () => {
    expect(offenders(/\brounded-(\[[^\]]*\]|2xl|3xl|xs)|\brounded(?=[\s"'`])/g)).toEqual([])
  })

  it('never dims text with opacity, and casts no inset shadow', () => {
    expect(offenders(/\bshadow-\[inset/g)).toEqual([])
    expect(offenders(/\b(text-(fg|dim|bg)\/\d+|uppercase|tracking-)/g)).toEqual([])
  })

  it('sets no hue outside the tokens', () => {
    expect(offenders(/#[0-9a-f]{3,8}\b(?![\w-])/gi).filter((o) => !/#\/|#\w+\.|#[A-Z]/.test(o))).toEqual([])
  })
})
