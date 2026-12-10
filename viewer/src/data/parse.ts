import type {
  Agent,
  Budget,
  Device,
  DeviceKind,
  Episode,
  Fault,
  FaultTarget,
  Item,
  Link,
  Metric,
  RawEvent,
  Sample,
  Topology,
  Workload,
} from './types'
import { className } from '@/lib/faults'
import { fmtAt } from '@/lib/utils'

/* eslint-disable @typescript-eslint/no-explicit-any */

export function parseLines(text: string): RawEvent[] {
  const out: RawEvent[] = []
  for (const line of text.split('\n')) {
    const s = line.trim()
    if (!s) continue
    try {
      out.push(JSON.parse(s))
    } catch {
      // A run that was killed can leave a half-written last line.
    }
  }
  return out
}

const kindOf = (e: RawEvent) => e.type.replace(/^nasma\./, '')

/** Why the agents stopped (`budget.stop`), as the sub of its item. */
const STOP_SUB: Record<string, string> = {
  all_agents_finished: 'every agent done',
  call_budget_exhausted: 'out of calls',
  token_budget_exhausted: 'out of tokens',
}
export const linkId = (a: string, b: string) => [a, b].sort().join('|')

function deviceKind(role: string, label: string, isSwitch: boolean): DeviceKind {
  if (isSwitch) return 'switch'
  if (role === 'customer') return /phone|mobile|subscriber|ue\b/i.test(label) ? 'phone' : 'customer'
  if (role === 'monitor') return 'monitor'
  if (['service', 'cloud', 'edge_app', 'server'].includes(role)) return 'server'
  return 'host'
}

export function parseTopology(raw: any): Topology {
  const devices: Device[] = []
  for (const [id, s] of Object.entries<any>(raw.switches ?? {}))
    devices.push({ id, kind: 'switch', org: s.org ?? null, role: s.role ?? 'switch', label: s.label || id })
  for (const [id, h] of Object.entries<any>(raw.hosts ?? {}))
    devices.push({
      id,
      kind: deviceKind(h.role ?? '', h.label ?? '', false),
      org: h.org ?? null,
      role: h.role ?? 'host',
      label: h.label || id,
      ip: h.ip,
    })
  // Routers (topologies where organizations meet at routers); runs before them have none.
  for (const [id, r] of Object.entries<any>(raw.routers ?? {}))
    devices.push({
      id,
      kind: 'router',
      org: r.org ?? null,
      role: r.role ?? 'router',
      label: r.label || id,
      ip: (r.interfaces ?? []).map((i: any) => i.ip).join(', ') || undefined,
    })
  const links: Link[] = (raw.links ?? []).map((l: any) => ({
    id: linkId(l.a.node, l.b.node),
    a: { node: l.a.node, port: l.a.port },
    b: { node: l.b.node, port: l.b.port },
    rateMbit: l.rate_mbit,
    delayMs: l.delay_ms,
  }))
  return {
    name: raw.name ?? 'topology',
    description: raw.description,
    customer: raw.customer,
    service: raw.service,
    orgs: Object.keys(raw.orgs ?? {}),
    devices,
    links,
  }
}

function parseTarget(s: string, topo: Topology): FaultTarget {
  const m = /^(.+):(\d+)$/.exec(s)
  if (!m) return { node: s }
  const node = m[1]
  const port = Number(m[2])
  const link = topo.links.find(
    (l) => (l.a.node === node && l.a.port === port) || (l.b.node === node && l.b.port === port),
  )
  return { node, port, link: link?.id }
}

function faultShort(kind: string, p: Record<string, any>): string {
  switch (kind) {
    case 'port_down':
      return 'down'
    case 'link_flap':
      return 'flapping'
    case 'mtu_mismatch':
      return `MTU ${p.mtu ?? 1000}`
    case 'rate_limit':
      return p.rate_kbit
        ? `${p.rate_kbit >= 1000 ? `${p.rate_kbit / 1000} Mbit/s` : `${p.rate_kbit} kbit/s`}`
        : 'rate limit'
    case 'link_impairment': {
      const parts = []
      if (p.loss_pct != null) parts.push(`${p.loss_pct}% loss`)
      if (p.delay_ms != null) parts.push(p.delay_ms >= 1000 ? `${p.delay_ms / 1000} s delay` : `${p.delay_ms} ms delay`)
      if (p.corrupt_pct != null) parts.push(`${p.corrupt_pct}% corrupt`)
      if (p.jitter_ms != null) parts.push(`${p.jitter_ms} ms jitter`)
      return parts[0] ?? 'impaired'
    }
    default:
      return kind.replace(/_/g, ' ')
  }
}

/** Human titles for gateway operations; anything unknown falls back to its name. */
export function operationTitle(op: string, args: Record<string, any>): string {
  switch (op) {
    case 'probe.http':
      return 'HTTP probe'
    case 'probe.ping':
      return 'Ping'
    case 'probe.traceroute':
      return 'Traceroute'
    case 'switch.ports':
      return 'Ports read'
    case 'switch.flows':
      return 'Flow table read'
    case 'switch.config':
      return 'Switch config read'
    case 'switch.qdiscs':
      return 'Queues read'
    case 'host.interfaces':
      return 'Interfaces read'
    case 'host.routes':
      return 'Routes read'
    case 'host.firewall':
      return 'Firewall read'
    case 'controller.view':
      return 'Controller view read'
    case 'port.set':
      if (args.admin) return `Port ${args.port} ${args.admin}`
      if (args.mtu) return `Port ${args.port} MTU ${args.mtu}`
      return 'Port changed'
    case 'flow.add':
      return 'Flow added'
    case 'flow.delete':
      return 'Flows deleted'
    case 'qdisc.set':
      return 'Queues changed'
    case 'qdisc.clear':
      return 'Queues cleared'
    case 'controller.set':
      return args.target ? 'Controller set' : 'Controller disconnected'
    case 'fail_mode.set': {
      const mode = args.fail_mode ?? args.mode
      return mode ? `Fail mode set to ${mode}` : 'Fail mode set'
    }
    case 'firewall.add':
      return 'Firewall rule added'
    case 'firewall.delete':
      return 'Firewall rule removed'
    case 'interface.set':
      return 'Interface changed'
    case 'route.add':
      return args.via === 'blackhole' ? `Blackhole route to ${args.to}` : `Route to ${args.to} added`
    case 'route.delete':
      return `Route to ${args.to} deleted`
    case 'bgp.summary':
      return 'BGP sessions read'
    case 'bgp.routes':
      return 'BGP routes read'
    case 'bgp.neighbor.set':
      return `BGP session ${args.neighbor} ${args.admin}`
    case 'bgp.filter.add':
      return `BGP filter refuses ${args.prefix}`
    case 'bgp.filter.delete':
      return `BGP filter accepts ${args.prefix}`
    case 'bgp.announce.add':
      return `BGP announces ${args.prefix}`
    case 'bgp.announce.delete':
      return `BGP withdraws ${args.prefix}`
    case 'shell.host':
      return 'Shell on host'
    case 'shell.switch':
      return 'Shell on switch'
    default: {
      const s = op.replace(/[._]/g, ' ')
      return s.charAt(0).toUpperCase() + s.slice(1)
    }
  }
}

const firstLine = (s: unknown, n = 140) => {
  const t = String(s ?? '').split('\n')[0]
  return t.length > n ? `${t.slice(0, n - 1)}…` : t
}

export const capitalize = (s: string) => s.charAt(0).toUpperCase() + s.slice(1)

/** Build the replay model of one episode from its events (and its results row, when known). */
export function parseEpisode(events: RawEvent[], result?: any): Episode {
  const started = events.find((e) => kindOf(e) === 'episode.started')
  if (!started) throw new Error('No episode.started event: is this a NASMA events.jsonl?')
  const plan = started.data.plan ?? {}
  const topology = parseTopology(plan.topology ?? {})
  const sc = plan.scenario ?? {}

  const phases: Episode['phases'] = []
  const faults: Fault[] = []
  const items: Item[] = []
  const metrics: Metric[] = []
  const changed = new Map<string, number>()
  const samples = new Map<string, Sample[]>()
  /** Each workload's client and the servers it reaches, as the runner recorded them. */
  const hosts: Record<string, { client?: string; servers?: string[] }> = {}
  let agentNames: string[] = []
  let roster: Record<string, any> = {}
  const finished = new Map<string, number>()
  let injectionAt: number | null = null
  let duration = 0

  const push = (e: RawEvent, it: Omit<Item, 'key' | 't' | 'raw'>) => items.push({ key: e.id, t: e.t, raw: e, ...it })

  for (const e of events) {
    duration = Math.max(duration, e.t)
    const k = kindOf(e)
    const d = e.data ?? {}
    switch (k) {
      case 'episode.phase':
        phases.push({ name: d.phase, t: e.t })
        if (d.phase === 'inject' && injectionAt == null) injectionAt = e.t
        break
      case 'fault.injected': {
        const targets = (d.targets ?? []).map((s: string) => parseTarget(String(s), topology))
        const short = faultShort(d.kind, d.params ?? {})
        faults.push({
          key: e.id,
          id: d.fault,
          // Logs from before `repairable` hold only faults a repair can clear.
          repairable: d.repairable !== false,
          kind: d.kind,
          cls: d.class ?? d.kind,
          owner: d.owner ?? null,
          targets,
          params: d.params ?? {},
          short,
          start: e.t,
          end: null,
        })
        injectionAt = injectionAt ?? e.t
        push(e, {
          kind: 'fault',
          actor: 'evaluator',
          node: targets[0]?.node,
          title: 'Fault injected',
          sub: `${className(d.class ?? d.kind)} on ${targets.map((t: FaultTarget) => t.link?.replace('|', ' — ') ?? t.node).join(', ')}`,
        })
        break
      }
      case 'fault.cleared': {
        // The injection of that name still on. With several on at once, the log can't say which this ends.
        const on = faults.filter((x) => x.id === d.fault && x.end == null)
        if (on.length === 1) on[0].end = e.t
        const sub = on.length > 1 ? `${d.fault} · one of ${on.length} on; the log does not say which` : (d.fault ?? '')
        push(e, { kind: 'fault-cleared', actor: 'evaluator', title: 'Fault cleared', sub })
        break
      }
      case 'fault.check':
        push(e, {
          kind: 'check',
          actor: 'evaluator',
          title: d.active ? 'Root cause still active' : 'Root cause gone',
          sub: d.fault ?? '',
        })
        break
      case 'agents.started':
        agentNames = d.agents ?? agentNames
        roster = d.roster ?? roster
        break
      case 'trigger':
        agentNames = d.agents ?? agentNames
        if (d.kind === 'alert')
          push(e, {
            kind: 'alert',
            actor: d.org ?? null,
            peer: d.to ?? null,
            title: 'Alert delivered',
            sub: d.org ?? '',
            detail: d.text,
            delivered: true,
            origin: items.find((i) => i.key === d.cause && i.kind === 'alert'),
          })
        else if (d.kind === 'ticket' || !d.kind)
          // What the agent was told; logs from before `text` hold it in the org's brief.
          push(e, {
            kind: 'ticket',
            actor: d.org ?? null,
            peer: d.to ?? null,
            title: 'Ticket',
            sub: d.org ?? '',
            detail: d.text ?? d.briefs?.[d.to ?? d.org] ?? d.observation,
          })
        else
          push(e, {
            kind: 'ticket',
            actor: d.org ?? null,
            peer: d.to ?? null,
            title: capitalize(d.kind),
            sub: d.org ?? '',
            detail: d.text,
          })
        break
      case 'alert':
        push(e, {
          kind: 'alert',
          actor: d.org ?? null,
          from: d.monitor ?? d.org ?? null,
          node: d.node ?? null,
          nodes: d.nodes,
          title: 'Alert',
          sub: firstLine(d.text, 60),
          detail: d.text,
        })
        break
      case 'operation': {
        const actor = d.actor ?? {}
        if (actor.kind === 'evaluator') break
        const isMonitor = actor.kind === 'monitor'
        const name = isMonitor ? `monitor:${actor.org}` : (actor.name ?? e.source)
        const node = e.subject ?? d.arguments?.host ?? d.arguments?.switch ?? null
        const title = operationTitle(d.operation, d.arguments ?? {})
        if (d.writes && d.ok && !d.denied_by && node && !isMonitor && !changed.has(node)) changed.set(node, e.t)
        push(e, {
          kind: isMonitor ? 'monitor' : 'action',
          actor: name,
          node,
          title: d.denied_by ? `${title} denied` : title,
          sub: node ?? '',
          // A call refused before it ran has no `writes`: a change is named set, add, delete or clear.
          write: d.writes ?? /\.(set|add|delete|clear)$/.test(d.operation),
          ok: !!d.ok,
          denied: d.denied_by ?? null,
          seconds: d.seconds ?? 0,
          operation: d.operation,
          detail: firstLine(d.output, 400),
        })
        break
      }
      case 'channel.message': {
        const title = d.kind === 'request' ? 'Request' : d.kind === 'response' ? 'Reply' : 'Message'
        push(e, { kind: 'message', actor: d.sender, peer: d.recipient, title, sub: '', detail: d.text })
        break
      }
      case 'team.message':
        // Inside one org's team, between an agent and its manager: drawn like any message between agents.
        push(e, { kind: 'message', actor: d.sender, peer: d.recipient, title: 'Team message', sub: '', detail: d.text })
        break
      case 'agent.turn': {
        // an external agent's turn is one run of its CLI, which reports how many tools it called
        const run = typeof d.tool_calls === 'number'
        const n = run ? d.tool_calls : (d.tool_calls ?? []).length
        // A call that failed, was refused or was cut off at the deadline has no usage, and is not counted as a call.
        const title = d.rejected
          ? d.stop_reason === 'model_context_window_exceeded'
            ? 'Context window full'
            : 'Request refused'
          : d.error
            ? 'Model call failed'
            : d.stop_reason === 'deadline'
              ? 'Cut off at the deadline'
              : run
                ? 'Agent run'
                : 'Model call'
        push(e, {
          kind: 'turn',
          actor: e.source,
          usage:
            d.usage || run
              ? {
                  input: d.usage?.prompt_tokens ?? 0,
                  output: d.usage?.completion_tokens ?? 0,
                  reasoning: d.usage?.reasoning_tokens ?? 0,
                  cached: d.usage?.cached_tokens ?? 0,
                  costUsd: d.usage?.cost_usd ?? 0,
                  latencyS: d.usage?.latency_s ?? 0,
                }
              : undefined,
          title,
          sub: d.usage || run ? `${n} ${n === 1 ? 'tool call' : 'tool calls'}` : '',
          detail: firstLine(run ? d.cli_error : (d.error ?? d.content), 400),
        })
        break
      }
      case 'agent.finished':
        finished.set(e.source, e.t)
        break
      case 'episode.resolved':
        push(e, {
          kind: 'stop',
          actor: null,
          title: 'Incident over',
          sub: d.during === 'act' ? 'ended early, while agents worked' : 'ended early, in the tail',
        })
        break
      case 'snapshot': {
        // The configuration changes NASMA scores: each device's after-snapshot, against the one before the fault.
        const diff: string[] = d.diff ?? []
        if (d.stage !== 'after' || !diff.length) break
        const lines = diff.filter((l) => !l.startsWith('@@'))
        push(e, {
          kind: 'check',
          actor: 'evaluator',
          node: d.node ?? e.subject,
          title: 'Configuration changed',
          sub: `${d.node ?? e.subject} · ${lines.length} ${lines.length === 1 ? 'line' : 'lines'}`,
          detail: lines.join('\n'),
        })
        break
      }
      case 'baseline.check':
        // Legitimate policy of the scenario that an agent removed: scored as a side effect.
        if (!d.kept)
          push(e, {
            kind: 'check',
            actor: 'evaluator',
            node: d.node ?? e.subject,
            title: 'Baseline rule removed',
            sub: d.node ?? e.subject ?? '',
            detail: d.rule,
          })
        break
      case 'budget.stop':
        push(e, {
          kind: 'stop',
          actor: null,
          title: 'Agents stopped',
          sub: STOP_SUB[d.reason] ?? String(d.reason ?? '').replace(/_/g, ' '),
        })
        break
      case 'workload.summary':
        Object.assign(hosts, d.hosts)
        break
      case 'workload.sample': {
        const name = d.workload ?? e.source
        if (!samples.has(name)) samples.set(name, [])
        samples.get(name)!.push({
          start: d.started_at ?? e.t,
          end: d.completed_at ?? e.t,
          ok: !!d.success && d.content_correct !== false,
          detail: d.detail ?? '',
        })
        break
      }
      case 'sensor.metric': {
        const org = e.visibility.startsWith('org:') ? e.visibility.slice(4) : ''
        for (const m of d.metrics ?? [])
          metrics.push({ t: m.t ?? e.t, name: m.name, value: m.value, labels: m.labels ?? {}, org })
        break
      }
    }
  }

  // A fault an agent repaired has no `fault.cleared`: only the end-of-episode check says it is gone,
  // not when it went. End it, marked inferred, at the latest successful agent write on one of its
  // devices before that check (the latest change that can have repaired it), else at the check. With no
  // check, or one that found it active, it stays on to the end, as does a fault no repair can clear
  // (a flapping link, which the evaluator drives until it clears it).
  for (const f of faults) {
    if (f.end != null || !f.repairable) continue
    const check = items.find((i) => i.kind === 'check' && i.raw.data?.fault === f.id)
    if (!check || check.raw.data?.active) continue
    const nodes = new Set(f.targets.map((t) => t.node))
    const writes = items.filter(
      (i) =>
        i.kind === 'action' &&
        i.write &&
        i.ok &&
        !i.denied &&
        i.t > f.start &&
        i.t <= check.t &&
        nodes.has(i.node ?? ''),
    )
    const last = writes.reduce<Item | undefined>((a, i) => (a && a.t >= i.t ? a : i), undefined)
    f.end = last?.t ?? check.t
    f.inferred = true
    items.push({
      key: `${f.key}:inferred-end`,
      kind: 'fault-cleared',
      t: f.end,
      actor: 'evaluator',
      node: last?.node ?? f.targets[0]?.node,
      title: 'Fault cleared, inferred',
      sub: f.id,
      inferred: last
        ? `No event says when this fault went away. The check at ${fmtAt(check.t)} found it gone, and this was the last change an agent made to its devices before then (${last.title} on ${last.node}), so the replay ends it here. It may have gone earlier.`
        : `No event says when this fault went away. The check at ${fmtAt(check.t)} found it gone, and no agent changed its devices, so the replay ends it at the check.`,
      raw: check.raw,
    })
  }

  // Recovery, as the evaluator scored it: only an episode with a fault that it scored recovered, at
  // the time the last workload was verified (a failed or no-fault run can still have some verified).
  let recoveredAt: number | null = null
  const healthy = Object.entries<any>(result?.recovery ?? {}).filter(([, r]) => r?.recovery_success)
  if (result?.recovered && (result.faults?.length || faults.length) && healthy.length) {
    recoveredAt = Math.max(...healthy.map(([, r]) => r.recovery_verified_at ?? 0))
    items.push({
      key: 'recovered',
      kind: 'recovered',
      t: recoveredAt,
      actor: null,
      title: 'Service recovered',
      sub: healthy.map(([name]) => name).join(', ') + ' healthy',
      raw: started,
    })
  }

  // Workloads: the hosts the runner recorded. Logs from before that read them from the plan, where a
  // workload's parameters sit beside its kind, and each runs from the customer to the service by default.
  const planned: any[] = sc.workloads ?? []
  const names = new Set([...Object.keys(hosts), ...planned.map((w) => w.name ?? w.kind), ...samples.keys()])
  const workloads: Workload[] = [...names].map((name) => {
    const w = planned.find((x) => (x.name ?? x.kind) === name) ?? {}
    return {
      name,
      kind: w.kind ?? name,
      ...(hosts[name]
        ? { client: hosts[name].client ?? '', servers: hosts[name].servers ?? [] }
        : plannedHosts(w, topology)),
      samples: (samples.get(name) ?? []).sort((a, b) => a.start - b.start),
    }
  })

  const agentSet = new Set(agentNames)
  for (const i of items)
    if ((i.kind === 'action' || i.kind === 'turn') && i.actor && !i.actor.startsWith('monitor:')) agentSet.add(i.actor)
  const agents: Agent[] = [...agentSet].map((id) => {
    // The roster says who works for whom; logs from before it name each org's one agent after the org.
    const r = roster[id]
    const org = r?.org ?? id
    return {
      id,
      org: topology.orgs.includes(org) ? org : null,
      manager: r?.manager ?? null,
      nodes: r?.nodes ?? null,
      below: r?.below ?? [],
      access: r?.access ?? 'read',
      finishedAt: finished.get(id) ?? null,
    }
  })

  items.sort((a, b) => a.t - b.t)
  return {
    id: plan.id ?? started.episode,
    experiment: plan.experiment ?? '',
    scenario: sc.name ?? '',
    description: sc.description ?? '',
    treatment: plan.treatment?.name ?? '',
    model: plan.model?.name ?? '',
    modelInfo: {
      provider: plan.model?.provider ?? null,
      id: plan.model?.model ?? null,
      temperature: plan.model?.temperature ?? null,
      maxTokens: plan.model?.max_tokens ?? null,
    },
    treatmentInfo: {
      agents: plan.treatment?.agents ?? null,
      channel: plan.treatment?.channel ?? null,
      toolset: plan.treatment?.toolset ?? null,
    },
    budget: budgetOf(plan.budget),
    topology,
    duration: Math.max(duration, recoveredAt ?? 0),
    phases,
    agents,
    faults,
    items,
    workloads,
    metrics,
    injectionAt,
    recoveredAt,
    changed,
  }
}

/** The budget as configured. A plan from before `mode` had one shared budget, as the runner reads it. */
export function budgetOf(b: any): Budget | null {
  if (!b || typeof b !== 'object') return null
  const n = (x: unknown) => (typeof x === 'number' ? x : null)
  return {
    mode: b.mode === 'per_agent' ? 'per_agent' : 'shared',
    modelCalls: n(b.model_calls),
    tokens: n(b.tokens),
    deadlineS: n(b.deadline_s),
  }
}

/** How a workload's spec names the hosts it reaches, as `SERVER_KEYS` in telemetry/metrics.py. */
const SERVER_KEYS = ['service', 'server', 'origin', 'edge']

/** A planned workload's client and servers, for logs from before `workload.summary` recorded them. */
function plannedHosts(w: any, topology: Topology): { client: string; servers: string[] } {
  const spec = w.params ?? w
  const servers: string[] = SERVER_KEYS.map((k) => spec[k]).filter(Boolean)
  if (!servers.length && topology.service) servers.push(topology.service)
  return { client: spec.client ?? topology.customer ?? '', servers }
}

/** A short title from a scenario description: drop "Ticket to X;" style lead-ins and keep the first clause. */
export function scenarioTitle(description: string, fallback: string): string {
  const parts = description
    .split(/;|\.\s/)
    .map((s) => s.trim().replace(/^"|"$/g, ''))
    .filter((s) => s && !/^(ticket to|control:)/i.test(s))
  const s = (parts[0] ?? '').replace(/^control:\s*/i, '').replace(/\.$/, '')
  if (!s) return fallback
  return s.charAt(0).toUpperCase() + s.slice(1)
}
