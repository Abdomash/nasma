import { clear, createStore, delMany, get, getMany, set, setMany } from 'idb-keyval'
import { idle } from '@/lib/idle'
import { quietly } from '@/lib/storage'
import type { Experiment } from './index'
import { DirectorySource, type Source } from './source'

/*
 * What the browser keeps of a folder opened in place (Chromium's picker or a drop) between visits,
 * so a slow folder (Windows reading WSL, where each file call is a round trip of several ms) is read
 * less: its last walk and when its finished episodes started. One folder at a time: opening another
 * clears it, and closing the folder forgets it.
 */
const store = createStore('nasma-kept', 'kept')

/**
 * Whether this folder's data may be kept: only a folder read in place (one served over HTTP is
 * fast, and files from an input are a snapshot), and only the one whose data is there
 * (`isSameEntry`, so never another folder of the same name). Opening a new one clears the old one's.
 */
const owned = new WeakMap<Source, Promise<boolean>>()
export function keeps(src: Source): Promise<boolean> {
  if (!(src instanceof DirectorySource)) return Promise.resolve(false)
  let mine = owned.get(src)
  if (!mine) {
    mine = quietly(async () => {
      const folder = await get<FileSystemDirectoryHandle>('folder', store)
      if (folder && (await src.handle.isSameEntry(folder))) return true
      await clear(store)
      await set('folder', src.handle, store)
      return true
    }).then(Boolean)
    owned.set(src, mine)
  }
  return mine
}

/** When episodes started, by keys `startKey` makes: reading each costs a file read. */
export const knownStarts = (keys: string[]) =>
  keys.length ? quietly(() => getMany<number | undefined>(keys, store)) : Promise.resolve([])
export const keepStarts = (entries: [string, number][]) =>
  void (entries.length && quietly(() => setMany(entries, store)))

/**
 * The folder's last walk, to show at once while it is walked again (it takes seconds on a slow
 * folder); its experiments are marked `kept` until the walk replaces them. The key has a version:
 * bump it when `Experiment` changes (kept.test.ts pins its fields). It holds the keys of the
 * experiments, each kept under its own key.
 */
const WALK = 'walk:3'

export async function lastWalk(src: Source): Promise<Experiment[] | undefined> {
  if (!(await keeps(src))) return undefined
  const xs = await quietly(async () => {
    const keys = await get<string[]>(WALK, store)
    return keys && getMany<Experiment | undefined>(keys, store)
  })
  return xs?.every(Boolean) ? xs.map((x) => ({ ...x!, kept: true })) : undefined
}

/**
 * Keep a walk. Copying it into IndexedDB holds the main thread (about 0.1 s for 7,000 results rows), so
 * each experiment is written on its own when the page is idle, and the list of them last.
 */
export async function keepWalk(src: Source, experiments: Experiment[]) {
  if (!(await keeps(src))) return
  const keys = experiments.map((x) => `${WALK}:${x.key}`)
  for (const [i, x] of experiments.entries()) {
    await new Promise((done) => idle(done, 5000))
    await quietly(() => set(keys[i], x, store))
  }
  await quietly(async () => {
    const before = (await get<string[]>(WALK, store)) ?? []
    await set(WALK, keys, store)
    await delMany(
      before.filter((k) => !keys.includes(k)),
      store,
    )
  })
}

/** Forget everything kept, when the folder is closed. */
export const forget = () => quietly(() => clear(store))
