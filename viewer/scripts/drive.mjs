// Drive the running viewer with Playwright: open a route, then run any Playwright code against it.
// Use it through ../../scripts/drive, which documents the arguments.
import { spawn, spawnSync } from 'node:child_process'
import { readFileSync, writeFileSync, rmSync, openSync } from 'node:fs'
import { createServer } from 'node:net'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { chromium } from 'playwright'

const viewer = path.resolve(import.meta.dirname, '..')
// One dev server per checkout, so a worktree is never shown another checkout's code.
const state = path.join(viewer, 'node_modules', '.drive.json')

const args = process.argv.slice(2)
const flag = (name) => {
  const i = args.indexOf(name)
  return i < 0 ? undefined : args.splice(i, 2)[1]
}
const has = (name) => {
  const i = args.indexOf(name)
  return i >= 0 && args.splice(i, 1).length > 0
}

const up = async (url) => {
  try {
    return (await fetch(url, { signal: AbortSignal.timeout(2000) })).ok
  } catch {
    return false
  }
}
const read = () => {
  try {
    return JSON.parse(readFileSync(state, 'utf8'))
  } catch {
    return null
  }
}
const freePort = () =>
  new Promise((resolve) => {
    const s = createServer().listen(0, () => {
      const { port } = s.address()
      s.close(() => resolve(port))
    })
  })

async function stop() {
  const s = read()
  if (s) {
    try {
      process.kill(-s.pid) // the whole group: pnpm and the vite it started
    } catch {
      /* already gone */
    }
    rmSync(state, { force: true })
    console.log(`stopped the dev server at ${s.url}`)
  } else console.log('no dev server started by drive')
}

// The viewer's URL: VIEWER_URL if given, else this checkout's dev server, started if needed and left
// running so the next call reuses it.
async function server() {
  if (process.env.VIEWER_URL) return process.env.VIEWER_URL.replace(/\/?$/, '/')
  const s = read()
  if (s && (await up(s.url))) return s.url
  const port = await freePort()
  const url = `http://localhost:${port}/`
  const log = path.join(tmpdir(), `nasma-viewer-${port}.log`)
  const child = spawn('pnpm', ['exec', 'vite', '--port', String(port), '--strictPort'], {
    cwd: viewer,
    detached: true,
    stdio: ['ignore', openSync(log, 'a'), openSync(log, 'a')],
  })
  child.unref()
  writeFileSync(state, JSON.stringify({ pid: child.pid, url }))
  for (const t0 = Date.now(); Date.now() - t0 < 60_000; await new Promise((r) => setTimeout(r, 250)))
    if (await up(url)) {
      console.error(`started the dev server at ${url} (log: ${log}; scripts/drive --stop to stop it)`)
      return url
    }
  throw new Error(`the dev server did not start; see ${log}`)
}

// Playwright's browser is downloaded per machine; fetch it the first time instead of failing.
async function launch() {
  try {
    return await chromium.launch()
  } catch (e) {
    if (!/Executable doesn't exist|playwright install/.test(String(e))) throw e
    console.error('installing Chromium for Playwright (once per machine)')
    const r = spawnSync('pnpm', ['exec', 'playwright', 'install', 'chromium'], { cwd: viewer, stdio: 'inherit' })
    if (r.status)
      throw new Error(
        'could not install Chromium; on Linux, system libraries may be missing: pnpm exec playwright install-deps chromium',
      )
    return chromium.launch()
  }
}

if (has('--stop')) {
  await stop()
  process.exit(0)
}
const shotPath = flag('--shot')
const file = flag('--file')
const dark = has('--dark')
const [w, h] = (flag('--size') ?? '1440x900').split('x').map(Number)
const route = args[0] ?? ''
const code = file ? readFileSync(file, 'utf8') : process.stdin.isTTY ? '' : readFileSync(0, 'utf8')

const base = await server()
const browser = await launch()
const context = await browser.newContext({ viewport: { width: w, height: h }, colorScheme: dark ? 'dark' : 'light' })
// Record long main-thread tasks from the start, for longTasks().
await context.addInitScript(() => {
  window.__long = []
  new PerformanceObserver((l) => window.__long.push(...l.getEntries().map((e) => e.duration))).observe({
    type: 'longtask',
    buffered: true,
  })
})
const page = await context.newPage()
const errors = []
page.on('pageerror', (e) => errors.push(String(e)))
page.on('console', (m) => m.type() === 'error' && errors.push(m.text()))

const settle = () => page.waitForLoadState('networkidle', { timeout: 5000 }).catch(() => {})
const helpers = {
  page,
  context,
  browser,
  base,
  log: (...a) => console.log(...a.map((x) => (typeof x === 'string' ? x : JSON.stringify(x, null, 1)))),
  /** Go to a route of the viewer ('#/docs') and wait for it to settle. */
  go: async (r) => {
    await page.goto(new URL(r, base).href)
    await settle()
  },
  /** Screenshot the page (or { fullPage: true }, or a locator's box with { element }). */
  shot: async (p, { element, ...o } = {}) => {
    await (element ? page.locator(element).screenshot({ path: p, ...o }) : page.screenshot({ path: p, ...o }))
    console.log(`screenshot: ${path.resolve(p)}`)
  },
  /** Run fn and report the long main-thread tasks (over 50 ms) it caused. */
  longTasks: async (fn) => {
    await page.evaluate(() => (window.__long = []))
    await fn()
    await page.waitForTimeout(100)
    const d = await page.evaluate(() => window.__long)
    return { count: d.length, total: Math.round(d.reduce((a, b) => a + b, 0)), max: Math.round(Math.max(0, ...d)) }
  },
  /** Clear the page's localStorage, sessionStorage and IndexedDB, then reload. */
  resetStorage: async () => {
    await page.evaluate(async () => {
      localStorage.clear()
      sessionStorage.clear()
      for (const d of await indexedDB.databases()) indexedDB.deleteDatabase(d.name)
    })
    await page.reload()
    await settle()
  },
}

let failed = false
try {
  await helpers.go(route)
  if (code.trim()) {
    const AsyncFunction = (async () => {}).constructor
    await new AsyncFunction(...Object.keys(helpers), code)(...Object.values(helpers))
  }
  if (shotPath) await helpers.shot(shotPath)
} catch (e) {
  failed = true
  console.error(e)
}
if (errors.length) console.error(`page errors:\n  ${errors.join('\n  ')}`)
await browser.close()
process.exit(failed ? 1 : 0)
