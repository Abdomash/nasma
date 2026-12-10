import { describe, expect, it } from 'vitest'
import { faultPlace, faultWords, scenarioHeads, type FaultSpec } from './faults'

const fault = (f: Partial<FaultSpec>): FaultSpec => ({
  kind: null,
  class: 'blackhole_rule',
  owner: 'fabric',
  targets: ['f1'],
  params: {},
  link: null,
  repairable: null,
  ...f,
})

describe('faultWords', () => {
  it('names the class shortly, with its size and unit together', () => {
    expect(faultWords(fault({ kind: 'link_impairment', class: 'packet_loss', params: { loss_pct: 70 } }))).toBe(
      'Loss 70%',
    )
    expect(faultWords(fault({ kind: 'link_impairment', class: 'high_latency', params: { delay_ms: 2000 } }))).toBe(
      'Delay 2 s',
    )
    expect(faultWords(fault({ kind: 'link_flap', class: 'link_flapping', params: { period_s: 6 } }))).toBe(
      'Flapping 6 s',
    )
    expect(faultWords(fault({ kind: 'flow_rule', class: 'blackhole_rule' }))).toBe('Blackhole')
  })

  it('reads an impairment by the parameter its class is about, else the first given', () => {
    const f = fault({ kind: 'link_impairment', class: 'jitter', params: { jitter_ms: 30, corrupt_pct: 5 } })
    expect(faultWords(f)).toBe('Jitter 30 ms')
    expect(faultWords({ ...f, class: 'custom_label' })).toBe('Custom label 30 ms')
  })

  it('spells an unknown class out', () => {
    expect(faultWords(fault({ class: 'acl_misconfiguration_v2' }))).toBe('ACL misconfiguration v2')
  })
})

describe('faultPlace', () => {
  it('gives a link as written, a run of nodes as a range, else the nodes', () => {
    expect(faultPlace(fault({ link: ['f2', 'f1'], targets: ['f2:1'] }))).toBe('f2–f1')
    expect(faultPlace(fault({ targets: ['t1', 't2', 't3'] }))).toBe('t1–t3')
    expect(faultPlace(fault({ targets: ['t1', 't3', 't7'] }))).toBe('3 nodes')
    expect(faultPlace(fault({ targets: ['f1:2', 'f2:2'] }))).toBe('f1, f2')
  })
})

describe('scenarioHeads', () => {
  const fw = fault({ kind: 'host_firewall', class: 'host_acl', owner: 'hosting', targets: ['web'] })
  it('reads a compound fault one line per fault, and a control as no fault', () => {
    const heads = scenarioHeads([
      {
        name: 'uplink-and-acl',
        faults: [fault({ class: 'uplink_down', link: ['a1', 'f1'] }), fw],
        triggers: ['ticket'],
        ticketOrg: 'access',
      },
      { name: 'false-alarm', faults: [], triggers: ['ticket'], ticketOrg: 'access' },
      { name: 'unread', faults: null, triggers: [], ticketOrg: null },
    ])
    expect(heads.get('uplink-and-acl')).toMatchObject({
      what: ['Uplink down', 'Firewall'],
      where: 'a1–f1 + web',
      tell: null,
    })
    expect(heads.get('false-alarm')?.what).toEqual(['No fault'])
    expect(heads.get('unread')?.what).toEqual(['unread'])
  })

  it('tells twins apart by how they are raised, then who is told, then a word of the name', () => {
    const heads = scenarioHeads([
      { name: 'generic-core-drop', faults: [fault({})], triggers: ['ticket'], ticketOrg: 'access' },
      { name: 'fabric-blackhole-alert', faults: [fault({})], triggers: ['alert'], ticketOrg: null },
      { name: 'client-prefix-acl', faults: [fw], triggers: ['ticket'], ticketOrg: 'access' },
      { name: 'generic-service-firewall', faults: [fw], triggers: ['ticket'], ticketOrg: 'access' },
      { name: 'web-acl-control', faults: [fw], triggers: ['ticket'], ticketOrg: 'hosting' },
    ])
    expect(heads.get('generic-core-drop')?.tell).toBe('ticket')
    expect(heads.get('fabric-blackhole-alert')?.tell).toBe('alert')
    expect(heads.get('web-acl-control')?.tell).toBe('to hosting')
    expect(heads.get('client-prefix-acl')?.tell).toBe('client')
    expect(heads.get('generic-service-firewall')?.tell).toBe('generic')
  })

  it('marks a scenario whose fault no configuration repairs', () => {
    const flap = fault({ kind: 'link_flap', class: 'link_flapping' })
    expect(scenarioHeads([{ name: 'f', faults: [flap], triggers: [], ticketOrg: null }]).get('f')?.repairable).toBe(
      false,
    )
    expect(
      scenarioHeads([{ name: 'f', faults: [{ ...flap, repairable: true }], triggers: [], ticketOrg: null }]).get('f')
        ?.repairable,
    ).toBe(true)
  })
})
