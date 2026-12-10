import { describe, expect, it } from 'vitest'
import type { Episode, Item } from '@/data/types'
import { groupItems } from './groups'

let n = 0
const item = (kind: Item['kind'], actor: string, operation?: string, node?: string, t = 1): Item =>
  ({ key: String(n++), kind, t, actor, operation, node, title: operation ?? kind, sub: '', raw: {} }) as Item

const probe = (node: string, actor = 'access') => ({
  ...item('action', actor, 'probe.http', node),
  title: 'HTTP probe',
})
const turn = (actor = 'access') => item('turn', actor)

const lines = (items: Item[]) =>
  groupItems({ items } as Episode, items).map((e) => (e.kind === 'one' ? e.item.title : e.title))

describe('groupItems', () => {
  it('folds one call’s run of the same command into one line', () => {
    const items = [turn(), probe('a1'), probe('f1'), probe('f2'), item('action', 'access', 'port.set', 'a1')]
    const shown = items.filter((i) => i.kind !== 'turn')
    const out = groupItems({ items } as Episode, shown)
    expect(out.map((e) => e.kind)).toEqual(['group', 'one'])
    expect(out[0]).toMatchObject({ title: '3× HTTP probe', nodes: ['a1', 'f1', 'f2'], at: 0 })
    expect(out[1].at).toBe(3)
  })

  it('keeps commands from different model calls or agents apart', () => {
    expect(lines([turn(), probe('a1'), turn(), probe('f1')])).toEqual(['turn', 'HTTP probe', 'turn', 'HTTP probe'])
    expect(lines([probe('a1'), probe('f1', 'fabric')])).toEqual(['HTTP probe', 'HTTP probe'])
  })

  it('names a mixed run by its operation', () => {
    const a = { ...item('action', 'access', 'port.set', 'a1'), title: 'Port 3 up' }
    const b = { ...item('action', 'access', 'port.set', 'a1'), title: 'Port 4 up' }
    expect(lines([a, b])).toEqual(['2× Port changed'])
  })
})
