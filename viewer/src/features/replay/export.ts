/**
 * Saving a replay as a figure, and moving a layout between browsers.
 *
 * The canvas styles its marks with classes and CSS variables (`viewer/src/index.css`), which a
 * standalone SVG file has neither of: each mark's computed style is written onto it instead.
 */

/** What the canvas's marks are drawn with. */
const PROPS = [
  'fill',
  'fill-opacity',
  'stroke',
  'stroke-width',
  'stroke-opacity',
  'stroke-dasharray',
  'stroke-linecap',
  'stroke-linejoin',
  'paint-order',
  'opacity',
  'font-family',
  'font-size',
  'font-weight',
  'letter-spacing',
  'text-anchor',
  'dominant-baseline',
]

/** Marks that are there only to be clicked or dragged: invisible, so left out of a figure. */
const HANDLES = '.hit, .hd, .rz, .ring'

/** The canvas as it is on screen, as a standalone SVG on the page's background, without the dot grid. */
export function figureSvg(svg: SVGSVGElement, background: string): string {
  const copy = svg.cloneNode(true) as SVGSVGElement
  const from = [svg, ...svg.querySelectorAll('*')]
  const to = [copy, ...copy.querySelectorAll('*')]
  from.forEach((el, i) => {
    const style = getComputedStyle(el)
    const out = to[i]
    if (style.display === 'none' || style.visibility === 'hidden') out.setAttribute('data-drop', '')
    out.setAttribute('style', PROPS.map((p) => `${p}:${style.getPropertyValue(p)}`).join(';'))
  })
  for (const el of copy.querySelectorAll(`${HANDLES}, [data-drop], defs`)) el.remove()
  for (const el of copy.querySelectorAll('*'))
    for (const a of ['class', 'tabindex', 'role', 'aria-label', 'aria-hidden']) el.removeAttribute(a)
  const { width: w, height: h } = svg.getBoundingClientRect()
  copy.setAttribute('xmlns', 'http://www.w3.org/2000/svg')
  copy.setAttribute('width', String(Math.round(w)))
  copy.setAttribute('height', String(Math.round(h)))
  copy.setAttribute('viewBox', `0 0 ${Math.round(w)} ${Math.round(h)}`)
  copy.removeAttribute('class')
  copy.removeAttribute('style')
  // The first rect is the dot grid, whose pattern went with `defs`: it becomes the background.
  copy.querySelector(':scope > rect')?.setAttribute('style', `fill:${background}`)
  return new XMLSerializer().serializeToString(copy)
}

/** Hand the user a file to save. */
export function download(name: string, text: string, type: string) {
  const url = URL.createObjectURL(new Blob([text], { type }))
  const a = Object.assign(document.createElement('a'), { href: url, download: name })
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

/** Ask the user for a file and read it as text; null if they cancel. */
export function pickFile(accept: string): Promise<string | null> {
  return new Promise((resolve) => {
    const input = Object.assign(document.createElement('input'), { type: 'file', accept })
    input.onchange = () => resolve(input.files?.[0]?.text() ?? null)
    input.oncancel = () => resolve(null)
    input.click()
  })
}

/** A name safe to save a file under. */
export const fileName = (...parts: string[]) =>
  parts
    .filter(Boolean)
    .join('--')
    .replace(/[^\w.-]+/g, '-')
