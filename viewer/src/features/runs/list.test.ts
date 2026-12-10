import { describe, expect, it } from 'vitest'
import type { Experiment, Result } from '@/data'
import { ORACLE, REAL, buildUnits, dayWords, facetsOf, matches, metaWords, validFilters, type Unit } from './list'

const NOV = (d: number) => Date.UTC(2026, 10, d, 12)

const exp = (key: string, o: Partial<Experiment> & { models?: string[] } = {}): Experiment => {
  const { models = ['oracle'], ...rest } = o
  return {
    key,
    name: key.split('/').pop()!,
    path: key,
    description: '',
    topology: 'small-tree',
    backend: 'mininet',
    control: 'standalone',
    budget: null,
    launches: [],
    lastRun: null,
    results: models.map((model) => ({ model, completed: true, valid: true }) as Result),
    leftOut: [],
    episodes: new Map(),
    scenarios: new Map(),
    ...rest,
  }
}

const names = (us: Unit[]) =>
  us.map((u) => (u.kind === 'folder' ? `${u.folder}/[${u.exps.map((e) => e.name)}]` : (u.label ?? u.exp.name)))

describe('buildUnits', () => {
  const xs = [
    exp('oracle-sim', { lastRun: NOV(13) }),
    exp('ixp-models', { lastRun: NOV(26), models: ['haiku-5.5', 'gpt-6-luna'] }),
    exp('check-onos/oracle-mininet-onos', { lastRun: NOV(16), control: 'onos' }),
    // Newest first is not by name inside a folder either.
    exp('nov-study/ticket', { lastRun: NOV(15), models: ['haiku-5.5'] }),
    exp('nov-study/monitor', { lastRun: NOV(14), models: ['haiku-5.5'] }),
    exp('undated'),
  ]

  it('folds a folder of several, lists one alone under its folder, newest first and no date last', () => {
    expect(names(buildUnits(xs, 'run', () => true))).toEqual([
      'ixp-models',
      'check-onos',
      'nov-study/[ticket,monitor]',
      'oracle-sim',
      'undated',
    ])
  })

  it('sorts by name, folders among experiments', () => {
    expect(names(buildUnits(xs, 'name', () => true))).toEqual([
      'check-onos',
      'ixp-models',
      'nov-study/[monitor,ticket]',
      'oracle-sim',
      'undated',
    ])
  })

  it('keeps a folder a folder however few of its experiments pass, and drops it when none do', () => {
    expect(names(buildUnits(xs, 'name', (e) => e.name === 'ticket'))).toEqual(['nov-study/[ticket]'])
    expect(names(buildUnits(xs, 'name', (e) => e.name === 'oracle-sim'))).toEqual(['oracle-sim'])
  })
})

describe('filters', () => {
  const real = exp('a', { models: ['haiku-5.5', 'oracle'] })
  const oracle = exp('b', { control: 'onos' })
  const unknown = exp('c', { models: [''] }) // a row with no model names none
  const xs = [real, oracle, unknown]

  it('tells real models from the oracle alone, and counts a run with no model as neither', () => {
    expect(xs.filter((e) => matches(e, { models: REAL }))).toEqual([real])
    expect(xs.filter((e) => matches(e, { models: ORACLE }))).toEqual([oracle])
    expect(xs.filter((e) => matches(e, { models: 'oracle', control: 'onos' }))).toEqual([oracle])
  })

  it('offers only facets with two values or more, most common first, from the data', () => {
    const fs = facetsOf([...xs, exp('d', { backend: 'netfaultbed', control: 'onos' })])
    expect(fs.map((f) => f.facet)).toEqual(['models', 'backend', 'control'])
    // `a` mixed the oracle with a real model, so the oracle by name finds more than "oracle only".
    expect(fs[0]).toEqual({ facet: 'models', kinds: [REAL, ORACLE], values: ['oracle', 'haiku-5.5'] })
    expect(xs.filter((e) => matches(e, { models: 'oracle' }))).toEqual([real, oracle])
    expect(fs[1].values).toEqual(['mininet', 'netfaultbed'])
  })

  it('leaves out the oracle by name when it says the same as "oracle only"', () => {
    const fs = facetsOf([exp('a', { models: ['haiku-5.5'] }), exp('b')])
    expect(fs[0]).toEqual({ facet: 'models', kinds: [REAL, ORACLE], values: ['haiku-5.5'] })
  })

  it('drops a filter whose value is gone or whose facet has one value left', () => {
    const fs = facetsOf(xs)
    expect(validFilters({ control: 'onos', backend: 'sim', topology: 'ixp' }, fs)).toEqual({ control: 'onos' })
    expect(validFilters({ control: 'onos' }, facetsOf([oracle]))).toEqual({})
    expect(validFilters({ models: REAL }, fs)).toEqual({ models: REAL })
  })
})

describe('words', () => {
  it('says when, where and with what it ran, leaving standalone control unsaid', () => {
    const now = NOV(28)
    expect(metaWords(exp('a', { lastRun: NOV(26), models: ['haiku-5.5', 'gpt-6-luna'] }), now)).toBe(
      '26 Nov · mininet · 2 models',
    )
    expect(metaWords(exp('b', { lastRun: NOV(13), control: 'onos' }), now)).toBe('13 Nov · mininet · onos · oracle')
    expect(metaWords(exp('c', { models: [] }), now)).toBe('no date · mininet')
    expect(metaWords(exp('d', { models: ['haiku-5.5', 'oracle'] }), now)).toBe('no date · mininet · haiku-5.5 + oracle')
    expect(dayWords(Date.UTC(2025, 0, 2, 12), now)).toBe('2 Jan 2025')
  })
})
