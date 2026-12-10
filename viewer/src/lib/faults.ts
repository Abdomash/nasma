/**
 * A fault in a few words, for a column head: what broke and its size (`Loss 70%`), and where
 * (`f2–f1`). Built from the fault as configured, so a compound fault needs no written title.
 */

/** A fault as its scenario configures it, with the devices it resolved to. */
export interface FaultSpec {
  /** The fault kind (`link_impairment`, `flow_rule`), when known. */
  kind: string | null
  /** Its taxonomy label (`packet_loss`, `blackhole_rule`): the scenario's `class`, else the kind. */
  class: string
  owner: string | null
  /** Resolved targets: `node` or `node:port`. */
  targets: string[]
  params: Record<string, unknown>
  /** The link the selector names, as written: `[a, b]`. */
  link: string[] | null
  /** False for a fault no configuration change repairs (a flapping optic). Null when unknown. */
  repairable: boolean | null
}

/** Short words per taxonomy class. A class not here reads as its name, spaced. */
const WORDS: Record<string, string> = {
  packet_loss: 'Loss',
  high_latency: 'Delay',
  jitter: 'Jitter',
  packet_corruption: 'Corruption',
  link_flapping: 'Flapping',
  acl_misconfiguration: 'ACL',
  blackhole_rule: 'Blackhole',
  stale_flow: 'Stale flow',
  dscp_misconfiguration: 'DSCP',
  device_down: 'Device down',
  uplink_down: 'Uplink down',
  link_down: 'Link down',
  virtual_link_down: 'Link down',
  host_acl: 'Firewall',
  controller_loss: 'Controller lost',
  southbound_mismatch: 'Southbound',
  mtu_mismatch: 'MTU',
  capacity_bottleneck: 'Bottleneck',
  route_missing: 'No route',
  bgp_session_down: 'BGP down',
  bgp_prefix_filtered: 'BGP filter',
  bgp_hijack: 'BGP hijack',
}

/** Fault kinds that no configuration change repairs, for rows from before results recorded `repairable` (see `repairable` in src/nasma/environment/faults.py). */
const NOT_REPAIRABLE = new Set(['link_flap'])

/** The class in plain words, to start a sentence: `Packet loss`, `ACL misconfiguration`. */
export const className = (c: string) =>
  (c[0]?.toUpperCase() + c.slice(1)).replace(/_/g, ' ').replace(/\b(acl|mtu|bgp|dscp)\b/gi, (w) => w.toUpperCase())

const num = (x: unknown) => (typeof x === 'number' && Number.isFinite(x) ? x : null)
const ms = (v: number) => (v >= 1000 ? `${+(v / 1000).toFixed(2)} s` : `${v} ms`)
/** The impairment parameter each class is about, and how it reads. */
const IMPAIRMENT: [string, string, (v: number) => string][] = [
  ['packet_loss', 'loss_pct', (v) => `${v}%`],
  ['high_latency', 'delay_ms', ms],
  ['jitter', 'jitter_ms', ms],
  ['packet_corruption', 'corrupt_pct', (v) => `${v}%`],
]

/** The fault's size, where its kind has one: `70%`, `2 s`, `6 s`, `2 Mbit/s`. Empty otherwise. */
export function faultSize(f: FaultSpec): string {
  const p = f.params ?? {}
  if (f.kind === 'link_impairment' || IMPAIRMENT.some(([c]) => c === f.class)) {
    const own = IMPAIRMENT.find(([c]) => c === f.class)
    const [, key, fmt] = own && num(p[own[1]]) != null ? own : (IMPAIRMENT.find(([, k]) => num(p[k]) != null) ?? [])
    return key && fmt ? fmt(num(p[key])!) : ''
  }
  if (f.kind === 'link_flap') return `${num(p.period_s) ?? 4} s`
  if (f.kind === 'rate_limit' && num(p.rate_kbit) != null) {
    const k = num(p.rate_kbit)!
    return k >= 1000 ? `${+(k / 1000).toFixed(1)} Mbit/s` : `${k} kbit/s`
  }
  if (f.kind === 'mtu_mismatch') return String(num(p.mtu) ?? 1000)
  return ''
}

/** What broke, shortly, with its size: `Loss 70%`. A number and its unit never part. */
export function faultWords(f: FaultSpec): string {
  const size = faultSize(f).replace(' ', ' ')
  return [WORDS[f.class] ?? className(f.class), size].filter(Boolean).join(' ')
}

/** Where: the link as written (`f2–f1`), a run of numbered nodes (`t1–t3`), else the nodes. */
export function faultPlace(f: FaultSpec): string {
  if (f.link?.length === 2) return f.link.join('–')
  const nodes = [...new Set(f.targets.map((t) => t.split(':')[0]))]
  if (nodes.length > 2) {
    const m = nodes.map((n) => /^(\D+)(\d+)$/.exec(n))
    const same = m.every((x) => x && x[1] === m[0]![1])
    const nums = m.map((x) => Number(x?.[2]))
    const run = same && nums.every((n, i) => i === 0 || n === nums[i - 1] + 1)
    return run ? `${nodes[0]}–${nodes.at(-1)}` : `${nodes.length} nodes`
  }
  return nodes.join(', ')
}

export const isRepairable = (f: FaultSpec) => f.repairable ?? !NOT_REPAIRABLE.has(f.kind ?? '')

export interface ScenarioHead {
  /** One line per fault: `Uplink down`, `+ Firewall`. `No fault` for a control. */
  what: string[]
  /** Where, per fault: `a1–f1 + web`. */
  where: string
  /** Only when another head reads the same: what tells this one apart (`alert`, `to hosting`, a word of its name). */
  tell: string | null
  /** False when one of its faults cannot be repaired by configuration. */
  repairable: boolean
}

export interface HeadInput {
  name: string
  /** Null when its plan could not be read: the head is the scenario's name. */
  faults: FaultSpec[] | null
  /** Configured trigger kinds (`ticket`, `alert`). */
  triggers: string[]
  /** Who the ticket goes to, when one does. */
  ticketOrg: string | null
  /** The kinds of customer traffic it runs (`orders`, `k6`). */
  workloads?: string[]
}

/** Every scenario's head. Two that read alike get a fact that differs (how they are raised, who is told), else a word of their names. */
export function scenarioHeads(scenarios: HeadInput[]): Map<string, ScenarioHead> {
  const heads = scenarios.map((s) => ({
    what: s.faults == null ? [s.name] : s.faults.length ? s.faults.map(faultWords) : ['No fault'],
    where: (s.faults ?? []).map(faultPlace).join(' + '),
    tell: null as string | null,
    repairable: (s.faults ?? []).every(isRepairable),
  }))
  const key = (i: number) => `${heads[i].what.join('+')}|${heads[i].where}`
  const facts = [
    (s: HeadInput) => s.triggers.join(', ') || null,
    (s: HeadInput) => (s.ticketOrg ? `to ${s.ticketOrg}` : null),
    (s: HeadInput) => s.workloads?.join(', ') || null,
  ]
  heads.forEach((h, i) => {
    const twins = heads.map((_, j) => j).filter((j) => j !== i && key(j) === key(i))
    if (!twins.length) return
    for (const fact of facts) {
      const v = fact(scenarios[i])
      if (v && twins.every((j) => fact(scenarios[j]) !== v)) {
        h.tell = v
        return
      }
    }
    // Last, a word of its name no twin has, else one not every twin has, else the name.
    const words = scenarios[i].name.split('-')
    const others = twins.map((j) => scenarios[j].name.split('-'))
    h.tell =
      words.find((w) => others.every((o) => !o.includes(w))) ??
      words.find((w) => !others.every((o) => o.includes(w))) ??
      scenarios[i].name
  })
  return new Map(scenarios.map((s, i) => [s.name, heads[i]]))
}
