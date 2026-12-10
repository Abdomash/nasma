import { afterEach, expect, test, vi } from 'vitest'
import { format, isDemo, linkDemo, parse, type Route } from './route'

// Each link and the route it opens; `old`: a link the app no longer makes (or a hand-typed one),
// opened all the same.
test.each<[string, Route, old?: true]>([
  ['#/', { view: 'runs' }],
  ['#/x/oracle-sim', { view: 'runs', exp: 'oracle-sim' }],
  [
    '#/x/nov-study%2Fnov-mobile-ticket?scenario=mobile-cell-outage',
    { view: 'runs', exp: 'nov-study/nov-mobile-ticket', scenario: 'mobile-cell-outage' },
  ],
  ['#/x/oracle-sim/e/a--b--c', { view: 'replay', exp: 'oracle-sim', ep: 'a--b--c' }],
  [
    '#/x/nov-study%2Fnov-mobile-ticket/e/x--a2a--m--r0--1f?t=4.2&k=ev%3A12',
    { view: 'replay', exp: 'nov-study/nov-mobile-ticket', ep: 'x--a2a--m--r0--1f', t: 4.2, k: 'ev:12' },
  ],
  ['#/x/a%20b%26c/e/e%3F%231?k=a%26b%3Dc', { view: 'replay', exp: 'a b&c', ep: 'e?#1', k: 'a&b=c' }],
  ['#/docs/index', { view: 'docs', page: 'index' }],
  ['#/docs/reference/events#fault-injected', { view: 'docs', page: 'reference/events', anchor: 'fault-injected' }],
  ['#/docs/reference/cli#row-repeats', { view: 'docs', page: 'reference/cli', anchor: 'row-repeats' }],
  // The key's slashes typed plainly, a time or event left empty, a broken escape.
  ['#/x/nov-study/nov-mobile-ticket/e/ep', { view: 'replay', exp: 'nov-study/nov-mobile-ticket', ep: 'ep' }, true],
  ['#/x/nov-study/nov-mobile-ticket', { view: 'runs', exp: 'nov-study/nov-mobile-ticket' }, true],
  ['#/x/a/e/ep?t=-1&k=', { view: 'replay', exp: 'a', ep: 'ep' }, true],
  ['#/x/%E0%A4%A', { view: 'runs' }, true],
  ['#/docs', { view: 'docs', page: 'index' }, true],
  ['#/docs#setup', { view: 'docs', page: 'index', anchor: 'setup' }, true],
  ['', { view: 'runs' }, true],
])('%s', (href, route, old) => {
  const defined = (r: Route) => Object.fromEntries(Object.entries(r).filter(([, v]) => v !== undefined))
  expect(defined(parse(href))).toEqual(route)
  if (!old) expect(format(route)).toBe(href)
})

test('a time is kept to the millisecond', () => {
  expect(format({ view: 'replay', exp: 'x', ep: 'ep', t: 1 / 3 })).toBe('#/x/x/e/ep?t=0.333')
})

test('a link into the demo names it, so it reopens the demo, while the demo is open', () => {
  vi.stubGlobal('history', { replaceState: () => {} })
  const r: Route = { view: 'replay', exp: 'alert', ep: 'ep', t: 63.9 }
  linkDemo(true)
  expect(format(r)).toBe('#/demo/x/alert/e/ep?t=63.9')
  expect(format({ view: 'docs', page: 'index' })).toBe('#/docs/index')
  expect(format({ view: 'runs' })).toBe('#/demo/')
  linkDemo(false)
  expect(format(r)).toBe('#/x/alert/e/ep?t=63.9')
  expect(format({ view: 'runs' })).toBe('#/')
  expect(parse('#/demo/')).toEqual({ view: 'runs' })
  expect(parse('#/demo/x/alert/e/ep?t=63.9')).toEqual(r)
  expect(parse('#/demo')).toEqual({ view: 'runs' })
  expect(['#/demo', '#/demo/x/a', 'demo/x/a'].map((h) => isDemo(h))).toEqual([true, true, true])
  expect(['#/', '#/demonstration', '#/x/demo'].map((h) => isDemo(h))).toEqual([false, false, false])
})

afterEach(() => {
  vi.unstubAllGlobals()
})
