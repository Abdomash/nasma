import { describe, expect, it } from 'vitest'
import { experimentsKey, experimentsQuery, queryClient } from '@/app/queries'
import { indexSource, scenarioOf } from '@/data'
import { blackhole, file, row, runs } from '@/data/__fixtures__/runs'
import { FilesSource } from '@/data/source'
import { docsEngine, records } from '@/features/docs/records'
import { ranges } from './highlight'
import {
  collect,
  docsProvider,
  DOC_PICKS,
  nextMode,
  rows,
  runsProvider,
  scope,
  type Item,
  type Provider,
} from './model'
import { fmtFilter, joinQuery, parseQuery, resolve } from './query'
import { createRunsIndex } from './runs'
import { snippet } from './snippet'
import type { Mode } from './store'
import { runsIndexQuery } from './useRunsIndex'

// The palette over the real docs and the runs of a fixture folder (data/__fixtures__/runs.ts),
// through the providers the palette uses.
const xs = await indexSource(runs())
const index = await createRunsIndex(xs)
const providers = [docsProvider({ engine: docsEngine(), recs: records() }), runsProvider(index)]

type View = 'docs' | 'runs' | 'replay'
/** A row as the table names it: a docs `page#anchor`, a run `kind|experiment`, a completion's text. */
const label = (i: Item) =>
  i.group === 'runs' ? i.id.slice(5).split('|').slice(0, 2).join('|') : i.group === 'filters' ? i.title : i.id.slice(5)

const search = (q: string, view: View = 'docs', mode: Mode = 'all', recent?: string[]) => {
  const s = scope(mode, q, view)
  return { ...collect(providers, view, s.mode, s.q, recent), mode: s.mode }
}

type Expect = {
  /** The scope a first `#`, `@` or `:` put the query in. */
  mode?: Mode
  /** Its facet filters, as chips. */
  chips?: string
  /** A docs record (or any on a page) or a run among the first 3 rows, or folded under one. */
  in3?: string
  first?: string
  top?: string
  groups?: string[]
  /** Every run found, in any order; `listed`, in this order. */
  runs?: string[]
  listed?: string[]
  partial?: boolean
  suggest?: string
}

// The relevance suite. A ranking change that breaks a row has to say why here.
const quality: [string, View, Mode, Expect][] = [
  // Identifiers, as written anywhere.
  ['#fault.injected', 'docs', 'all', { mode: 'docs', in3: 'reference/events#row-fault.injected' }],
  ['#nasma.fault.injected', 'docs', 'all', { in3: 'reference/events#row-fault.injected' }],
  ['#flow_add', 'docs', 'all', { in3: 'reference/operations-and-faults#row-flow.add' }],
  ['#flow.add', 'docs', 'all', { in3: 'reference/operations-and-faults#row-flow.add' }],
  ['#switch_ports', 'docs', 'all', { in3: 'reference/operations-and-faults#row-switch.ports' }],
  ['#quiet_s', 'docs', 'all', { in3: 'reference/configuration#row-quiet_s' }],
  ['#model_calls', 'docs', 'all', { in3: 'reference/configuration#row-model_calls' }],
  ['#agent.turn', 'docs', 'all', { in3: 'reference/events#row-agent.turn' }],
  ['#--repeats', 'docs', 'all', { in3: 'reference/cli#row-repeats' }],
  ['#nasma run', 'docs', 'all', { in3: 'reference/cli#nasma-run' }],
  ['#api key', 'docs', 'all', { in3: 'reference/configuration#row-api_key' }], // parts of `api_key`
  ['#how do I add a fault', 'docs', 'all', { in3: 'guides/extending#a-fault-kind' }], // stop words
  // Typos: one edit, or a swap of two neighbours, in a word of 4 letters or more.
  ['#scenaroi', 'docs', 'all', { in3: 'guides/writing-scenarios' }],
  ['#oracel', 'docs', 'all', { in3: 'concepts/agents#row-oracle' }],
  ['#faiiled', 'docs', 'all', { in3: 'concepts/telemetry#the-summary' }],
  ['#blakhole', 'docs', 'all', { in3: 'reference/operations-and-faults#row-blackhole_rule' }],
  ['#kafak', 'docs', 'all', { first: 'concepts/architecture#row-sink' }],
  ['@haku', 'runs', 'all', { runs: ['e|nov-study/nov-mobile-ticket'] }],
  [
    '@oracel kind:episode ',
    'runs',
    'all',
    { runs: ['e|oracle-sim', 'e|archive/oracle-sim', 'e|archive/2026/deep/oracle-sim'] },
  ],
  ['@faiiled kind:episode ', 'runs', 'all', { runs: ['e|archive/oracle-sim', 'e|nov-study/nov-mobile-ticket'] }],
  ['@blakhole status:failed ', 'runs', 'all', { runs: ['e|nov-study/nov-mobile-ticket'] }],
  ['@blakhole status:recovered ', 'runs', 'all', { groups: [] }],
  ['@token_budget_exhausted', 'runs', 'all', { first: 'e|nov-study/nov-mobile-ticket' }],
  // Facets: alone they list in the sidebar's order; negated; a whole key names one experiment, the
  // start of a folder's name every one so named; a value that names nothing finds nothing.
  ['@status:failed ', 'runs', 'all', { listed: ['e|archive/oracle-sim', 'e|nov-study/nov-mobile-ticket'] }],
  // The word the row shows finds the same runs as the status's id.
  ['@status:not-recovered ', 'runs', 'all', { listed: ['e|archive/oracle-sim', 'e|nov-study/nov-mobile-ticket'] }],
  ['@-status:failed kind:episode ', 'runs', 'all', { runs: ['e|oracle-sim', 'e|archive/2026/deep/oracle-sim'] }],
  ['@model:haik ', 'runs', 'all', { chips: 'model:haik', runs: ['e|nov-study/nov-mobile-ticket'] }],
  ['@exp:oracle-sim ', 'runs', 'all', { runs: ['x|oracle-sim', 's|oracle-sim', 'e|oracle-sim'] }],
  [
    '@exp:oracle-si ',
    'runs',
    'all',
    {
      listed: ['x', 's', 'e'].flatMap((k) =>
        ['oracle-sim', 'archive/oracle-sim', 'archive/2026/deep/oracle-sim'].map((x) => `${k}|${x}`),
      ),
    },
  ],
  ['@exp:archive/oracle-sim kind:experiment ', 'runs', 'all', { runs: ['x|archive/oracle-sim'] }],
  ['@org:hostng kind:scenario ', 'runs', 'all', { runs: ['s|oracle-sim', 's|archive/oracle-sim'] }],
  ['@model:nothing ', 'runs', 'all', { groups: [] }],
  ['@model:haku', 'runs', 'all', { first: 'model:haiku-5.5' }], // completed, a typo forgiven
  // A filter leaves out what has no such facet; scoped to the docs, `key:` is a word.
  ['status:failed ', 'docs', 'all', { chips: 'status:failed', groups: ['runs'] }],
  ['#status:failed ', 'runs', 'all', { mode: 'docs', chips: '', groups: [] }],
  // How a run ran, by the words its row shows.
  ['@onos', 'runs', 'all', { runs: ['e|nov-study/nov-mobile-ticket'] }],
  ['@small-tree sim', 'runs', 'all', { runs: ['e|oracle-sim', 'e|archive/oracle-sim'] }],
  ['@failed kind:episode ', 'runs', 'all', { runs: ['e|archive/oracle-sim', 'e|nov-study/nov-mobile-ticket'] }],
  // Not the failed ones, whose row shows `not recovered`.
  ['@recovered kind:episode ', 'runs', 'all', { runs: ['e|oracle-sim'] }],
  ['@haiku failed', 'runs', 'all', { runs: ['e|nov-study/nov-mobile-ticket'] }],
  // Groups in the view's order; an exact title is the Top hit; scoped, one kind and no Top hit.
  ['oracle', 'docs', 'all', { groups: ['top', 'docs', 'runs'], top: 'oracle' }],
  ['oracle', 'runs', 'all', { groups: ['top', 'runs', 'docs'] }],
  ['oracle-sim', 'runs', 'all', { top: 'oracle-sim' }],
  ['fault.injected', 'docs', 'all', { top: 'fault.injected' }],
  ['@oracle', 'docs', 'all', { mode: 'runs', groups: ['runs'] }],
  ['#oracle', 'runs', 'all', { mode: 'docs', groups: ['docs'] }],
  // A prefix scopes only an unscoped query, as its first character; `:` only on a replay.
  ['@x', 'docs', 'docs', { mode: 'docs' }],
  ['a@b', 'docs', 'all', { mode: 'all' }],
  ['>x', 'docs', 'all', { mode: 'all' }],
  [':90', 'replay', 'all', { mode: 'episode' }],
  [':90', 'runs', 'all', { mode: 'all' }],
  // Nothing found: a spelling to try; some words found: what has some.
  ['#netwrko', 'docs', 'all', { groups: [], suggest: 'networks' }],
  ['#zzzzqx', 'docs', 'all', { groups: [], suggest: undefined }],
  ['#kafka zzzzqx', 'docs', 'all', { partial: true, first: 'concepts/architecture#row-sink' }],
]

describe('search', () => {
  it.each(quality)('%j on %s (%s)', (q, view, mode, want) => {
    const r = search(q, view, mode)
    const found = r.groups.filter((g) => !g.aux || g.id === 'filters').flatMap((g) => g.items)
    const ran = found.filter((i) => i.group === 'runs').map(label)
    const got: Expect = {
      mode: r.mode,
      chips: r.parsed.filters.map(fmtFilter).join(' '),
      first: found[0] && label(found[0]),
      top: r.groups.find((g) => g.id === 'top')?.items[0].title,
      groups: r.groups.map((g) => g.id),
      runs: [...new Set(ran)].sort(),
      listed: [...new Set(ran)],
      partial: r.partial,
      suggest: r.suggestion,
    }
    const { in3, runs, ...rest } = want
    expect(got).toMatchObject({ ...rest, ...(runs && { runs: [...runs].sort() }) })
    if (in3) {
      const near = found.slice(0, 3).flatMap((i) => [i, ...(i.children ?? [])].map(label))
      expect(
        near.some((id) => id === in3 || (!in3.includes('#') && id.split('#')[0] === in3)),
        near.join(', '),
      ).toBe(true)
    }
  })

  it('keeps experiments of the same name apart, each with its link', () => {
    const eps = search('@kind:episode client-prefix-acl').groups[0].items
    expect(eps.map((i) => [label(i), i.href, i.meta])).toEqual([
      ['e|oracle-sim', `#/x/oracle-sim/e/${row.id}`, '0.9 s'],
      // No events to replay: its scenario's row; failed, so no time to recover.
      ['e|archive/oracle-sim', '#/x/archive%2Foracle-sim?scenario=client-prefix-acl', undefined],
    ])
    expect(search(`@${blackhole.id}`).groups[0].items[0]).toMatchObject({ status: 'failed', meta: '$0.42' })
  })

  it('titles a scenario from its description, without saying it twice', async () => {
    const description = 'A core link flaps, as a failing optic would. Not repairable by the owner.'
    const info = {
      ...scenarioOf('client-prefix-acl'),
      title: 'A core link flaps, as a failing optic would',
      description,
    }
    const titled = await createRunsIndex(xs, new Map([['oracle-sim', new Map([[info.name, info]])]]))
    expect(titled.get('s|oracle-sim|client-prefix-acl')).toMatchObject({
      title: info.title,
      crumb: 'oracle-sim › client-prefix-acl',
      body: 'Not repairable by the owner.',
    })
  })

  it('completes a facet with counts under the other filters, and offers no facet names', () => {
    expect(index.complete('status', '')[0]).toEqual({ value: 'failed', n: 2 })
    expect(index.complete('exp', 'ora', parseQuery('status:recovered ').filters)).toEqual([
      { value: 'oracle-sim', n: 1 },
    ])
    expect(index.complete('exp', 'nov-mob').map((v) => v.value)).toEqual(['nov-study/nov-mobile-ticket'])
    // Picking a value rewrites the token being typed, and keeps the rest.
    expect(search('status:failed blak -model:ha', 'runs').groups[0].items).toMatchObject([
      { title: '-model:haiku-5.5', meta: '1', complete: 'status:failed blak -model:haiku-5.5 ' },
    ])
    for (const q of ['@', '@sta', '@x -mo'])
      expect(search(q, 'runs').groups.some((g) => g.id === 'filters')).toBe(false)
  })

  it('offers recent picks, then the docs picks, with nothing typed', () => {
    const recent = ['docs:reference/cli', 'runs:x|oracle-sim', 'gone:x']
    const groups = search('', 'docs', 'all', recent).groups
    expect(groups.map((g) => g.id)).toEqual(['recent', 'docs'])
    expect(groups[0].items.map(label)).toEqual(['reference/cli', 'x|oracle-sim'])
    expect(groups[1].items.map(label).sort()).toEqual(DOC_PICKS.filter((p) => p !== 'reference/cli').sort())
    // Scoped, no recents: every docs page, or every experiment.
    expect(search('#').groups.map((g) => g.items.length)).toEqual([records().filter((r) => r.kind === 'page').length])
    expect(search('@').groups[0].items.map(label)).toEqual(xs.map((x) => `x|${x.key}`))
  })

  it('shows 6 of a group among others, then "Show all N"; unfolds a page\'s other matches', () => {
    const { groups } = search('oracle', 'docs')
    const found = groups.find((g) => g.id === 'docs')!.items
    const docs = (expanded?: string, unfolded?: string) => rows(groups, expanded, unfolded)[1].rows
    expect(docs().filter((r) => r.type === 'item')).toHaveLength(6)
    expect(docs().at(-1)).toMatchObject({ type: 'more', n: found.length })
    expect(docs('docs')).toHaveLength(found.length)
    const alone = search('#oracle').groups
    expect(rows(alone)[0].rows).toHaveLength(alone[0].items.length) // all of them
    const page = found.find((i) => i.children)!
    expect(docs('docs', page.id).filter((r) => r.type === 'item' && r.child)).toHaveLength(page.children!.length)
  })

  it('steps through the modes the view has with Tab', () => {
    expect([nextMode('all', 1), nextMode('docs', 1), nextMode('runs', 1), nextMode('all', -1)]).toEqual([
      'docs',
      'runs',
      'all',
      'runs',
    ])
    expect(nextMode('runs', 1, 'replay')).toBe('episode')
  })

  it('is not partial when the group with every word gave its only item to Top hit', () => {
    const fixed = (id: 'docs' | 'runs', title: string, partial: boolean): Provider => ({
      id,
      label: id,
      search: () => ({ items: [{ id: `${id}:x`, group: id, title, terms: [], exact: !partial }], partial }),
      empty: () => [],
    })
    const r = collect([fixed('docs', 'Some', true), fixed('runs', 'All', false)], 'docs', 'all', 'all')
    expect([r.groups.map((g) => g.id), r.partial]).toEqual([['top', 'docs'], false])
  })

  it('indexes a folder with a results row that names no scenario', async () => {
    const src = new FilesSource([file('bare/results.jsonl', JSON.stringify({ ...row, scenario: undefined }) + '\n')])
    const found = await createRunsIndex(await indexSource(src))
    expect(found.experiments().map((r) => r.exp)).toEqual(['bare'])
  })

  it('builds the runs index once a walk is done, and keeps only the latest', async () => {
    const src = runs()
    await queryClient.fetchQuery(experimentsQuery(src, 1))
    const build = () => queryClient.fetchQuery(runsIndexQuery(1, queryClient.getQueryState(experimentsKey(1))!, []))
    const first = await build()
    expect(await build()).toBe(first)
    // The folder read again.
    queryClient.setQueryData(experimentsKey(1), await indexSource(src), { updatedAt: Date.now() + 1000 })
    expect(await build()).not.toBe(first)
    expect(queryClient.getQueryCache().findAll({ queryKey: ['runs-index'] })).toHaveLength(1)
  })
})

describe('query', () => {
  // Typed, its chips and words, and what the box shows. A chip is a facet token followed by a space.
  it.each([
    ['blakhole status:failed -model:oracle ', 'status:failed -model:oracle', 'blakhole', 'blakhole '],
    ['status:failed blak model:hai', 'status:failed', 'blak', 'blak model:hai'], // `model:hai` is being typed
    ['http://x foo:bar ', '', 'http://x foo:bar', 'http://x foo:bar '], // not facets
    ['-exp:', '', '', '-exp:'],
    ['status: failed', '', 'failed', 'status: failed'], // no value: stays in the box, filters nothing
    ['a status:failed b ', 'status:failed', 'a b', 'a b '],
  ])('%j', (q, chips, text, rest) => {
    const p = parseQuery(q)
    expect([p.filters.map(fmtFilter).join(' '), p.text, p.rest]).toEqual([chips, text, rest])
    // Put back together from the chips and the box, it reads the same; a chip left alone stays one.
    expect(parseQuery(joinQuery(p.filters, p.rest))).toEqual(p)
    expect(parseQuery(joinQuery(p.filters, '')).filters).toEqual(p.filters)
  })

  const models = ['haiku-5.5', 'haiku-4', 'oracle', 'sonnet-5', 'deepseek-v4.1-flash']
  const exps = ['nov-study/nov-mobile-ticket', 'nov-study-v0/nov-mobile-ticket', 'oracle-sim']
  // The value it names exactly, else all it starts (or a folder in a path starts), else its near misses.
  it.each([
    [models, 'oracle', ['oracle']],
    [models, 'haik', ['haiku-5.5', 'haiku-4']],
    [models, 'orakle', ['oracle']],
    [models, 'oracel', ['oracle']], // a swap is one edit
    [models, 'deepsek', ['deepseek-v4.1-flash']], // in its first word
    [models, 'haku', ['haiku-5.5', 'haiku-4']], // near a start
    [models, 'sonent', ['sonnet-5']],
    [models, 'gpt', []],
    [exps, 'nov-mobile-ticket', exps.slice(0, 2)],
    [exps, 'nov-study/', exps.slice(0, 1)],
  ])('resolves %j', (values, typed, want) => {
    expect([...resolve(values, typed)]).toEqual(want)
  })
})

describe('highlight', () => {
  // An identifier marks whole identifiers, however written; a word the parts it starts.
  it.each([
    ['`fault.injected` then fault_injected', 'fault.injected', ['fault.injected', 'fault_injected']],
    ['a blackhole_rule drops', 'blackhole', ['blackhole']],
    ['FaultSpec and faults', 'fault', ['Fault', 'faults']],
  ])('%j for %j', (text, term, marked) => {
    expect(ranges(text, [term]).map((r) => text.slice(r.start, r.end))).toEqual(marked)
  })

  it('cuts a snippet around the densest hits', () => {
    const text = `${'filler words here '.repeat(20)}the fault was injected here ${'more words '.repeat(20)}`
    const s = snippet(text, ['fault', 'injected'], 80)
    expect(s).toMatch(/^….*fault was injected.*…$/)
    expect(s.length).toBeLessThanOrEqual(82)
  })
})
