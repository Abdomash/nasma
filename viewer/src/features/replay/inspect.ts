import type { Device, Episode, Fault, Item } from '@/data/types'
import { lastSample, type AgentState } from './scene'

/**
 * An action in a few plain words: its title ("Flows deleted", "Port 3 up"), and apart from it the word
 * for when it was denied or failed, so the title never says it was done when it was not.
 */
export const actionTitle = (i: Item): { title: string; status: 'denied' | 'failed' | null } =>
  i.denied
    ? { title: i.title.replace(/ denied$/, ''), status: 'denied' }
    : { title: i.title, status: i.ok ? null : 'failed' }

/** What a click on the canvas selected. */
export type Selection = { kind: 'link' | 'device' | 'agent'; id: string }

export interface AgentSummary {
  id: string
  org: string | null
  /** In a team: the agent above it, and the agents directly under it. */
  manager: string | null
  team: string[]
  /** Devices it can operate. */
  controls: Device[]
  /** Devices of the agents under it that it can read but not change. */
  readOnly: Device[]
  calls: number
  input: number
  output: number
  costUsd: number
  /** Prompt size of its latest model call: how much context it is carrying. */
  context: number | null
  reads: number
  changes: number
  denied: number
  sent: number
  received: number
  last: Item | null
}

/** An agent's activity up to `now`. */
export function agentSummary(ep: Episode, id: string, now: number): AgentSummary {
  const agent = ep.agents.find((a) => a.id === id)
  const org = agent?.org ?? null
  // What its team gives it: its own devices, and those under it when it may change them too.
  const own = agent?.nodes && [...agent.nodes, ...(agent.access === 'write' ? agent.below : [])]
  const s: AgentSummary = {
    id,
    org,
    manager: agent?.manager ?? null,
    team: ep.agents.filter((a) => a.manager === id).map((a) => a.id),
    controls: ep.topology.devices.filter((d) => (own ? own.includes(d.id) : org ? d.org === org : d.org)),
    readOnly: ep.topology.devices.filter((d) => agent?.access === 'read' && agent.below.includes(d.id)),
    calls: 0,
    input: 0,
    output: 0,
    costUsd: 0,
    context: null,
    reads: 0,
    changes: 0,
    denied: 0,
    sent: 0,
    received: 0,
    last: null,
  }
  for (const i of ep.items) {
    if (i.t > now) break
    if (i.kind === 'turn' && i.actor === id && i.usage) {
      s.calls++
      s.input += i.usage.input
      s.output += i.usage.output
      s.costUsd += i.usage.costUsd
      s.context = i.usage.input
    }
    if (i.kind === 'action' && i.actor === id) {
      if (i.denied) s.denied++
      else if (i.write) s.changes++
      else s.reads++
      s.last = i
    }
    if (i.kind === 'message' && i.actor === id) {
      s.sent++
      s.last = i
    }
    if (i.kind === 'message' && i.peer === id) s.received++
  }
  return s
}

export interface DeviceSummary {
  device: Device
  neighbours: string[]
  fault: Fault | null
  changedBy: Item | null
  /** Workloads that start or end here, with their state now. */
  workloads: { name: string; role: 'from' | 'to'; ok: number; total: number; healthy: boolean | null }[]
  recent: Item[]
}

export function deviceSummary(ep: Episode, id: string, now: number): DeviceSummary {
  const device = ep.topology.devices.find((d) => d.id === id)!
  const neighbours = ep.topology.links.flatMap((l) =>
    l.a.node === id ? [l.b.node] : l.b.node === id ? [l.a.node] : [],
  )
  const fault =
    ep.faults.find(
      (f) => f.start <= now && (f.end == null || now < f.end) && f.targets.some((t) => t.node === id && !t.link),
    ) ?? null
  const mine = ep.items.filter((i) => i.t <= now && i.node === id && (i.kind === 'action' || i.kind === 'fault'))
  const changedBy = mine.find((i) => i.kind === 'action' && i.write && i.ok && !i.denied) ?? null
  const workloads = ep.workloads
    .filter((w) => w.client === id || w.servers.includes(id))
    .map((w) => {
      const done = w.samples.filter((s) => s.end <= now)
      const last = lastSample(w.samples, now)
      return {
        name: w.name,
        role: (w.client === id ? 'from' : 'to') as 'from' | 'to',
        ok: done.filter((s) => s.ok).length,
        total: done.length,
        healthy: last ? last.ok : null,
      }
    })
  return { device, neighbours, fault, changedBy, workloads, recent: mine.slice(-3).reverse() }
}

export const STATE_LABEL: Record<AgentState, string> = {
  idle: 'Idle',
  waiting: 'Waiting',
  acting: 'Acting',
  done: 'Finished',
}
