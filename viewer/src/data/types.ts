/** One line of an `events.jsonl` file: a CloudEvent with NASMA's extensions (see src/nasma/telemetry/events.py). */
export interface RawEvent {
  id: string
  source: string
  type: string
  time: string
  subject?: string | null
  data: Record<string, any> // eslint-disable-line @typescript-eslint/no-explicit-any
  episode: string
  t: number
  visibility: string
}

export type DeviceKind = 'switch' | 'router' | 'server' | 'monitor' | 'customer' | 'phone' | 'host'

export interface Device {
  id: string
  kind: DeviceKind
  /** Owning organization; null for customer premises. */
  org: string | null
  role: string
  label: string
  ip?: string
}

export interface Endpoint {
  node: string
  port: number
}

export interface Link {
  /** Sorted `a|b` of the two node ids. */
  id: string
  a: Endpoint
  b: Endpoint
  rateMbit?: number | null
  delayMs?: number | null
}

export interface Topology {
  name: string
  description?: string
  customer?: string
  service?: string
  orgs: string[]
  devices: Device[]
  links: Link[]
}

export interface FaultTarget {
  node: string
  port?: number
  /** The link the port belongs to, when the target is a port. */
  link?: string
}

export interface Fault {
  /** This injection's own key (its event's id): a fault injected again has the same `id`. */
  key: string
  /** Its name, `<kind>@<targets>`, as `fault.cleared` and `fault.check` name it. */
  id: string
  /** False for a fault no change can repair (a flapping link): only the evaluator ends it. */
  repairable: boolean
  kind: string
  cls: string
  owner: string | null
  targets: FaultTarget[]
  params: Record<string, unknown>
  /** Short state shown on a degraded link, e.g. "70% loss". */
  short: string
  start: number
  /** When the fault stopped being active, if known. */
  end: number | null
  /** No event gave `end`: it was worked out from the agents' writes and the end-of-episode check. */
  inferred?: boolean
}

/** What happened at one moment of an episode, in a form the list, timeline and canvas share. */
export type ItemKind =
  | 'phase'
  | 'fault'
  | 'fault-cleared'
  | 'ticket'
  | 'alert'
  | 'action'
  | 'monitor'
  | 'message'
  | 'turn'
  | 'stop'
  | 'check'
  | 'recovered'

export interface Item {
  key: string
  kind: ItemKind
  t: number
  /** Agent, `evaluator`, or `monitor:<org>`. */
  actor: string | null
  /** The other agent of a message, or the agent an alert or a ticket was handed to. */
  peer?: string | null
  /** Device the item is about. */
  node?: string | null
  title: string
  sub: string
  /** For actions: did it write, did it succeed, did the gateway deny it. */
  write?: boolean
  ok?: boolean
  denied?: string | null
  /** Seconds the operation took. */
  seconds?: number
  /** For model calls: tokens and cost of this call. */
  usage?: Usage
  operation?: string
  detail?: string
  /** For alerts: handed to the agents (a trigger), not just raised by the monitor. */
  delivered?: boolean
  /** For alerts: the org whose monitor raised it (the alert's own org is the one it notifies). */
  from?: string | null
  /** For alerts: every device it is about (its `node` is the one its text names first). */
  nodes?: string[]
  /** For a delivered alert: the alert that was raised, when the trigger names it. */
  origin?: Item
  /** For an item the replay worked out rather than read from one event: how it was worked out. */
  inferred?: string
  raw: RawEvent
}

export interface Sample {
  start: number
  end: number
  ok: boolean
  detail: string
}

export interface Workload {
  name: string
  kind: string
  client: string
  /** The hosts its traffic reaches. */
  servers: string[]
  samples: Sample[]
}

export interface Agent {
  /** An org's own agent has the org's name; the agents under it in a team are paths (`ran/west/cluster-1`). */
  id: string
  /** Org it works for; null when one agent spans every org (the `native` treatment). */
  org: string | null
  /** In a team: the agent above it. Null for an org's own agent. */
  manager: string | null
  /** The devices it operates itself; null in logs that do not say (it then has all of its org's). */
  nodes: string[] | null
  /** In a team: the devices of every agent under it, and what it may do there. */
  below: string[]
  access: 'read' | 'write' | 'none'
  finishedAt: number | null
}

export interface Metric {
  t: number
  name: string
  value: number
  labels: Record<string, string>
  org: string
}

export interface Usage {
  input: number
  output: number
  reasoning: number
  cached: number
  costUsd: number
  latencyS: number
}

export interface Budget {
  /** `per_agent`: each agent has the calls and tokens; `shared`: all agents of an episode draw on one. */
  mode: 'per_agent' | 'shared'
  modelCalls: number | null
  tokens: number | null
  deadlineS: number | null
}

export interface Episode {
  id: string
  experiment: string
  scenario: string
  description: string
  treatment: string
  model: string
  /** The model the agents ran on, as configured. */
  modelInfo: { provider: string | null; id: string | null; temperature: number | null; maxTokens: number | null }
  /** How agents were set up: one per org or one for all, and how they talk. */
  treatmentInfo: { agents: string | null; channel: string | null; toolset: string | null }
  /** The budget as configured. */
  budget: Budget | null
  topology: Topology
  duration: number
  phases: { name: string; t: number }[]
  agents: Agent[]
  faults: Fault[]
  items: Item[]
  workloads: Workload[]
  metrics: Metric[]
  injectionAt: number | null
  recoveredAt: number | null
  /** Devices an agent wrote to, and when first. */
  changed: Map<string, number>
}
