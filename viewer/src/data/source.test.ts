import { expect, test } from 'vitest'
import { Folder } from './__fixtures__/folder'
import { DirectorySource } from './source'

test('a folder listed once is read without looking up its handles again', async () => {
  const log: string[] = []
  const tree = { x: { 'results.jsonl': 'row', e1: { 'events.jsonl': 'ev' } } }
  const src = new DirectorySource(new Folder('runs', tree, 'runs', log) as unknown as FileSystemDirectoryHandle)
  // Before any listing, each step is looked up.
  expect(await src.read('x/results.jsonl')).toBe('row')
  expect(log).toEqual(['dir x', 'file results.jsonl'])
  log.length = 0
  await src.list('x')
  expect(await src.read('x/results.jsonl')).toBe('row')
  expect(await src.head('x/e1/events.jsonl', 1)).toBe('e')
  expect(log).toEqual(['file events.jsonl'])
})
