import { readdirSync, readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, expect, test, vi } from 'vitest'
import { experimentsQuery, queryClient, refresh } from '@/app/queries'
import { file, row, runs, runsFiles } from './__fixtures__/runs'
import { summarize } from '@/features/runs/model'
import { findExperiment, indexSource, loadEpisode, plannedFaults, toResult } from './index'
import { FilesSource, type Source } from './source'

describe('indexSource', () => {
  test('finds experiments at any depth, keyed by folder, top level first', async () => {
    const xs = await indexSource(runs())
    expect(xs.map((x) => [x.key, x.name])).toEqual([
      ['oracle-sim', 'oracle-sim'],
      ['archive/oracle-sim', 'oracle-sim'],
      ['archive/2026/deep/oracle-sim', 'oracle-sim'],
      ['nov-study/nov-mobile-ticket', 'nov-mobile-ticket'],
    ])
    // The last row of an episode run twice; `admission/` is no episode.
    expect(xs[0].results.map((r) => [r.id, r.error])).toEqual([[row.id, null]])
    expect([...xs[0].episodes]).toEqual([[row.id, `oracle-sim/${row.id}`]])
    // An episode folder with no results row still gets one.
    expect(xs[2].results.map((r) => r.id)).toEqual(['s3--a2a--m'])
    // An experiment folder opened on its own is keyed by its name.
    const one = await indexSource(new FilesSource([file('results.jsonl', JSON.stringify(row))], 'oracle-sim'))
    expect(one.map((x) => [x.key, x.path])).toEqual([['oracle-sim', '']])
  })

  test('skips a folder it cannot read', async () => {
    const broken = runs()
    const list = broken.list.bind(broken)
    broken.list = async (p) => {
      if (p === 'nov-study') throw new Error('denied')
      return list(p)
    }
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    expect((await indexSource(broken)).map((x) => x.key)).not.toContain('nov-study/nov-mobile-ticket')
    expect(warn).toHaveBeenCalledOnce()
    warn.mockRestore()
  })

  test('a refresh walks the folder again', async () => {
    let now = runs()
    const src: Source = {
      label: 'runs',
      root: 'runs',
      list: (p) => now.list(p),
      read: (p) => now.read(p),
      head: (p, n) => now.head(p, n),
    }
    const keys = async () => (await queryClient.fetchQuery(experimentsQuery(src, 1))).map((x) => x.key)
    expect(await keys()).not.toContain('later')
    now = new FilesSource([...runsFiles(), file('later/results.jsonl', JSON.stringify(row))])
    expect(await keys()).not.toContain('later') // read once, and kept
    refresh(1)
    expect(await keys()).toContain('later')
  })
})

describe('findExperiment', async () => {
  const xs = await indexSource(runs())
  // By key, else by a name only one has, once all are found (`settled`).
  test.each([
    [undefined, false, undefined],
    [undefined, true, 'oracle-sim'],
    ['archive/oracle-sim', false, 'archive/oracle-sim'],
    ['oracle-sim', true, 'oracle-sim'],
    ['nov-mobile-ticket', false, undefined],
    ['nov-mobile-ticket', true, 'nov-study/nov-mobile-ticket'],
    ['missing', true, undefined],
  ])('%s, settled %s: %s', (key, settled, want) => {
    expect(findExperiment(xs, key, settled)?.key).toBe(want)
  })

  test('a name two experiments share names neither', () => {
    const twins = xs.filter((x) => x.name === 'oracle-sim').map((x) => ({ ...x, key: `a/${x.key}` }))
    expect(findExperiment(twins, 'oracle-sim', true)).toBeUndefined()
  })
})

describe('toResult', () => {
  const recovery = {
    early: { recovery_success: true, recovery_verified_at: 40, injection_to_recovery_seconds: 31 },
    late: { recovery_success: true, recovery_verified_at: 180, injection_to_recovery_seconds: 171.8 },
  }
  const fault = [{ fault: 'f', class: 'blackhole_rule', owner: 'transport', targets: ['t1'] }]

  test('times recovery to the last workload, as the evaluator does', () => {
    expect(toResult({ ...row, recovered: true, faults: fault, recovery, timing: {} }).ttr).toBe(171.8)
    const timing = { time_from_fault_to_verified: 172 }
    expect(toResult({ ...row, recovered: true, faults: fault, recovery, timing }).ttr).toBe(172)
  })

  test('has no time to recover when it failed or nothing was broken', () => {
    expect(toResult({ ...row, recovered: false, faults: fault, recovery }).ttr).toBeNull()
    expect(toResult({ ...row, recovered: true, faults: [], recovery }).ttr).toBeNull()
  })

  test('reads whether the run was valid, counting older rows as valid', () => {
    expect(toResult({ ...row, valid: false, validity: ['hard_stop'] })).toMatchObject({
      valid: false,
      validity: ['hard_stop'],
    })
    const old = { ...row }
    delete old.valid
    delete old.validity
    expect(toResult(old)).toMatchObject({ valid: true, validity: [] })
  })
})

describe('an episode with no results row', () => {
  const dir = path.join(import.meta.dirname, '__fixtures__', 'fresh')
  const events = readFileSync(path.join(dir, 'client-prefix-acl-a2a.events.jsonl'), 'utf8')
  const summary = readFileSync(path.join(dir, 'client-prefix-acl-a2a.summary.json'), 'utf8')
  const id = JSON.parse(summary).id
  const plan = JSON.parse(events.split('\n')[0]).data.plan
  const finished = { id, completed: true, recovered: true, faults: [expect.objectContaining({ owner: 'hosting' })] }

  test('opened alone, shows the outcome in its summary.json', async () => {
    const files = ['events.jsonl', 'plan.json', 'summary.json'].map((f) => {
      const file = new File(
        [{ 'events.jsonl': events, 'plan.json': JSON.stringify(plan), 'summary.json': summary }[f]!],
        f,
      )
      Object.defineProperty(file, 'webkitRelativePath', { value: `${id}/${f}` })
      return file
    })
    const [exp] = await indexSource(new FilesSource(files))
    expect(exp.name).toBe('oracle-sim')
    expect(exp.results).toEqual([expect.objectContaining(finished)])
    expect(exp.results[0].ttr).toBeGreaterThan(0)
  })

  test('in an experiment, shows its summary.json, or is pending with the faults its plan.json names', async () => {
    const running = plan.id.replace('--r0--', '--r1--')
    const src = new FilesSource([
      file('x/experiment.json', JSON.stringify({ experiment: { name: 'x' } })),
      file(`x/${id}/events.jsonl`, events),
      file(`x/${id}/summary.json`, summary),
      file(`x/${running}/plan.json`, JSON.stringify({ ...plan, id: running, repeat: 1 })),
      file('x/lost--native--oracle/events.jsonl'),
    ])
    const [exp] = await indexSource(src)
    const byId = new Map(exp.results.map((r) => [r.id, r]))
    expect(byId.get(id)).toMatchObject(finished)
    expect(byId.get(running)).toMatchObject({
      completed: false,
      error: 'no result yet',
      scenario: 'client-prefix-acl',
      repeat: 1,
      faults: [{ fault: 'host_firewall@web', class: 'host_firewall', owner: 'hosting', targets: ['web'] }],
      ticketOrg: 'access',
    })
    expect(byId.get('lost--native--oracle')).toMatchObject({ completed: false, scenario: 'lost', faults: [] })
  })
})

describe('plannedFaults', () => {
  const plan = (target: object) => ({
    topology: {
      switches: {
        s1: { org: 'core', role: 'core' },
        s2: { org: 'core', role: 'core' },
        e1: { org: 'edge', role: 'edge' },
      },
      hosts: { h1: { org: 'edge', role: 'server' } },
      routers: { r1: { org: 'edge', role: 'border' } },
      links: [{ a: { node: 's1', port: 4 }, b: { node: 'e1', port: 2 } }],
    },
    scenario: { faults: [{ kind: 'port_down', target, label: null }] },
  })

  test.each([
    [{ node: 'e1' }, ['e1'], 'edge'],
    [{ role: 'core' }, ['s1', 's2'], 'core'],
    [{ role: 'core', first: true }, ['s1'], 'core'],
    [{ org: 'edge', kind: 'host' }, ['h1'], 'edge'],
    [{ kind: 'router' }, ['r1'], 'edge'],
    [{ port: 's2:3' }, ['s2:3'], 'core'],
    [{ link: ['e1', 's1'] }, ['e1:2'], 'edge'],
    [{ link: ['s1', 'e1'] }, ['s1:4'], 'core'],
  ])('%j selects %j, owned by %s', (target, targets, owner) => {
    expect(plannedFaults(plan(target))).toEqual([
      { fault: `port_down@${targets.join(',')}`, kind: 'port_down', class: 'port_down', owner, targets, params: {} },
    ])
  })
})

/** Files as a folder input gives them, under `top/`: `{path: text}`. */
const folder = (top: string, files: Record<string, string>) =>
  new FilesSource(
    Object.entries(files).map(([p, text]) => {
      const f = new File([text], p.split('/').pop()!)
      Object.defineProperty(f, 'webkitRelativePath', { value: `${top}/${p}` })
      return f
    }),
    top,
  )

describe('the outcome of an episode run again', () => {
  const dir = path.join(import.meta.dirname, '__fixtures__', 'fresh')
  const summary = JSON.parse(readFileSync(path.join(dir, 'client-prefix-acl-a2a.summary.json'), 'utf8'))
  const events = readFileSync(path.join(dir, 'client-prefix-acl-a2a.events.jsonl'), 'utf8')
  // Attempt 1 appended an invalid row; attempt 2 wrote a valid summary.json, and its worker died
  // before appending its row.
  const stale = { ...summary, valid: false, validity: ['model_error'], recovered: false }
  const episode = { 'events.jsonl': events, 'summary.json': JSON.stringify(summary) }
  const experiment = {
    'experiment.json': JSON.stringify({ experiment: { name: 'oracle-sim' } }),
    'results.jsonl': JSON.stringify(stale) + '\n',
    ...Object.fromEntries(Object.entries(episode).map(([f, t]) => [`${summary.id}/${f}`, t])),
  }
  const runsRoot = Object.fromEntries(Object.entries(experiment).map(([p, t]) => [`oracle-sim/${p}`, t]))

  test.each([
    ['the runs folder', () => folder('runs', runsRoot)],
    ['the experiment folder', () => folder('oracle-sim', experiment)],
    ['the episode folder', () => folder(summary.id, episode)],
  ])('is its summary.json, opened from %s', async (_, src) => {
    const [exp] = await indexSource(src())
    expect(exp.results.find((r) => r.id === summary.id)).toMatchObject({ valid: true, recovered: true })
  })
})

describe('an experiment with a plan', () => {
  const root = path.join(import.meta.dirname, '__fixtures__', 'planned')
  const files = (dir: string): Record<string, string> =>
    Object.fromEntries(
      readdirSync(dir, { recursive: true, withFileTypes: true })
        .filter((e) => e.isFile())
        .map((e) => {
          const p = path.join(e.parentPath, e.name)
          return [path.relative(root, p), readFileSync(p, 'utf8')]
        }),
    )

  // tests/unit/test_viewer_fixtures.py checks `nasma report` gives the same counts on this folder.
  test('leaves out of its rates the episodes outside the plan, as `nasma report` does', async () => {
    const want = JSON.parse(readFileSync(path.join(root, 'expected.json'), 'utf8'))
    const [exp] = await indexSource(folder('planned', files(root)))
    const c = summarize(exp.results)
    expect({ episodes: c.episodes, recovered: c.recovered, scored: c.scored, left_out: exp.leftOut.length }).toEqual(
      want,
    )
  })

  test('without a plan, counts every episode', async () => {
    const all = files(root)
    all['oracle-sim/experiment.json'] = JSON.stringify({ experiment: { name: 'oracle-sim' } })
    const [exp] = await indexSource(folder('planned', all))
    expect([exp.results.length, exp.leftOut.length]).toEqual([2, 0])
  })
})

describe('reading an episode folder that is half written', () => {
  const plan = (s: string) => JSON.stringify({ id: `${s}--native--oracle`, scenario: { name: s } })

  test('a broken plan.json hides only that episode’s details', async () => {
    const src = folder('runs', {
      'x/experiment.json': JSON.stringify({ experiment: { name: 'x' } }),
      'x/a--native--oracle/plan.json': '{"id": "a--nat',
      'x/b--native--oracle/plan.json': '',
      'x/c--native--oracle/plan.json': plan('c'),
      // A plan the viewer cannot make sense of: still a row, by the folder's name.
      'x/d--native--oracle/plan.json': JSON.stringify({ id: 'd--native--oracle', scenario: { faults: 7 } }),
    })
    const [exp] = await indexSource(src)
    expect(exp.results.map((r) => [r.id, r.scenario])).toEqual([
      ['a--native--oracle', 'a'],
      ['b--native--oracle', 'b'],
      ['c--native--oracle', 'c'],
      ['d--native--oracle', 'd'],
    ])
  })

  test('a broken experiment.json still lists the experiment from its rows', async () => {
    const src = folder('runs', {
      'x/experiment.json': '{"experiment": {"na',
      'x/results.jsonl': JSON.stringify({ ...row, id: 'a--native--oracle', experiment: 'x' }),
      'y/experiment.json': JSON.stringify({ experiment: { name: 'y' } }),
      'y/results.jsonl': JSON.stringify({ ...row, id: 'b--native--oracle', experiment: 'y' }),
    })
    const xs = await indexSource(src)
    expect(xs.map((x) => [x.name, x.results.length])).toEqual([
      ['x', 1],
      ['y', 1],
    ])
  })

  test('an episode folder with no events yet says so when replayed', async () => {
    const src = folder('runs', {
      'x/experiment.json': JSON.stringify({ experiment: { name: 'x' } }),
      'x/a--native--oracle/plan.json': plan('a'),
    })
    const [exp] = await indexSource(src)
    await expect(loadEpisode(src, exp, 'a--native--oracle')).rejects.toThrow('This episode has no events yet.')
  })

  test('an episode with only a plan.json or a summary.json opens on its own', async () => {
    const [exp] = await indexSource(folder('a--native--oracle', { 'plan.json': plan('a') }))
    expect(exp.results.map((r) => [r.id, r.error])).toEqual([['a--native--oracle', 'no result yet']])
  })
})

describe('when an experiment last ran, and how its switches were controlled', () => {
  const event = (time: string) => JSON.stringify({ specversion: '1.0', id: 'e1', type: 'x', time, data: {} }) + '\n'
  const resultRow = (id: string) => JSON.stringify({ id, experiment: 'x', control: 'onos' }) + '\n'

  test('takes the start of the episode in the last row, else the last launch, else nothing', async () => {
    const xs = await indexSource(
      folder('runs', {
        'launched/experiment.json': JSON.stringify({
          experiment: { name: 'launched', backend: { kind: 'mininet', control: { kind: 'onos' } } },
          invocations: [{ at: '2026-11-26T11:37:38+00:00' }, { at: '2026-11-26T09:00:00+00:00' }],
        }),
        // Rows are appended as episodes finish: the last row's episode, not the folder order, is the
        // estimate. It comes before the launch, which every `nasma run` records, even one with nothing to do.
        'rows/experiment.json': JSON.stringify({ invocations: [{ at: '2026-11-20T00:00:00+00:00' }] }),
        'rows/results.jsonl': resultRow('b--native--oracle') + resultRow('a--native--oracle'),
        'rows/a--native--oracle/events.jsonl': event('2026-11-14T10:22:00+00:00'),
        'rows/b--native--oracle/events.jsonl': event('2026-11-14T10:11:00+00:00'),
        'no-events/results.jsonl': resultRow('a--native--oracle'),
      }),
    )
    const by = Object.fromEntries(xs.map((x) => [x.key, x]))
    expect(by['launched'].lastRun).toBe(Date.parse('2026-11-26T11:37:38Z'))
    expect(by['rows'].lastRun).toBe(Date.parse('2026-11-14T10:22:00Z'))
    expect(by['no-events'].lastRun).toBeNull()
    expect([by['launched'].control, by['rows'].control]).toEqual(['onos', 'onos'])
  })

  test('reads the control of an episode with only its plan, and of one opened on its own', async () => {
    const plan = JSON.stringify({ id: 'a--native--oracle', backend: { kind: 'mininet', control: { kind: 'onos' } } })
    const [inside] = await indexSource(
      folder('runs', { 'x/experiment.json': '{}', 'x/a--native--oracle/plan.json': plan }),
    )
    const [alone] = await indexSource(folder('a--native--oracle', { 'plan.json': plan }))
    expect([inside.control, alone.control]).toEqual(['onos', 'onos'])
  })
})
