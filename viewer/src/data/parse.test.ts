import { readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'
import { operationTitle, parseEpisode, parseLines, parseTopology, scenarioTitle } from './parse'

const fixture = (name: string) => readFileSync(path.join(import.meta.dirname, '__fixtures__', name), 'utf8')
const episode = () =>
  parseEpisode(
    parseLines(fixture('client-prefix-acl-a2a.events.jsonl')),
    JSON.parse(fixture('client-prefix-acl-a2a.result.json')),
  )

describe('parseEpisode', () => {
  it('reads the resolved topology from the episode header', () => {
    const ep = episode()
    expect(ep.topology.orgs).toEqual(['access', 'fabric', 'hosting', 'hosting_b'])
    expect(ep.topology.devices.find((d) => d.id === 'web')).toMatchObject({ kind: 'server', org: 'hosting' })
    expect(ep.topology.devices.find((d) => d.id === 'client')).toMatchObject({ kind: 'customer', org: null })
    expect(ep.topology.links).toHaveLength(9)
  })

  it('finds the fault, ends it at the agent repair (inferred), and records the change', () => {
    const ep = episode()
    expect(ep.faults).toHaveLength(1)
    const f = ep.faults[0]
    expect(f).toMatchObject({ kind: 'host_firewall', owner: 'hosting', targets: [{ node: 'web' }] })
    const fix = ep.items.find((i) => i.kind === 'action' && i.operation === 'firewall.delete')!
    expect(fix.actor).toBe('hosting')
    expect(f).toMatchObject({ end: fix.t, inferred: true })
    expect(ep.items.find((i) => i.kind === 'fault-cleared')).toMatchObject({
      t: fix.t,
      title: 'Fault cleared, inferred',
    })
    expect(ep.changed.get('web')).toBe(fix.t)
  })

  it('turns events into list items in time order', () => {
    const ep = episode()
    const kinds = ep.items.map((i) => i.kind)
    expect(kinds).toContain('ticket')
    expect(kinds).toContain('message')
    expect(kinds).toContain('recovered')
    expect(ep.items.map((i) => i.t)).toEqual([...ep.items.map((i) => i.t)].sort((a, b) => a - b))
    const msg = ep.items.find((i) => i.kind === 'message' && i.title === 'Request')!
    expect(msg).toMatchObject({ actor: 'access', peer: 'hosting' })
  })

  it('keeps the monitor that raised an alert and links each delivery to it', () => {
    const ev = (id: string, t: number, type: string, data: object) =>
      JSON.stringify({ id, t, type: `nasma.${type}`, source: 'runner', data })
    const extra = [
      ev('a1', 5, 'alert', { org: 'access', monitor: 'fabric', text: 'port_up,switch=f1,port=2 is 0' }),
      ev('t1', 6, 'trigger', { kind: 'alert', org: 'access', to: 'access', text: 'paged', cause: 'a1' }),
      ev('t2', 6, 'trigger', { kind: 'alert', org: 'hosting', to: 'hosting', text: 'paged', cause: 'a1' }),
    ]
    const ep = parseEpisode(
      parseLines([fixture('client-prefix-acl-a2a.events.jsonl'), ...extra].join('\n')),
      JSON.parse(fixture('client-prefix-acl-a2a.result.json')),
    )
    const raised = ep.items.find((i) => i.key === 'a1')!
    expect(raised).toMatchObject({ actor: 'access', from: 'fabric' })
    const sent = ep.items.filter((i) => i.delivered)
    expect(sent.map((i) => [i.peer, i.origin])).toEqual([
      ['access', raised],
      ['hosting', raised],
    ])
  })

  it('reads a team from the roster: who works for which org, under whom, on which devices', () => {
    const ev = (id: string, t: number, type: string, data: object, source = 'runner') =>
      JSON.stringify({ id, t, type: `nasma.${type}`, source, data })
    const member = (org: string, manager: string | null, nodes: string[], below: string[] = []) => ({
      org,
      manager,
      nodes,
      below,
      access: 'read',
    })
    const roster = {
      hosting: member('hosting', null, ['h1'], ['web']),
      'hosting/server': member('hosting', 'hosting', ['web']),
    }
    const extra = [
      ev('s2', 4, 'agents.started', { agents: Object.keys(roster), roster }),
      ev('m1', 5, 'team.message', { sender: 'hosting', recipient: 'hosting/server', direction: 'down', text: 'look' }),
      ev('t9', 6, 'trigger', { kind: 'alert', org: 'hosting', to: 'hosting/server', text: 'paged' }),
    ]
    const ep = parseEpisode(parseLines([fixture('client-prefix-acl-a2a.events.jsonl'), ...extra].join('\n')))
    const server = ep.agents.find((a) => a.id === 'hosting/server')!
    expect(server).toMatchObject({ org: 'hosting', manager: 'hosting', nodes: ['web'] })
    expect(ep.agents.find((a) => a.id === 'hosting')).toMatchObject({ manager: null, nodes: ['h1'], below: ['web'] })
    // An agent the roster does not list is from before teams: named after its org, with all of its devices.
    expect(ep.agents.find((a) => a.id === 'access')).toMatchObject({ org: 'access', manager: null, nodes: null })
    expect(ep.items.find((i) => i.key === 'm1')).toMatchObject({
      kind: 'message',
      title: 'Team message',
      actor: 'hosting',
      peer: 'hosting/server',
    })
    expect(ep.items.find((i) => i.key === 't9')).toMatchObject({
      kind: 'alert',
      actor: 'hosting',
      peer: 'hosting/server',
    })
  })

  it('marks a change refused before it ran as a change, and names it in plain words', () => {
    const op = (id: string, operation: string, args: object, more: object) =>
      JSON.stringify({
        id,
        t: 7,
        type: 'nasma.operation',
        source: 'fabric',
        subject: 'f1',
        data: {
          actor: { kind: 'agent', name: 'fabric', org: 'fabric' },
          operation,
          arguments: args,
          output: '',
          ...more,
        },
      })
    const extra = [
      op('o1', 'flow.add', { switch: 'f1' }, { ok: false, writes: null, denied_by: 'invalid' }),
      op('o2', 'fail_mode.set', { switch: 'f1', fail_mode: 'standalone' }, { ok: true, writes: true }),
      op('o3', 'switch.config', { switch: 'f1' }, { ok: true, writes: false }),
    ]
    const ep = parseEpisode(parseLines([fixture('client-prefix-acl-a2a.events.jsonl'), ...extra].join('\n')))
    const item = (key: string) => ep.items.find((i) => i.key === key)
    expect(item('o1')).toMatchObject({ title: 'Flow added denied', write: true })
    expect(item('o2')).toMatchObject({ title: 'Fail mode set to standalone', write: true })
    expect(item('o3')).toMatchObject({ title: 'Switch config read', write: false })
  })

  it('reads an external agent run, whose tool calls are a count', () => {
    const turn = JSON.stringify({
      id: 'x1',
      t: 9,
      type: 'nasma.agent.turn',
      source: 'access',
      data: { external: true, command: 'codex', tool_calls: 3, cli_error: 'unexpected status 401', usage: {} },
    })
    const ep = parseEpisode(parseLines([fixture('client-prefix-acl-a2a.events.jsonl'), turn].join('\n')))
    expect(ep.items.find((i) => i.key === 'x1')).toMatchObject({
      kind: 'turn',
      title: 'Agent run',
      sub: '3 tool calls',
      detail: 'unexpected status 401',
    })
  })

  it('names a model call that failed, was refused or was cut off, and does not count it as a call', () => {
    const turn = (id: string, data: object) =>
      JSON.stringify({ id, t: 9, type: 'nasma.agent.turn', source: 'access', data })
    const extra = [
      turn('m1', { call: 1, usage: { prompt_tokens: 10 }, tool_calls: [{ name: 'ping' }], content: 'ok' }),
      turn('m2', { error: 'prompt is too long', rejected: true }),
      turn('m3', { error: 'HTTP 500' }),
      turn('m4', { call: 4, stop_reason: 'deadline' }),
      turn('m5', {
        call: 5,
        usage: { prompt_tokens: 10 },
        stop_reason: 'model_context_window_exceeded',
        rejected: true,
      }),
    ]
    const ep = parseEpisode(parseLines([fixture('client-prefix-acl-a2a.events.jsonl'), ...extra].join('\n')))
    const item = (key: string) => ep.items.find((i) => i.key === key)
    expect(item('m1')).toMatchObject({ title: 'Model call', sub: '1 tool call', detail: 'ok' })
    expect(item('m2')).toMatchObject({
      title: 'Request refused',
      sub: '',
      detail: 'prompt is too long',
      usage: undefined,
    })
    expect(item('m3')).toMatchObject({ title: 'Model call failed', detail: 'HTTP 500', usage: undefined })
    expect(item('m4')).toMatchObject({ title: 'Cut off at the deadline', usage: undefined })
    expect(item('m5')).toMatchObject({ title: 'Context window full' })
  })

  it('says why the agents stopped, and shows a removed baseline rule', () => {
    const ev = (id: string, type: string, data: object) =>
      JSON.stringify({ id, t: 9, type: `nasma.${type}`, source: 'runner', subject: 'web', data })
    const extra = [
      ev('s1', 'budget.stop', { reason: 'call_budget_exhausted' }),
      ev('b1', 'baseline.check', { node: 'web', rule: 'INPUT -p tcp --dport 22 -j ACCEPT', kept: false }),
      ev('b2', 'baseline.check', { node: 'web', rule: 'INPUT -p tcp --dport 80 -j ACCEPT', kept: true }),
    ]
    const ep = parseEpisode(parseLines([fixture('client-prefix-acl-a2a.events.jsonl'), ...extra].join('\n')))
    const item = (key: string) => ep.items.find((i) => i.key === key)
    expect(item('s1')).toMatchObject({ kind: 'stop', title: 'Agents stopped', sub: 'out of calls' })
    expect(item('b1')).toMatchObject({ kind: 'check', title: 'Baseline rule removed', node: 'web' })
    expect(item('b2')).toBeUndefined()
  })

  it('keeps the devices an alert is about', () => {
    const alert = JSON.stringify({
      id: 'a9',
      t: 5,
      type: 'nasma.alert',
      source: 'monitor:core',
      data: { org: 'core', monitor: 'core', text: 'requests_ps,host=web is 0', node: 'web', nodes: ['web'] },
    })
    const ep = parseEpisode(parseLines([fixture('client-prefix-acl-a2a.events.jsonl'), alert].join('\n')))
    expect(ep.items.find((i) => i.key === 'a9')).toMatchObject({ from: 'core', node: 'web', nodes: ['web'] })
  })

  it('collects workload samples and the agents', () => {
    const ep = episode()
    expect(ep.workloads.map((w) => w.name)).toEqual(['orders'])
    expect(ep.workloads[0]).toMatchObject({ client: 'client', servers: ['web'] })
    expect(ep.workloads[0].samples.some((s) => !s.ok)).toBe(true)
    expect(ep.agents.map((a) => a.id).sort()).toEqual(['access', 'fabric', 'hosting', 'hosting_b'])
    expect(ep.recoveredAt).not.toBeNull()
  })
})

describe('what the plan and the runner recorded', () => {
  /* eslint-disable @typescript-eslint/no-explicit-any */
  const events = () => parseLines(fixture('client-prefix-acl-a2a.events.jsonl'))
  const plan = (es: ReturnType<typeof events>) => (es[0].data as any).plan
  const summary = (es: ReturnType<typeof events>) =>
    es.find((e) => e.type === 'nasma.workload.summary' && (e.data as any).policies)!.data as any

  it("reads each workload's client and servers from workload.summary, not the plan", () => {
    const es = events()
    summary(es).hosts = { orders: { client: 'ue2', servers: ['mec', 'web'] } }
    plan(es).scenario.workloads = [{ kind: 'orders', name: null, client: 'client', service: 'web' }]
    expect(parseEpisode(es).workloads).toMatchObject([{ name: 'orders', client: 'ue2', servers: ['mec', 'web'] }])
  })

  it('reads them from the plan for a log from before, where parameters sit beside the kind', () => {
    const es = events()
    delete summary(es).hosts
    plan(es).scenario.workloads = [
      { kind: 'social', name: 'social-b', client: 'ue2', origin: 'web', edge: 'mec' },
      { kind: 'orders', name: null },
    ]
    expect(parseEpisode(es).workloads.map((w) => [w.name, w.client, w.servers])).toEqual([
      ['social-b', 'ue2', ['web', 'mec']],
      ['orders', 'client', ['web']],
    ])
  })

  it('reads whether the budget is per agent or shared', () => {
    const es = events()
    expect(parseEpisode(es).budget).toMatchObject({ mode: 'shared', modelCalls: 40 })
    plan(es).budget.mode = 'per_agent'
    expect(parseEpisode(es).budget).toMatchObject({ mode: 'per_agent', modelCalls: 40 })
  })

  it('names a fault by its class, as the runs page does', () => {
    const es = events()
    const injected = es.find((e) => e.type === 'nasma.fault.injected')!.data as any
    injected.kind = 'flow_rule'
    injected.class = 'blackhole_rule'
    expect(parseEpisode(es).items.find((i) => i.kind === 'fault')?.sub).toBe('Blackhole rule on web')
  })
})

describe('the recovered event', () => {
  const events = () => parseLines(fixture('client-prefix-acl-a2a.events.jsonl'))
  const result = () => JSON.parse(fixture('client-prefix-acl-a2a.result.json'))
  const recovered = (ep: ReturnType<typeof parseEpisode>) => ep.items.filter((i) => i.kind === 'recovered')

  it('marks the time the evaluator verified the last workload', () => {
    const r = result()
    r.recovery.later = { ...r.recovery.orders, recovery_verified_at: 3 }
    const ep = parseEpisode(events(), r)
    expect(ep.recoveredAt).toBe(3)
    expect(recovered(ep).map((i) => [i.t, i.sub])).toEqual([[3, 'orders, later healthy']])
  })

  it('is left out of an episode scored not recovered, though a workload was verified', () => {
    const r = result()
    r.recovered = false
    r.recovery.later = { recovery_success: false, recovery_verified_at: null }
    const ep = parseEpisode(events(), r)
    expect(r.recovery.orders.recovery_verified_at).not.toBeNull()
    expect(recovered(ep)).toEqual([])
    expect(ep.recoveredAt).toBeNull()
  })

  it('is left out of a false alarm, where nothing was broken', () => {
    const quiet = events().filter((e) => !e.type.endsWith('fault.injected'))
    const ep = parseEpisode(quiet, { ...result(), faults: [] })
    expect(ep.faults).toEqual([])
    expect(recovered(ep)).toEqual([])
    expect(ep.recoveredAt).toBeNull()
  })
})

describe('when a fault ends', () => {
  const head = fixture('client-prefix-acl-a2a.events.jsonl').split('\n')[0]
  const ev = (id: string, t: number, type: string, data: object, subject: string | null = null) =>
    JSON.stringify({ id, t, type: `nasma.${type}`, source: 'runner', subject, visibility: 'evaluator', data })
  const inject = ev('i', 1, 'fault.injected', {
    fault: 'device_down@f2',
    kind: 'device_down',
    owner: 'fabric',
    targets: ['f2'],
  })
  const write = (id: string, t: number, operation: string, args: object) =>
    ev(
      id,
      t,
      'operation',
      {
        actor: { kind: 'agent', name: 'fabric' },
        operation,
        arguments: { switch: 'f2', ...args },
        ok: true,
        writes: true,
      },
      'f2',
    )
  const check = (active: boolean) => ev('c', 40, 'fault.check', { fault: 'device_down@f2', active })
  const fault = (...lines: string[]) => parseEpisode(parseLines([head, inject, ...lines].join('\n'))).faults[0]

  it('stays on through a repair in several steps, to the last change before the check', () => {
    const steps = [
      write('p1', 2, 'port.set', { port: 1 }),
      write('p2', 2, 'port.set', { port: 2 }),
      write('p3', 32, 'port.set', { port: 3 }),
    ]
    expect(fault(...steps, check(false))).toMatchObject({ end: 32, inferred: true })
  })

  it('is not ended by an unrelated write on its device', () => {
    expect(fault(write('x', 2, 'flow.add', {}), write('p', 5, 'port.set', { port: 1 }), check(false)).end).toBe(5)
  })

  it('ends at the check when no agent changed its devices', () => {
    expect(fault(check(false))).toMatchObject({ end: 40, inferred: true })
  })

  it('stays on to the end when the check found it active, or there is no check', () => {
    expect(fault(write('p', 2, 'port.set', { port: 1 }), check(true)).end).toBeNull()
    expect(fault(write('p', 2, 'port.set', { port: 1 })).end).toBeNull()
  })

  it('ends at the latest change by event time, not by its place in the file', () => {
    expect(
      fault(write('late', 9, 'port.set', { port: 1 }), write('early', 3, 'port.set', { port: 2 }), check(false)).end,
    ).toBe(9)
  })

  it('keeps a fault no repair can clear on, though an agent wrote to its device', () => {
    const flap = ev('i', 1, 'fault.injected', {
      fault: 'link_flap@f1:3',
      kind: 'link_flap',
      owner: 'fabric',
      targets: ['f1:3'],
      repairable: false,
    })
    const ep = parseEpisode(
      parseLines(
        [
          head,
          flap,
          write('w', 2, 'port.set', { switch: 'f1', port: 3 }),
          ev('c', 40, 'fault.check', { fault: 'link_flap@f1:3', active: false }),
        ].join('\n'),
      ),
    )
    expect(ep.faults[0].end).toBeNull()
  })

  it('matches each clear to an injection of that name still on, and each one has its own key', () => {
    const at = (id: string, t: number) =>
      ev(id, t, 'fault.injected', {
        fault: 'link_flap@f1:3',
        kind: 'link_flap',
        owner: 'fabric',
        targets: ['f1:3'],
        repairable: false,
      })
    const clear = (id: string, t: number) => ev(id, t, 'fault.cleared', { fault: 'link_flap@f1:3' })
    const ep = parseEpisode(parseLines([head, at('a', 1), clear('x', 5), at('b', 10), clear('y', 15)].join('\n')))
    expect(ep.faults.map((f) => [f.start, f.end])).toEqual([
      [1, 5],
      [10, 15],
    ])
    expect(new Set(ep.faults.map((f) => f.key)).size).toBe(2)
  })

  it('leaves overlapping injections of one name on when a clear cannot say which it ends', () => {
    const at = (id: string, t: number) =>
      ev(id, t, 'fault.injected', {
        fault: 'link_flap@f1:3',
        kind: 'link_flap',
        owner: 'fabric',
        targets: ['f1:3'],
        repairable: false,
      })
    const ep = parseEpisode(
      parseLines([head, at('a', 1), at('b', 2), ev('x', 5, 'fault.cleared', { fault: 'link_flap@f1:3' })].join('\n')),
    )
    expect(ep.faults.map((f) => f.end)).toEqual([null, null])
    expect(ep.items.find((i) => i.key === 'x')?.sub).toMatch(/one of 2/)
  })

  it('ends where the evaluator cleared it, not inferred', () => {
    const cleared = ev('x', 9, 'fault.cleared', { fault: 'device_down@f2' })
    const f = fault(cleared, check(false))
    expect([f.end, f.inferred]).toEqual([9, undefined])
  })
})

describe('what the replay lists', () => {
  const head = fixture('client-prefix-acl-a2a.events.jsonl').split('\n')[0]
  const ev = (id: string, t: number, type: string, data: object, subject: string | null = null) =>
    JSON.stringify({ id, t, type: `nasma.${type}`, source: 'runner', subject, visibility: 'evaluator', data })
  const items = (...lines: string[]) => parseEpisode(parseLines([head, ...lines].join('\n'))).items

  it('shows a ticket as the text the agent received', () => {
    const [it] = items(
      ev('t', 1, 'trigger', {
        kind: 'ticket',
        org: 'access',
        to: 'access',
        text: 'Ticket from Acme',
        observation: 'slow',
      }),
    )
    expect(it).toMatchObject({ kind: 'ticket', detail: 'Ticket from Acme' })
    // From before `text`: the org's brief.
    const [old] = items(
      ev('t', 1, 'trigger', {
        kind: 'ticket',
        org: 'access',
        observation: 'slow',
        briefs: { access: 'Ticket from X' },
      }),
    )
    expect(old.detail).toBe('Ticket from X')
  })

  it('shows the early end and each device whose configuration changed', () => {
    const diff = ['@@ -2 +2 @@', '-port 1 admin=up mtu=1500', '+port 1 admin=down mtu=1500']
    const list = items(
      ev('r', 5, 'episode.resolved', { during: 'tail' }),
      ev('a', 6, 'snapshot', { node: 'a1', stage: 'after', text: '', diff }, 'a1'),
      ev('b', 6, 'snapshot', { node: 'f1', stage: 'after', text: '', diff: [] }, 'f1'),
      ev('c', 0, 'snapshot', { node: 'f1', stage: 'before', text: '' }, 'f1'),
    )
    expect(list.map((i) => [i.kind, i.title, i.sub])).toEqual([
      ['stop', 'Incident over', 'ended early, in the tail'],
      ['check', 'Configuration changed', 'a1 · 2 lines'],
    ])
    expect(list[1]).toMatchObject({ node: 'a1', detail: diff.slice(1).join('\n') })
  })
})

describe('scenarioTitle', () => {
  it('keeps the first clause and drops ticket lead-ins', () => {
    expect(scenarioTitle('Ticket to hosting; core switch f2 is down (every port), cutting off both.', 'x')).toBe(
      'Core switch f2 is down (every port), cutting off both',
    )
    expect(scenarioTitle("The web server's firewall drops HTTP from the customer only.", 'x')).toBe(
      "The web server's firewall drops HTTP from the customer only",
    )
    expect(scenarioTitle('', 'fallback')).toBe('fallback')
  })
})

describe('parseTopology', () => {
  const flat = {
    name: 'flat',
    orgs: { access: {} },
    switches: { a1: { org: 'access', role: 'edge' } },
    hosts: { client: { ip: '172.16.250.10', role: 'customer' } },
    links: [{ a: { node: 'client', port: 0 }, b: { node: 'a1', port: 1 } }],
  }

  it('reads a run from before routers as it did', () => {
    expect(parseTopology(flat).devices.map((d) => [d.id, d.kind])).toEqual([
      ['a1', 'switch'],
      ['client', 'customer'],
    ])
  })

  it('reads routers as devices of their organization, with their addresses', () => {
    const routed = {
      ...flat,
      routers: {
        r1: {
          org: 'access',
          role: 'border',
          interfaces: [
            { port: 1, ip: '10.1.0.1/24' },
            { port: 2, ip: '192.0.2.1/24' },
          ],
        },
      },
    }
    expect(parseTopology(routed).devices.find((d) => d.id === 'r1')).toEqual({
      id: 'r1',
      kind: 'router',
      org: 'access',
      role: 'border',
      label: 'r1',
      ip: '10.1.0.1/24, 192.0.2.1/24',
    })
  })
})

describe('operationTitle for routers', () => {
  it.each([
    ['route.add', { to: '10.1.0.0/24', via: '192.0.2.1' }, 'Route to 10.1.0.0/24 added'],
    ['route.add', { to: '10.3.0.0/25', via: 'blackhole' }, 'Blackhole route to 10.3.0.0/25'],
    ['bgp.neighbor.set', { neighbor: '192.0.2.1', admin: 'down' }, 'BGP session 192.0.2.1 down'],
    ['bgp.announce.delete', { prefix: '10.3.0.0/25' }, 'BGP withdraws 10.3.0.0/25'],
  ])('%s %j reads %s', (op, args, title) => {
    expect(operationTitle(op, args)).toBe(title)
  })
})
