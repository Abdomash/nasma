import 'fake-indexeddb/auto'
import { expect, test, vi } from 'vitest'
import { indexSource, loadTimeline } from './index'
import { Folder, type Tree } from './__fixtures__/folder'
import { forget, keepWalk, lastWalk } from './kept'
import { DirectorySource, FilesSource } from './source'
import { experimentsQuery, queryClient } from '@/app/queries'

const event = (time: string) => JSON.stringify({ specversion: '1.0', id: 'e1', type: 'x', time, data: {} }) + '\n'
const row = (id: string, over: object) => JSON.stringify({ id, experiment: 'x', ...over }) + '\n'
const experiment = (start: string): Tree => ({
  'results.jsonl':
    row('done', { completed: true, valid: true, seconds: 61.5, agent_start_at: 12.25 }) +
    row('again', { completed: false, seconds: 30 }),
  done: { 'events.jsonl': event(start) },
  again: { 'events.jsonl': event('2026-11-30T11:00:00Z') },
  running: { 'plan.json': JSON.stringify({ id: 'running' }), 'events.jsonl': event('2026-11-30T12:00:00Z') },
})
/** The folder `id` on disk, opened again (a new handle and source, as after a reload). */
const open = (id: string, tree: Tree = { x: experiment('2026-11-30T10:00:00Z') }) =>
  new DirectorySource(new Folder('runs', tree, id) as unknown as FileSystemDirectoryHandle)

const timeline = async (src: DirectorySource) => {
  const [exp] = await indexSource(src)
  const head = vi.spyOn(src, 'head')
  const starts = await loadTimeline(src, exp)
  return { starts: Object.fromEntries(starts), read: head.mock.calls.map(([p]) => p.split('/')[1]).sort() }
}

test('a start is read once for an episode with a final row, every time for one that may run again, and never for one still running', async () => {
  // One still running has no duration yet, so the header's times have no use for its start.
  const all = { done: Date.parse('2026-11-30T10:00:00Z'), again: Date.parse('2026-11-30T11:00:00Z') }
  expect(await timeline(open('a'))).toEqual({ starts: all, read: ['again', 'done'] })
  // A reload reads only the episode that may still change.
  expect(await timeline(open('a'))).toEqual({ starts: all, read: ['again'] })
})

test('what is kept belongs to one folder: another of the same name clears it, and closing forgets it', async () => {
  const xs = await indexSource(open('c'))
  await keepWalk(open('c'), xs)
  await timeline(open('c'))
  const again = await lastWalk(open('c'))
  expect(again?.map((x) => [x.key, x.kept, x.results.length, [...x.episodes.keys()]])).toEqual(
    xs.map((x) => [x.key, true, x.results.length, [...x.episodes.keys()]]),
  )
  // Another folder named `runs`, holding the same episode, gets nothing of the first one's.
  expect(await lastWalk(open('d'))).toBeUndefined()
  const other = await timeline(open('d', { x: experiment('2026-12-01T09:00:00Z') }))
  expect([other.starts.done, other.read]).toEqual([Date.parse('2026-12-01T09:00:00Z'), ['again', 'done']])
  expect(await lastWalk(open('c'))).toBeUndefined()
  await keepWalk(open('c'), xs)
  await forget()
  expect(await lastWalk(open('c'))).toBeUndefined()
  // Files from an input are a snapshot: nothing is kept for them.
  const files = new FilesSource([new File([row('e', {})], 'results.jsonl')], 'x')
  await keepWalk(files, xs)
  expect(await lastWalk(files)).toBeUndefined()
})

test('a walk kept again replaces the last one, the experiments it no longer has included', async () => {
  const exp = { 'results.jsonl': row('e', {}) }
  const xs = await indexSource(open('k', { a: exp, b: exp }))
  await keepWalk(open('k'), xs)
  expect((await lastWalk(open('k')))?.map((x) => x.key)).toEqual(['a', 'b'])
  await keepWalk(open('k'), xs.slice(1))
  expect((await lastWalk(open('k')))?.map((x) => x.key)).toEqual(['b'])
})

test('a kept walk is read back as the fields it was written with', async () => {
  // A change here changes what a kept walk holds: bump `WALK` in kept.ts with it.
  const [x] = await indexSource(open('p'))
  expect(Object.keys(x).sort()).toMatchInlineSnapshot(`
    [
      "backend",
      "budget",
      "control",
      "description",
      "episodes",
      "key",
      "lastRun",
      "launches",
      "leftOut",
      "name",
      "path",
      "results",
      "scenarios",
      "stamps",
      "topology",
    ]
  `)
  expect(Object.keys(x.results[0]).sort()).toMatchInlineSnapshot(`
    [
      "backend",
      "commit",
      "completed",
      "control",
      "costUsd",
      "error",
      "experiment",
      "faults",
      "id",
      "messages",
      "model",
      "modelCalls",
      "raw",
      "recovered",
      "repeat",
      "scenario",
      "seconds",
      "stopReason",
      "ticketOrg",
      "topology",
      "treatment",
      "trigger",
      "ttr",
      "valid",
      "validity",
      "wokenBy",
    ]
  `)
})

test('the folder a link names is reached first, by the walk\'s own rules', async () => {
  const exp = { 'results.jsonl': row('e', {}) }
  const src = open('e', { a: exp, b: { c: exp, d: exp }, '.hidden': exp, x: { ...exp, archive: exp } })
  const walk = async (first: string) => {
    const list = vi.spyOn(src, 'list')
    const keys = (await indexSource(src, { first })).map((x) => x.key)
    const listed = list.mock.calls.map(([p]) => p)
    list.mockRestore()
    return { keys, listed }
  }
  const all = ['a', 'x', 'b/c', 'b/d'] // top level first
  const { keys, listed } = await walk('b/d')
  expect(keys).toEqual(all)
  expect(listed.slice(0, 3)).toEqual(['', 'b', 'b/d'])
  expect(listed.filter((p) => p === 'b/d')).toHaveLength(1)
  // A link to a folder that is not there, a hidden one or one inside an experiment changes nothing.
  for (const first of ['gone', '.hidden', 'x/archive']) expect((await walk(first)).keys).toEqual(all)
})

test('on a reload an experiment that is finished and unchanged is not read again', async () => {
  const final = (id: string) => row(id, { completed: true, valid: true, seconds: 5 })
  const tree = (rows: string, more: Tree = {}): Tree => ({
    done: { 'results.jsonl': rows, a: { 'events.jsonl': event('2026-11-30T10:00:00Z') }, ...more },
    open: experiment('2026-11-30T10:00:00Z'),
  })
  const reload = async (t: Tree) => {
    const src = open('g', t)
    const kept = new Map((await lastWalk(src))!.map((x) => [x.key, x]))
    const list = vi.spyOn(src, 'list')
    const xs = await indexSource(src, { kept })
    return { listed: list.mock.calls.map(([p]) => p).sort(), xs }
  }
  await keepWalk(open('g'), await indexSource(open('g', tree(final('a')))))
  // `open` has an episode that may run again, so it is read; `done` is taken as kept.
  const same = await reload(tree(final('a')))
  expect(same.listed).toEqual(['', 'open'])
  expect(same.xs.map((x) => [x.key, x.kept, x.results.length])).toEqual([
    ['done', false, 1],
    ['open', undefined, 3],
  ])
  // A new row changes results.jsonl, so the experiment is read again.
  const more = await reload(tree(final('a') + final('b'), { b: { 'events.jsonl': event('2026-11-30T11:00:00Z') } }))
  expect(more.listed).toEqual(['', 'done', 'open'])
  expect(more.xs[0].results.map((r) => r.id)).toEqual(['a', 'b'])
})

test('a reload shows the last walk while it walks again, and ends with the folder as it is', async () => {
  const before = { x: experiment('2026-11-30T10:00:00Z') }
  await keepWalk(open('h'), await indexSource(open('h', before)))
  const now = { x: experiment('2026-11-30T10:00:00Z'), y: { 'results.jsonl': row('n', {}) } }
  const shown: string[][] = []
  const off = queryClient.getQueryCache().subscribe((e) => {
    const xs = e.query.queryKey[1] === 202 ? (e.query.state.data as { key: string; kept?: boolean }[] | undefined) : undefined
    if (xs) shown.push(xs.map((x) => `${x.key}${x.kept ? ' (kept)' : ''}`))
  })
  const xs = await queryClient.fetchQuery(experimentsQuery(open('h', now), 202))
  off()
  expect(shown[0]).toEqual(['x (kept)'])
  expect(xs.map((x) => [x.key, x.kept])).toEqual([
    ['x', undefined],
    ['y', undefined],
  ])
})
