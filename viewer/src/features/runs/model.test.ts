import { describe, expect, it } from 'vitest'
import type { Experiment, Result, ScenarioInfo } from '@/data'
import { resultStatus } from '@/lib/status'
import { best, cellOf, configurations, factors, ranked, scenarioColumns, summarize, type Config } from './model'

const result = (o: Partial<Result>): Result => ({
  id: Math.random().toString(36),
  experiment: 'x',
  scenario: 's',
  treatment: 'a2a',
  model: 'm',
  repeat: 0,
  topology: 't',
  backend: 'sim',
  control: null,
  completed: true,
  error: null,
  recovered: true,
  ttr: 1,
  valid: true,
  validity: [],
  faults: [{ fault: 'f', class: 'port_down', owner: 'org', targets: ['n'] }],
  ticketOrg: null,
  trigger: 'ticket',
  modelCalls: 0,
  costUsd: 0,
  messages: 0,
  stopReason: 'all_agents_finished',
  seconds: 10,
  commit: null,
  wokenBy: null,
  raw: {},
  ...o,
})
const exp = (...rs: Partial<Result>[]) => ({ results: rs.map(result) }) as unknown as Experiment
const config = (...rs: Partial<Result>[]): Config => configurations(exp(...rs))[0]

describe('a cell', () => {
  it('has one mark per run, in repeat order, and the median time when some recovered', () => {
    const c = cellOf(
      config({ repeat: 2, recovered: false }, { repeat: 0, ttr: 0.8 }, { repeat: 1, ttr: 1 }),
      's',
      false,
    )!
    expect(c.statuses).toEqual(['recovered', 'recovered', 'failed'])
    expect(c.words).toBe('0.9 s')
    expect(c.label).toBe('2 recovered, 1 not recovered, 0.9 s')
  })
  it('says what ended the runs when none recovered', () => {
    const c = cellOf(config({ recovered: false, stopReason: 'token_budget_exhausted' }), 's', false)!
    expect(c.words).toBe('budget')
    expect(cellOf(config({ recovered: false, stopReason: null }), 's', false)!.words).toBe('not recovered')
  })
  it('keeps pending and invalid runs as their own marks, and judges only the scored', () => {
    const c = cellOf(
      config(
        { ttr: 0.7 },
        { repeat: 1, completed: false, recovered: null, ttr: null },
        { repeat: 2, recovered: false, valid: false, validity: ['hard_stop'] },
      ),
      's',
      false,
    )!
    expect(c.statuses).toEqual(['recovered', 'pending', 'invalid'])
    expect(c.words).toBe('0.7 s')
    expect(cellOf(config({ completed: false, recovered: null }), 's', false)!.words).toBe('pending')
    expect(cellOf(config({ valid: false, validity: ['setup'], completed: false }), 's', false)!.words).toBe('invalid')
  })
  it('is null for a scenario the configuration never ran', () => {
    expect(cellOf(config({}), 'other', false)).toBeNull()
  })
})

describe('a control', () => {
  it('is judged as nasma report does, by control_passed, else by what was left changed', () => {
    const drift = result({ faults: [], raw: { changed_nodes: ['h2'], control_passed: true } })
    const broke = result({ faults: [], raw: { changed_nodes: [], control_passed: false } }) // no write, service down
    const old = result({ faults: [], raw: { changed_nodes: ['a'] } })
    expect([drift, broke, old].map(resultStatus)).toEqual(['clean', 'touched', 'touched'])
    const c = cellOf(config({ faults: [], raw: { control_passed: true } }), 's', true)!
    expect([c.statuses, c.words]).toEqual([['clean'], ''])
  })
})

describe('the summary', () => {
  it('counts recovery over finished, valid runs with a fault', () => {
    const s = summarize(
      exp(
        { ttr: 3 },
        { ttr: 1 },
        { faults: [] },
        { completed: false, recovered: null },
        { recovered: false, valid: false, validity: ['model_error'] },
      ).results,
    )
    expect([s.recovered, s.scored, s.pct, s.medianTtr, s.runs]).toEqual([2, 2, 100, 2, 3])
  })
  it('leaves prevented runs out of the rate, and counts them, as nasma report does', () => {
    const runs = [{ ttr: 3 }, { recovered: false }, { recovered: false, ttr: null, raw: { prevented: true } }]
    const s = summarize(exp(...runs).results)
    expect([s.recovered, s.scored, s.pct, s.prevented]).toEqual([1, 2, 50, 1])
    const c = cellOf(config(...runs.map((r, i) => ({ ...r, repeat: i }))), 's', false)!
    expect([c.statuses, c.label]).toEqual([
      ['recovered', 'failed', 'prevented'],
      '1 recovered, 1 prevented, 1 not recovered, 3.0 s',
    ])
  })
  it('gives cost per run over finished, valid runs, controls too, and never a partial sum', () => {
    const a = summarize(
      exp({ costUsd: 1 }, { costUsd: 0.5 }, { faults: [], costUsd: 0 }, { completed: false, costUsd: null }).results,
    )
    expect([a.cost, a.costPerRun]).toEqual([1.5, 0.5])
    const b = summarize(exp({ costUsd: 1 }, { costUsd: null }).results)
    expect([b.cost, b.costPerRun]).toEqual([null, null])
  })
  it('counts the runs a budget stopped, and calls and messages per run', () => {
    const s = summarize(
      exp(
        { stopReason: 'call_budget_exhausted', modelCalls: 40, messages: 2 },
        { stopReason: 'token_budget_exhausted', modelCalls: 20, messages: 0 },
        { modelCalls: 6, messages: 1 },
      ).results,
    )
    expect([s.budgetStops, s.callsPerRun, s.messagesPerRun]).toEqual([2, 22, 1])
  })
})

describe('the configurations', () => {
  it('are one per treatment and model, best first', () => {
    const cs = configurations(
      exp({ treatment: 'a', recovered: false }, { treatment: 'b' }, { treatment: 'b', model: 'n', ttr: 0.5 }),
    )
    expect(cs.map((c) => [c.treatment, c.model])).toEqual([
      ['b', 'n'],
      ['b', 'm'],
      ['a', 'm'],
    ])
  })
  it('have no single best when their rates are over different numbers of runs', () => {
    expect(
      best(configurations(exp({ treatment: 'a' }, { treatment: 'b' }, { treatment: 'b', recovered: false }))),
    ).toBeNull()
  })
  it('have a single best only when its rate beats the next, compared by counts', () => {
    expect(best(configurations(exp({ treatment: 'a', ttr: 1 }, { treatment: 'b', ttr: 9 })))).toBeNull()
    const rs = (treatment: string, recovered: number, n: number) =>
      Array.from({ length: n }, (_, i) => ({ treatment, recovered: i < recovered }))
    const cs = configurations(exp(...rs('a', 665, 1000), ...rs('b', 666, 1000)))
    expect(cs.map((c) => c.summary.pct)).toEqual([67, 67])
    expect(best(cs)?.treatment).toBe('b')
    expect(ranked(cs).map((c) => c.treatment)).toEqual(['b', 'a'])
    expect(best(configurations(exp({ completed: false, recovered: null })))).toBeNull()
  })
  it('come with each factor on its own only when both vary', () => {
    expect(factors(exp({ treatment: 'a' }, { treatment: 'b' }))).toBeNull()
    const f = factors(exp({ treatment: 'a' }, { treatment: 'b', model: 'n', recovered: false }))!
    expect(f.treatments.map((l) => [l.label, l.summary.pct])).toEqual([
      ['a', 100],
      ['b', 0],
    ])
    expect(f.models.map((l) => l.label)).toEqual(['m', 'n'])
  })
})

describe('the scenario columns', () => {
  const info = (name: string, o: Partial<ScenarioInfo> = {}): ScenarioInfo => ({
    name,
    title: name,
    description: '',
    faults: null,
    triggers: ['ticket'],
    ticketOrg: null,
    orgs: ['access', 'fabric'],
    workloads: ['orders'],
    ...o,
  })
  const fault = (owner: string) => ({
    kind: 'link_impairment',
    class: 'packet_loss',
    owner,
    targets: ['f2:1'],
    params: { loss_pct: 70 },
    link: ['f2', 'f1'],
    repairable: null,
  })
  const x = exp(
    { scenario: 'easy' },
    { scenario: 'hard', recovered: false },
    { scenario: 'loss', recovered: false },
    { scenario: 'calm', faults: [] },
    { scenario: 'both' },
  )
  const scenarios = new Map([
    ['easy', info('easy', { faults: [{ ...fault('fabric'), class: 'device_down', kind: 'device_down' }] })],
    ['hard', info('hard', { faults: [{ ...fault('fabric'), class: 'blackhole_rule', kind: 'flow_rule' }] })],
    ['loss', info('loss', { faults: [fault('access')] })],
    ['calm', info('calm', { faults: [] })],
    ['both', info('both', { faults: [fault('access'), fault('fabric')] })],
  ])
  it('are grouped by the org the fault is in, in the topology’s order, the hardest first', () => {
    const groups = scenarioColumns(x, scenarios)
    expect(groups.map((g) => [g.key, g.columns.map((c) => c.info.name)])).toEqual([
      ['access', ['loss']],
      ['fabric', ['hard', 'easy']],
      ['several', ['both']],
      ['none', ['calm']],
    ])
  })
  it('match a filter on the head as well as the name, and keep a scenario a link names', () => {
    expect(
      scenarioColumns(x, scenarios, { query: 'loss 70' }).flatMap((g) => g.columns.map((c) => c.info.name)),
    ).toEqual(['loss', 'both'])
    const hidden = scenarioColumns(x, scenarios, { query: 'loss', hideControls: true, keep: 'calm' })
    expect(hidden.map((g) => g.key)).toEqual(['access', 'several', 'none'])
  })
  it('file a scenario with no plan read by the faults its runs injected', () => {
    const setup = result({ completed: false, recovered: null, valid: false, validity: ['setup'], faults: [] })
    const groups = scenarioColumns({ results: [setup, result({})] } as unknown as Experiment, undefined)
    expect(groups.map((g) => g.key)).toEqual(['org'])
    expect(groups[0].columns[0].head.what).toEqual(['s'])
  })
})
