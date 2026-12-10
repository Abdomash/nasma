import { readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'
import { toResult } from './index'
import { parseEpisode, parseLines } from './parse'
import type { RawEvent } from './types'

// Episodes recorded fresh from the simulator by scripts/viewer_fixtures.py. Its `--check` (in the
// Python tests) fails when the runner stops writing a field these hold; this test fails when the
// viewer reads a field they do not hold. Between them, a field renamed on either side fails a check.

/* eslint-disable @typescript-eslint/no-explicit-any */

const dir = path.join(import.meta.dirname, '__fixtures__', 'fresh')
const read = (name: string) => readFileSync(path.join(dir, name), 'utf8')
const NAMES = ['client-prefix-acl-a2a', 'fabric-blackhole-alert-a2a-teams']

/**
 * Fields the viewer reads that these runs leave out, as `<event type or summary>.<path>`, the path
 * running through the event itself (`nasma.operation.subject`, `nasma.trigger.data.agents`): names it
 * falls back from for older logs, and parts a plan may omit. Add one only for such a reason.
 */
const OPTIONAL = new Set([
  // Logs from before `agents.started` name the agents in their one trigger.
  'nasma.trigger.data.agents',
  // A workload without params runs from the topology's customer to its service.
  'nasma.episode.started.data.plan.scenario.workloads[].params',
  // Only a model call that failed, or that the provider refused, has these.
  'nasma.agent.turn.data.error',
  'nasma.agent.turn.data.rejected',
])

/** `value`, recording each path read on it and whether any read found something there. */
function watch(value: any, at: string, seen: Map<string, boolean>): any {
  if (value === null || typeof value !== 'object') return value
  return new Proxy(value, {
    get(o, k, r) {
      const v = Reflect.get(o, k, r)
      if (typeof k !== 'string') return v
      if (Array.isArray(o)) return /^\d+$/.test(k) ? watch(v, `${at}[]`, seen) : v
      if (k === 'toJSON') return v
      const p = `${at}.${k}`
      seen.set(p, (seen.get(p) ?? false) || v !== undefined)
      return watch(v, p, seen)
    },
  })
}

/** The paths of a recorded episode the viewer read and never found, with the episode it made. */
function parseWatched(name: string, change = (e: RawEvent) => e) {
  const seen = new Map<string, boolean>()
  const events = parseLines(read(`${name}.events.jsonl`))
    .map(change)
    .map((e) => watch(e, e.type, seen) as RawEvent)
  const summary = watch(JSON.parse(read(`${name}.summary.json`)), 'summary', seen)
  const result = toResult(summary)
  const ep = parseEpisode(events, summary)
  const missing = [...seen].filter(([p, found]) => !found && !OPTIONAL.has(p)).map(([p]) => p)
  return { ep, result, missing, events }
}

describe('what the runner writes, as the viewer reads it', () => {
  it.each(NAMES)('%s: every field the viewer reads is in a fresh run', (name) => {
    expect(parseWatched(name).missing).toEqual([])
  })

  it('notices a field of the event itself going missing, not only one of its data', () => {
    const drop = (e: RawEvent) => {
      const copy: Partial<RawEvent> = { ...e }
      delete copy.subject
      return copy as RawEvent
    }
    expect(parseWatched('client-prefix-acl-a2a', drop).missing).toContain('nasma.operation.subject')
  })

  it('has every event kind the viewer reads but `fault.cleared`', () => {
    const kinds = new Set(NAMES.flatMap((n) => parseWatched(n).events.map((e) => e.type.replace(/^nasma\./, ''))))
    for (const k of [
      'episode.started',
      'episode.phase',
      'episode.resolved',
      'fault.injected',
      'fault.check',
      'agents.started',
      'trigger',
      'alert',
      'operation',
      'channel.message',
      'team.message',
      'agent.turn',
      'agent.finished',
      'budget.stop',
      'workload.summary',
      'workload.sample',
      'sensor.metric',
      'snapshot',
    ])
      expect(kinds).toContain(k)
  })

  it('reads the outcome, the faults and the timeline of a fresh run', () => {
    const { ep, result } = parseWatched('client-prefix-acl-a2a')
    expect(result).toMatchObject({ completed: true, valid: true, recovered: true, trigger: 'ticket' })
    expect(result.ttr).toBeGreaterThan(0)
    expect(result.faults).toEqual([expect.objectContaining({ owner: 'hosting', targets: ['web'] })])
    expect(ep.faults[0]).toMatchObject({ kind: 'host_firewall', owner: 'hosting', inferred: true })
    expect(ep.recoveredAt).toBeGreaterThan(ep.injectionAt!)
    expect(ep.workloads).toMatchObject([{ name: 'orders', client: 'client', servers: ['web'] }])
    const ticket = ep.items.find((i) => i.kind === 'ticket')!
    expect(ticket.detail).toMatch(/^Ticket from/)
    const kinds = new Set(ep.items.map((i) => i.title))
    for (const t of ['Fault injected', 'Ticket', 'Request', 'Reply', 'Incident over', 'Service recovered'])
      expect(kinds).toContain(t)
  })

  it('reads a team, its alerts and its metrics', () => {
    const { ep } = parseWatched('fabric-blackhole-alert-a2a-teams')
    expect(ep.agents.some((a) => a.manager)).toBe(true)
    expect(ep.items.some((i) => i.kind === 'alert' && i.delivered && i.origin)).toBe(true)
    expect(ep.items.some((i) => i.title === 'Team message')).toBe(true)
    expect(ep.metrics.length).toBeGreaterThan(0)
  })
})
