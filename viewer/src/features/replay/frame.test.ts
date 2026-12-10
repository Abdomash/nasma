import { describe, expect, it } from 'vitest'
import type { Device, Topology } from '@/data/types'
import { COLLAPSE_AT, fitZoom, viewOrgs } from './frame'

const dev = (id: string, org: string | null): Device => ({ id, org, kind: 'host', role: '', label: id })
const link = (a: string, b: string) => ({
  id: [a, b].sort().join('|'),
  a: { node: a, port: 1 },
  b: { node: b, port: 1 },
})

describe('viewOrgs', () => {
  it('folds an org-less device into the one org its links go to', () => {
    const t: Topology = {
      name: 't',
      orgs: ['a', 'b'],
      customer: 'cust',
      service: 'web',
      devices: [
        dev('a1', 'a'),
        dev('a2', 'a'),
        dev('b1', 'b'),
        dev('loose', null),
        dev('sub', null), // one link to a
        dev('dual', null), // two links, both to a
        dev('both', null), // one link to a, one to b
        dev('behind', null), // linked only to an org-less switch
        dev('cust', null),
        dev('web', null),
        dev('alone', null),
      ],
      links: [
        link('a1', 'sub'),
        link('a1', 'dual'),
        link('a2', 'dual'),
        link('a1', 'both'),
        link('b1', 'both'),
        link('loose', 'behind'),
        link('loose', 'b1'),
        link('a1', 'cust'),
        link('a2', 'web'),
      ],
    }
    expect(Object.fromEntries(viewOrgs(t))).toEqual({
      a1: 'a',
      a2: 'a',
      b1: 'b',
      loose: null,
      sub: 'a',
      dual: 'a',
      both: null,
      behind: null,
      cust: null,
      web: null,
      alone: null,
    })
  })
})

describe('fitZoom', () => {
  it('caps magnification and rounds a near miss up to the detailed view', () => {
    expect(fitZoom(3, 2)).toBe(1.4)
    expect(fitZoom(0.9, 0.5)).toBe(0.5)
    expect(fitZoom(COLLAPSE_AT * 0.8)).toBe(COLLAPSE_AT)
    expect(fitZoom(0.1)).toBe(0.1)
  })
})
