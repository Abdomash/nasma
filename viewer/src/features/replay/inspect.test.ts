import { readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'
import { parseEpisode, parseLines } from '@/data/parse'
import { actionTitle, agentSummary, deviceSummary } from './inspect'

const dir = path.join(import.meta.dirname, '../../data/__fixtures__')
const ep = parseEpisode(
  parseLines(readFileSync(path.join(dir, 'client-prefix-acl-a2a.events.jsonl'), 'utf8')),
  JSON.parse(readFileSync(path.join(dir, 'client-prefix-acl-a2a.result.json'), 'utf8')),
)
const fix = ep.items.find((i) => i.operation === 'firewall.delete')!

describe('agentSummary', () => {
  it('counts what the agent did up to the moment', () => {
    const s = agentSummary(ep, 'hosting', ep.duration)
    expect(s.org).toBe('hosting')
    expect(s.controls.map((d) => d.id).sort()).toEqual(['h1', 'web'])
    expect(s).toMatchObject({ changes: 1, reads: 1, denied: 0, sent: 1 })
    expect(s.calls).toBeGreaterThan(0)
  })
  it('gives an agent in a team its own devices, and its manager the rest to read', () => {
    const team: typeof ep = {
      ...ep,
      agents: [
        { ...ep.agents.find((a) => a.id === 'hosting')!, nodes: ['h1'], below: ['web'] },
        {
          id: 'hosting/server',
          org: 'hosting',
          manager: 'hosting',
          nodes: ['web'],
          below: [],
          access: 'read',
          finishedAt: null,
        },
      ],
    }
    const manager = agentSummary(team, 'hosting', 0)
    expect(manager).toMatchObject({ manager: null, team: ['hosting/server'] })
    expect([manager.controls.map((d) => d.id), manager.readOnly.map((d) => d.id)]).toEqual([['h1'], ['web']])
    const server = agentSummary(team, 'hosting/server', 0)
    expect(server).toMatchObject({ manager: 'hosting', team: [], readOnly: [] })
    expect(server.controls.map((d) => d.id)).toEqual(['web'])
  })
  it('counts nothing before the agent started', () => {
    expect(agentSummary(ep, 'hosting', 0)).toMatchObject({ calls: 0, reads: 0, changes: 0, last: null })
  })
})

describe('deviceSummary', () => {
  it('shows the fault on the device until the agent repairs it', () => {
    expect(deviceSummary(ep, 'web', fix.t - 1e-6).fault?.kind).toBe('host_firewall')
    const after = deviceSummary(ep, 'web', fix.t)
    expect(after.fault).toBeNull()
    expect(after.changedBy?.actor).toBe('hosting')
    expect(after.workloads).toMatchObject([{ name: 'orders', role: 'to' }])
    expect(after.neighbours).toEqual(['h1'])
  })
})

describe('actionTitle', () => {
  it('names an action by its title, and apart from it whether it was denied or failed', () => {
    expect(actionTitle(fix)).toEqual({ title: 'Firewall rule removed', status: null })
    expect(actionTitle({ ...fix, ok: false })).toEqual({ title: 'Firewall rule removed', status: 'failed' })
    expect(actionTitle({ ...fix, ok: false, denied: 'policy', title: 'Firewall rule removed denied' })).toEqual({
      title: 'Firewall rule removed',
      status: 'denied',
    })
  })
})
