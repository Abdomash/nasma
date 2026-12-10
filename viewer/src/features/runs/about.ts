import type { Experiment, ScenarioInfo } from '@/data'
import { fmtCount } from '@/lib/utils'
import { scoredRun } from './model'

/** One fact in the experiment's header: a label, a value, and a note under it. */
export interface Fact {
  label: string
  value: string
  note: string
  /** A name (a topology, a backend), which may break after `-` or `.`; a figure never does. */
  name?: boolean
}

const DAY = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })
const DAY_MONTH = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short' })
const CLOCK = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit' })
/** The same, with the zone: `13:46 GMT+3`. */
const CLOCK_ZONE = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', timeZoneName: 'short' })

/** `40 s`, `6 min`, `8 h 12 min`. */
export function duration(s: number): string {
  if (s < 90) return `${Math.round(s)}\u00a0s`
  const mins = Math.round(s / 60)
  if (mins < 60) return `${mins}\u00a0min`
  const h = Math.floor(mins / 60)
  const m = mins % 60
  return m ? `${h}\u00a0h ${m}\u00a0min` : `${h}\u00a0h`
}

/** `13 Nov 2026`, `14–15 Nov 2026`, `30 Nov – 2 Dec 2026`. */
export function dayRange(a: Date, b: Date): string {
  if (DAY.format(a) === DAY.format(b)) return DAY.format(a)
  if (a.getFullYear() !== b.getFullYear()) return `${DAY.format(a)} – ${DAY.format(b)}`
  if (a.getMonth() === b.getMonth()) return `${a.getDate()}–${DAY.format(b)}`
  return `${DAY_MONTH.format(a)} – ${DAY.format(b)}`
}

/** Seconds covered by the union of intervals (ms), so episodes that ran side by side count once. */
export function covered(intervals: [number, number][]): number {
  const xs = [...intervals].sort((a, b) => a[0] - b[0])
  let total = 0
  let cur: [number, number] | null = null
  for (const [a, b] of xs) {
    if (!cur || a > cur[1]) {
      if (cur) total += cur[1] - cur[0]
      cur = [a, b]
    } else cur[1] = Math.max(cur[1], b)
  }
  if (cur) total += cur[1] - cur[0]
  return total / 1000
}

const BACKEND: Record<string, string> = { sim: 'Simulator', mininet: 'Mininet', netfaultbed: 'NetFaultBed' }
const CONTROL: Record<string, string> = { onos: 'ONOS' }
const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`

/**
 * The header's facts: when it ran and for how long, where, how agents were raised, the budget,
 * what it cost and which code ran it. `timeline` (each episode's start, ms) comes later than the
 * rest: until it does, the times read as a dash.
 */
export function facts(
  exp: Experiment,
  scenarios: Map<string, ScenarioInfo> | undefined,
  timeline: Map<string, number> | undefined,
): Fact[] {
  const out: Fact[] = []

  // When, from each episode's first event to its end; idle time between launches is not counted.
  const spans = exp.results.flatMap((r): [number, number][] => {
    const t = timeline?.get(r.id)
    return t != null && r.seconds != null ? [[t, t + r.seconds * 1000]] : []
  })
  const launches = exp.launches.length
  if (spans.length) {
    const a = new Date(Math.min(...spans.map((s) => s[0])))
    const b = new Date(Math.max(...spans.map((s) => s[1])))
    const oneDay = DAY.format(a) === DAY.format(b)
    // Over several days the year moves to the note, so the value keeps to one line.
    out.push({
      label: 'Ran',
      value: oneDay ? DAY.format(a) : dayRange(a, b).replace(/ \d{4}$/, ''),
      note: `${oneDay ? '' : `${b.getFullYear()}, `}${CLOCK.format(a)} to ${CLOCK_ZONE.format(b)}`,
    })
    const partial = spans.length < exp.results.length
    out.push({
      label: 'Time running',
      value: duration(covered(spans)),
      note: partial
        ? `timing for ${spans.length} of ${exp.results.length} episodes`
        : launches > 1
          ? `over ${launches} launches`
          : launches === 1
            ? 'one launch'
            : '',
    })
  } else {
    const at = exp.launches.at(-1) ?? exp.lastRun
    out.push({
      label: 'Ran',
      value: at == null ? 'not recorded' : DAY.format(new Date(at)),
      note: at == null ? '' : CLOCK_ZONE.format(new Date(at)),
    })
    out.push({ label: 'Time running', value: timeline ? 'not recorded' : '—', note: '' })
  }

  out.push({
    label: 'Backend',
    name: true,
    value: BACKEND[exp.backend] ?? (exp.backend || 'not recorded'),
    note:
      exp.control && exp.control !== 'standalone'
        ? `${CONTROL[exp.control] ?? exp.control} controller`
        : 'no controller',
  })

  const infos = [...(scenarios?.values() ?? [])]
  const orgs = infos.find((i) => i.orgs.length)?.orgs ?? []
  out.push({
    label: 'Topology',
    name: true,
    value: exp.topology || 'not recorded',
    note: orgs.length ? plural(orgs.length, 'org') : '',
  })

  const kinds = [...new Set(infos.flatMap((i) => i.triggers))]
  out.push({
    label: 'Triggers',
    value: kinds.length ? kinds.map((k, i) => (i ? k : k[0].toUpperCase() + k.slice(1))).join(', ') : '—',
    note: '',
  })

  const b = exp.budget
  out.push(
    b
      ? {
          label: b.mode === 'per_agent' ? 'Budget per agent' : 'Shared budget',
          value: b.modelCalls != null ? `${b.modelCalls} calls` : '—',
          note: [
            b.tokens != null && `${fmtCount(b.tokens)} tokens`,
            b.deadlineS != null && `deadline ${duration(b.deadlineS)}`,
          ]
            .filter(Boolean)
            .join(' · '),
        }
      : { label: 'Budget', value: 'not recorded', note: '' },
  )

  // As `nasma report`: finished, valid runs, and no partial sum.
  const valid = exp.results.filter(scoredRun)
  const unknown = valid.filter((r) => r.costUsd == null).length
  const total = valid.reduce((a, r) => a + (r.costUsd ?? 0), 0)
  out.push({
    label: 'Spent',
    value: !valid.length ? '—' : unknown ? `at least $${total.toFixed(2)}` : total ? `$${total.toFixed(2)}` : 'nothing',
    note: !valid.length
      ? ''
      : unknown
        ? `${unknown} of ${valid.length} runs without a cost`
        : `over ${plural(valid.length, 'run')}`,
  })

  const commits = [...new Set(exp.results.map((r) => r.commit).filter((c): c is string => !!c))]
  const short = (c: string) => c.replace(/-dirty$/, '').slice(0, 7)
  out.push({
    label: commits.length > 1 ? 'Revisions' : 'Revision',
    value: !commits.length ? 'not recorded' : commits.length === 1 ? short(commits[0]) : `${commits.length} revisions`,
    note:
      commits.length > 1
        ? commits.map((c) => short(c) + (c.endsWith('-dirty') ? '*' : '')).join(', ') +
          (commits.some((c) => c.endsWith('-dirty')) ? ' (* local changes)' : '')
        : commits[0]?.endsWith('-dirty')
          ? 'with local changes'
          : '',
  })
  return out
}
