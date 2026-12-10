import { describe, expect, it } from 'vitest'
import type { Episode, Item } from '@/data/types'
import { usePlayback } from '@/features/replay/playback'
import { episodeProvider, parseTime } from './episode'
import { collect } from './model'

const ev = (key: string, kind: Item['kind'], t: number, title: string, rest: Partial<Item> = {}): Item => ({
  key,
  kind,
  t,
  actor: null,
  title,
  sub: '',
  raw: {} as Item['raw'],
  ...rest,
})

const ep = {
  duration: 200,
  agents: [{ id: 'ops-agent', org: 'mobile' }],
  items: [
    ev('f', 'fault', 10, 'Fault injected', { sub: 'blackhole on core-router' }),
    ev('m1', 'monitor', 11, 'Probe failed', { detail: 'core-router unreachable' }),
    ev('a', 'alert', 20, 'Alert', { actor: 'mobile', detail: 'cell outage in the north' }),
    ev('o', 'action', 42, 'Show routes', { actor: 'ops-agent', node: 'core-router', operation: 'show_routes' }),
    ev('t', 'turn', 50, 'Turn 3', { actor: 'ops-agent', detail: 'the static route was removed, restoring it' }),
    ev('r', 'recovered', 95, 'Recovered'),
  ],
} as unknown as Episode
const route = { view: 'replay', exp: 'nov-study/nov-mobile-ticket', ep: 'e1' } as const

describe('this episode', () => {
  it.each<[string, number | undefined]>([
    ['90', 90],
    ['90s', 90],
    ['1:30', 90],
    ['1:30.5', 90.5],
    ['1:02:03', 3723],
    [' 4.25 ', 4.25],
    ...['1:75', 'a', '1:2:3:4', '', ':30', '1.5:30', 'route'].map((q): [string, undefined] => [q, undefined]),
  ])('reads %j as the time %s', (q, t) => {
    expect(parseTime(q)).toBe(t)
  })

  it('finds events by title, who, where, operation and text, not monitor samples', () => {
    const p = episodeProvider(ep, route)
    const keys = (q: string) => p.search(q, [], true).items.map((i) => i.id)
    expect(keys('core-router')).toEqual(['episode:o', 'episode:f'])
    expect(keys('show_routes')).toEqual(['episode:o'])
    expect(keys('static route')[0]).toBe('episode:t')
    expect(keys('outage')).toEqual(['episode:a'])
    expect(keys('unreachable')).toEqual([])
    // On the replay its group comes first; unscoped and empty, the fault to jump to, never a recent pick.
    expect(collect([p], 'replay', 'all', 'fault').groups.map((g) => g.id)).toEqual(['episode'])
    expect(collect([p], 'replay', 'all', '', ['episode:a']).groups.flatMap((g) => g.items.map((i) => i.id))).toEqual([
      'episode:f',
    ])
    // Scoped, the story of the episode: its landmarks.
    expect(collect([p], 'replay', 'episode', '').groups[0].items.map((i) => i.id)).toEqual([
      'episode:f',
      'episode:a',
      'episode:r',
    ])
  })

  it('offers a jump to a typed time, only in its own mode, and seeks there', () => {
    const p = episodeProvider(ep, route)
    usePlayback.getState().reset(ep.duration)
    const [to] = p.search('1:30', [], true).items
    expect([to.title, to.href]).toEqual(['Go to 1:30.00', '#/x/nov-study%2Fnov-mobile-ticket/e/e1?t=90'])
    to.run!()
    expect(usePlayback.getState().now).toBe(90)
    expect(p.search('999', [], true).items[0].title).toBe('Go to 3:20.00')
    expect(p.search('90', [], false).items.some((i) => i.title.startsWith('Go to'))).toBe(false)
  })

  it('picking an event seeks to it and selects it; its link names it', () => {
    const [hit] = episodeProvider(ep, route).search('show routes', [], true).items
    expect(hit.href).toBe('#/x/nov-study%2Fnov-mobile-ticket/e/e1?k=o')
    usePlayback.setState({ playing: true })
    hit.run!()
    expect(usePlayback.getState()).toMatchObject({ now: 42, selected: 'o', playing: false })
  })
})
