import type { Episode, Fault, Item, ItemKind, Sample } from '@/data/types'

export type AgentState = 'idle' | 'waiting' | 'acting' | 'done'

/** The filter switches on by default. The kinds that follow a switch come with it (`visibleKinds`). */
export const DEFAULT_KINDS = new Set(['fault', 'ticket', 'action', 'message'])

export interface Scene {
  activeFaults: Fault[]
  faultNodes: Set<string>
  degraded: Map<string, Fault>
  changed: Set<string>
  agentState: Map<string, AgentState>
  /** Actions in progress: wire from agent to device. */
  actions: Item[]
  /** Messages in flight, with progress 0..1. */
  messages: { item: Item; f: number }[]
  /** Monitors that have just raised an alert, with the alert: bell and outline on the monitor (`alertSources`). */
  alerting: Map<string, Item>
  /** Monitors whose alert was raised a moment ago: the tile shakes and its ring pops once. */
  freshAlerts: Set<string>
  /**
   * Alerts and tickets that have just reached an agent, waking it: an arrow from where the work came
   * from (the alert's monitor, the ticket's customer) to that agent.
   */
  wakes: { from: string; item: Item }[]
}

/** How long a wake arrow stays, in windows: long enough to be read at any speed. */
const WAKE = 2.5

/** The device a ticket comes from: the topology's customer, else the first workload's client. */
export function ticketSource(ep: Episode): string | null {
  const ids = new Set(ep.topology.devices.map((d) => d.id))
  const c = ep.topology.customer ?? ep.workloads?.[0]?.client
  return c && ids.has(c) ? c : null
}

/**
 * Where an alert came from: the monitors of the org that raised it, only the ones it is about when it
 * names any (a probe's own host). An org with no monitor on the topology watches from outside it, so its
 * alert is drawn on the devices it is about. Logs from before `nodes` name them only in the text
 * (`host=amon`). A delivered alert asks the alert it delivers, when it names one.
 */
export function alertSources(ep: Episode, alert: Item): string[] {
  const src = alert.origin ?? alert
  const devs = ep.topology.devices
  const about = src.nodes ?? [...(src.detail ?? '').matchAll(/\b(?:host|switch)=([\w.-]+)/g)].map((m) => m[1])
  const named = about.filter((n) => devs.some((d) => d.id === n))
  const org = src.from ?? src.actor
  const monitors = devs.filter((d) => d.kind === 'monitor' && d.org != null && d.org === org).map((d) => d.id)
  const own = monitors.filter((m) => named.includes(m))
  return own.length ? own : monitors.length ? monitors : named
}

/** The agent an alert went to: the one it was delivered to, else its org's own, else the one agent over every org. */
export function alertAgent(ep: Episode, alert: Pick<Item, 'actor' | 'peer'>): string | null {
  if (alert.peer && ep.agents.some((a) => a.id === alert.peer)) return alert.peer
  const org = alert.actor
  if (!org) return null
  return (ep.agents.find((a) => a.org === org && !a.manager) ?? ep.agents.find((a) => !a.org))?.id ?? null
}

export function sceneAt(ep: Episode, now: number, win: number): Scene {
  const activeFaults = ep.faults.filter((f) => f.start <= now && (f.end == null || now < f.end))
  const faultNodes = new Set<string>()
  const degraded = new Map<string, Fault>()
  for (const f of activeFaults)
    for (const t of f.targets) {
      if (t.link) degraded.set(t.link, f)
      else faultNodes.add(t.node)
    }
  const changed = new Set([...ep.changed].filter(([, t]) => t <= now).map(([n]) => n))

  const actions: Item[] = []
  const messages: Scene['messages'] = []
  const alerting = new Map<string, Item>()
  const freshAlerts = new Set<string>()
  const wakes: Scene['wakes'] = []
  const customer = ticketSource(ep)
  const lastSeen = new Map<string, number>()
  const involved = new Set<string>()
  const inTeam = new Set(ep.agents.filter((a) => a.manager).map((a) => a.id))
  const teamOrgs = new Set(ep.agents.filter((a) => a.manager).map((a) => a.org))
  for (const i of ep.items) {
    if (i.t > now) break
    if (i.kind === 'action' && now <= i.t + Math.max(win * 1.3, i.seconds ?? 0)) actions.push(i)
    if (i.kind === 'message' && now <= i.t + win * 1.6) messages.push({ item: i, f: (now - i.t) / (win * 1.6) })
    if (i.kind === 'alert' && i.delivered && now <= i.t + win * WAKE)
      for (const d of alertSources(ep, i)) wakes.push({ from: d, item: i })
    if (i.kind === 'ticket' && customer && now <= i.t + win * WAKE) wakes.push({ from: customer, item: i })
    if (i.kind === 'alert' && !i.delivered && now <= i.t + win * 1.3)
      for (const d of alertSources(ep, i)) {
        alerting.set(d, i)
        // Only while the alert is this new, so redrawing the tiles later doesn't shake them again.
        if (now - i.t < win * 0.45) freshAlerts.add(d)
      }
    if ((i.kind === 'action' || i.kind === 'turn' || i.kind === 'message') && i.actor) {
      lastSeen.set(i.actor, i.t)
      involved.add(i.actor)
    }
    // A ticket or a delivered alert is the agent's it went to. A raised alert is its org's, unless the org has a
    // team: then only its delivery says which agent of the team got it.
    if ((i.kind === 'ticket' || i.kind === 'alert') && i.actor) {
      if (i.peer && inTeam.has(i.peer)) involved.add(i.peer)
      else if (i.delivered || i.kind === 'ticket' || !teamOrgs.has(i.actor)) involved.add(i.actor)
    }
    if (i.kind === 'message' && i.peer) involved.add(i.peer)
  }
  const agentState = new Map<string, AgentState>()
  for (const a of ep.agents) {
    const seen = lastSeen.get(a.id)
    if (a.finishedAt != null && a.finishedAt <= now) agentState.set(a.id, 'done')
    else if (seen != null && now - seen <= win * 1.5) agentState.set(a.id, 'acting')
    else if (involved.has(a.id) || (a.org && !a.manager && involved.has(a.org))) agentState.set(a.id, 'waiting')
    else agentState.set(a.id, 'idle')
  }
  return {
    activeFaults,
    faultNodes,
    degraded,
    changed,
    agentState,
    actions,
    messages,
    alerting,
    freshAlerts,
    wakes,
  }
}

/** Index of the last item at or before `now` among `items`. */
export function currentIndex(items: Item[], now: number): number {
  let lo = 0
  let hi = items.length - 1
  let ans = -1
  while (lo <= hi) {
    const m = (lo + hi) >> 1
    if (items[m].t <= now + 1e-9) {
      ans = m
      lo = m + 1
    } else hi = m - 1
  }
  return ans
}

/** Shortest path between two devices, by hops. */
export function path(ep: Episode, from: string, to: string): string[] {
  const adj = new Map<string, string[]>()
  for (const l of ep.topology.links) {
    adj.set(l.a.node, [...(adj.get(l.a.node) ?? []), l.b.node])
    adj.set(l.b.node, [...(adj.get(l.b.node) ?? []), l.a.node])
  }
  const prev = new Map<string, string | null>([[from, null]])
  const queue = [from]
  while (queue.length) {
    const n = queue.shift()!
    if (n === to) break
    for (const m of adj.get(n) ?? [])
      if (!prev.has(m)) {
        prev.set(m, n)
        queue.push(m)
      }
  }
  if (!prev.has(to)) return []
  const out = [to]
  while (prev.get(out[0])) out.unshift(prev.get(out[0])!)
  return out
}

/** Where a path first meets a broken device or link: the index of the device past it, or null. */
export function firstBreak(p: string[], faultNodes: Set<string>, degraded: Map<string, unknown>): number | null {
  for (let i = 1; i < p.length; i++)
    if (faultNodes.has(p[i]) || degraded.has([p[i - 1], p[i]].sort().join('|'))) return i
  return null
}

/** The last workload sample that completed by `now`, or null. Samples are sorted by start. */
export function lastSample(samples: Sample[], now: number): Sample | null {
  for (let i = samples.length - 1; i >= 0; i--) if (samples[i].end <= now) return samples[i]
  return null
}

/** Item kinds that follow a filter switch: checks and recovery go with faults, alerts with tickets. */
export function visibleKinds(kinds: Set<string>): (k: ItemKind) => boolean {
  return (k) =>
    kinds.has(k) ||
    (['fault-cleared', 'check', 'recovered', 'stop'].includes(k) && kinds.has('fault')) ||
    (k === 'alert' && kinds.has('ticket'))
}
