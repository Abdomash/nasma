import { describe, expect, it } from 'vitest'
import type { Agent, Device, Episode, Item } from '@/data/types'
import { alertAgent, DEFAULT_KINDS, firstBreak, sceneAt, visibleKinds } from './scene'

const dev = (id: string, org: string | null, kind: Device['kind'] = 'switch'): Device => ({
  id,
  org,
  kind,
  role: '',
  label: id,
})
const alert = (t: number, org: string | null, detail: string, delivered = false): Item => ({
  key: `alert-${t}-${org}`,
  kind: 'alert',
  t,
  actor: org,
  title: 'Alert',
  sub: '',
  detail,
  delivered,
  raw: {} as Item['raw'],
})

const episode = (items: Item[], agents: Episode['agents']) =>
  ({
    faults: [],
    changed: new Map(),
    items,
    agents,
    topology: {
      devices: [
        dev('a1', 'access'),
        dev('amon', 'access', 'monitor'),
        dev('amon2', 'access', 'monitor'),
        dev('fmon', 'fabric', 'monitor'),
      ],
    },
  }) as unknown as Episode

const agent = (id: string, org: string | null, manager: string | null = null): Agent => ({
  id,
  org,
  manager,
  nodes: null,
  below: [],
  access: 'read',
  finishedAt: null,
})
const agents = [agent('access', 'access'), agent('fabric', 'fabric')]

describe('sceneAt alerting', () => {
  it('lights the monitor the alert names, for a short while after it', () => {
    const ep = episode([alert(10, 'access', '[ALERT from monitor:access] probe_ok,host=amon,target=x is 0')], agents)
    expect(sceneAt(ep, 9, 1).alerting.size).toBe(0)
    expect([...sceneAt(ep, 10.5, 1).alerting.keys()]).toEqual(['amon'])
    expect(sceneAt(ep, 12, 1).alerting.size).toBe(0)
  })
  it('lights every monitor of the org when the text names no device of the topology', () => {
    const ep = episode([alert(10, 'access', 'probe_ok,host=elsewhere is 0')], agents)
    expect([...sceneAt(ep, 10, 1).alerting.keys()].sort()).toEqual(['amon', 'amon2'])
  })
  it('lights the monitors, not the device the alert is about', () => {
    const ep = episode([{ ...alert(10, 'access', 'requests_ps,host=a1 is 0'), nodes: ['a1'] }], agents)
    expect([...sceneAt(ep, 10, 1).alerting.keys()].sort()).toEqual(['amon', 'amon2'])
  })
  it('lights the devices the alert is about when its org has no monitor on the topology', () => {
    const ep = episode([{ ...alert(10, 'core', 'port_up,switch=a1,port=2 is 0'), nodes: ['a1'] }], agents)
    expect([...sceneAt(ep, 10, 1).alerting.keys()]).toEqual(['a1'])
    const older = episode([alert(10, 'core', 'port_up,switch=a1,port=2 is 0')], agents)
    expect([...sceneAt(older, 10, 1).alerting.keys()]).toEqual(['a1'])
  })
  it('lights nothing for an alert without an org', () => {
    const ep = episode([alert(10, null, 'the service is down')], agents)
    expect(sceneAt(ep, 10, 1).alerting.size).toBe(0)
  })
  it('wires the monitor to its agent only once the alert is delivered', () => {
    const text = '[ALERT from monitor:access] probe_ok,host=amon,target=x is 0'
    const ep = episode([alert(10, 'access', text), alert(13, 'access', text, true)], agents)
    expect(sceneAt(ep, 10.5, 1).wakes).toHaveLength(0)
    const later = sceneAt(ep, 13.2, 1)
    expect(later.wakes.map((w) => w.from)).toEqual(['amon'])
    expect(later.alerting.size).toBe(0)
  })
  it('lights the monitors of the org that raised the alert, not the org it notifies', () => {
    const ep = episode([{ ...alert(10, 'access', 'port_up,switch=f1,port=2 is 0'), from: 'fabric' }], agents)
    expect([...sceneAt(ep, 10, 1).alerting.keys()]).toEqual(['fmon'])
  })
  it('wires a delivery from the monitor of the alert it delivers to each agent paged', () => {
    const raised = { ...alert(10, 'access', 'probe_ok,host=amon2 is 0'), from: 'access' }
    const paged = (to: string) => ({ ...alert(13, to, 'custom text', true), key: `t-${to}`, peer: to, origin: raised })
    const ep = episode([raised, paged('access'), paged('fabric')], agents)
    expect(sceneAt(ep, 13.2, 1).wakes.map((w) => [w.from, w.item.peer])).toEqual([
      ['amon2', 'access'],
      ['amon2', 'fabric'],
    ])
  })
  it('wires a ticket from the customer to the agent it went to, and keeps the wire a while', () => {
    const ticket: Item = { ...alert(13, 'access', 'the shop is down'), kind: 'ticket', key: 'tk', peer: 'access' }
    const ep = episode([ticket], agents)
    ep.topology.customer = 'client'
    ep.topology.devices.push(dev('client', null, 'customer'))
    expect(sceneAt(ep, 13.2, 1).wakes.map((w) => [w.from, w.item.peer])).toEqual([['client', 'access']])
    expect(sceneAt(ep, 15, 1).wakes).toHaveLength(1)
    expect(sceneAt(ep, 16, 1).wakes).toHaveLength(0)
  })
  it('shakes the monitor only just after the alert is raised', () => {
    const ep = episode([alert(10, 'access', 'probe_ok,host=amon is 0')], agents)
    expect([...sceneAt(ep, 10.2, 1).freshAlerts]).toEqual(['amon'])
    expect(sceneAt(ep, 10.8, 1).freshAlerts.size).toBe(0)
    expect(sceneAt(ep, 10.8, 1).alerting.has('amon')).toBe(true)
  })
})

describe('sceneAt agent states', () => {
  const paged = (to: string) => ({ ...alert(13, 'fabric', 'port down', true), key: `t-${to}`, peer: to })
  it("marks an org's agent as waiting once an alert for the org is delivered, as before teams", () => {
    const state = sceneAt(episode([paged('fabric')], agents), 20, 1).agentState
    expect([state.get('fabric'), state.get('access')]).toEqual(['waiting', 'idle'])
  })
  it('in a team, marks the agent the alert was handed to, not its manager', () => {
    const team = [agent('fabric/f1-agent', 'fabric', 'fabric'), ...agents]
    const state = sceneAt(episode([paged('fabric/f1-agent')], team), 20, 1).agentState
    expect([state.get('fabric/f1-agent'), state.get('fabric')]).toEqual(['waiting', 'idle'])
    const raised = alert(12, 'fabric', 'port down') // raised for fabric, then handed to the agent on the port
    const both = sceneAt(episode([raised, paged('fabric/f1-agent')], team), 20, 1).agentState
    expect([both.get('fabric/f1-agent'), both.get('fabric')]).toEqual(['waiting', 'idle'])
  })
})

describe('alertAgent', () => {
  it("is the org's agent, or the one agent over every org", () => {
    expect(alertAgent(episode([], agents), { actor: 'fabric' })).toBe('fabric')
    expect(alertAgent(episode([], [agent('native', null)]), { actor: 'fabric' })).toBe('native')
    expect(alertAgent(episode([], agents), { actor: null })).toBeNull()
    expect(alertAgent(episode([], agents), { actor: 'access', peer: 'fabric' })).toBe('fabric')
  })
  it("in a team, is the agent the alert was delivered to, else the org's own", () => {
    const team = [agent('fabric/f1-agent', 'fabric', 'fabric'), ...agents]
    expect(alertAgent(episode([], team), { actor: 'fabric' })).toBe('fabric')
    expect(alertAgent(episode([], team), { actor: 'fabric', peer: 'fabric/f1-agent' })).toBe('fabric/f1-agent')
  })
})

describe('the events filter', () => {
  const shown = (off: string[]) => {
    const on = new Set([...DEFAULT_KINDS].filter((k) => !off.includes(k)))
    const v = visibleKinds(on)
    return (
      ['fault', 'fault-cleared', 'check', 'recovered', 'stop', 'ticket', 'alert', 'action', 'message'] as const
    ).filter(v)
  }

  it('shows faults, checks, tickets, alerts, actions and messages by default', () => {
    expect(shown([])).toHaveLength(9)
  })

  it('hides what each switch names', () => {
    expect(shown(['fault'])).toEqual(['ticket', 'alert', 'action', 'message'])
    expect(shown(['ticket'])).toEqual(['fault', 'fault-cleared', 'check', 'recovered', 'stop', 'action', 'message'])
  })
})

describe('firstBreak', () => {
  it('is the device past the first broken device or link on a path', () => {
    const p = ['client', 'a1', 'f1', 'web']
    expect(firstBreak(p, new Set(), new Map())).toBeNull()
    expect(firstBreak(p, new Set(['f1']), new Map())).toBe(2)
    expect(firstBreak(p, new Set(['web']), new Map([['a1|client', 1]]))).toBe(1)
  })
})
