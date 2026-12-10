import { createStore, del, get, set } from 'idb-keyval'
import { DirectorySource, FilesSource, type Source } from '@/data/source'
import { quietly } from '@/lib/storage'

/** A folder handle with the permission calls Chromium has and TS's lib doesn't yet. */
export type Handle = FileSystemDirectoryHandle & {
  queryPermission(o: { mode: 'read' }): Promise<PermissionState>
  requestPermission(o: { mode: 'read' }): Promise<PermissionState>
}

/** Where the folder is remembered: the database and store earlier builds used, so it is still found. */
const store = createStore('nasma', 'kv')

/**
 * The folder last opened with the picker, so a reload can open it again (Chromium); any other
 * folder opened, or closing it, forgets it. Where IndexedDB fails, nothing is remembered.
 */
export const remember = (s: Source | null) =>
  void quietly(() => (s instanceof DirectorySource ? set('folder', s.handle, store) : del('folder', store)))
export const recall = () => quietly(() => get<Handle>('folder', store))

const chosen = (s: Source | null) => {
  if (s) remember(s)
  return s
}

/** Ask for a folder: the File System Access API where available, else a folder input. */
export async function pickFolder(): Promise<Source | null> {
  const w = window as Window & { showDirectoryPicker?: (o?: object) => Promise<FileSystemDirectoryHandle> }
  if (w.showDirectoryPicker) {
    try {
      return chosen(new DirectorySource(await w.showDirectoryPicker({ mode: 'read' })))
    } catch {
      return null // cancelled
    }
  }
  return new Promise((resolve) => {
    const input = document.createElement('input')
    input.type = 'file'
    input.webkitdirectory = true
    input.multiple = true
    input.onchange = () => resolve(chosen(input.files?.length ? new FilesSource([...input.files]) : null))
    input.click()
  })
}

/**
 * Files from a drop: one folder as a handle where the browser gives one (Chromium: read in place,
 * refreshable, remembered), else everything dropped walked through the entries API.
 */
export async function sourceFromDrop(dt: DataTransfer): Promise<Source | null> {
  const item = dt.items[0] as
    (DataTransferItem & { getAsFileSystemHandle?(): Promise<FileSystemHandle | null> }) | undefined
  const handle = dt.items.length === 1 ? item?.getAsFileSystemHandle?.() : undefined
  // Both read now: the items are gone once the drop handler awaits.
  const items = [...dt.items].map((i) => i.webkitGetAsEntry()).filter(Boolean) as FileSystemEntry[]
  const h = await handle?.catch(() => null)
  if (h?.kind === 'directory') return chosen(new DirectorySource(h as FileSystemDirectoryHandle))
  const files: File[] = []
  const walk = async (entry: FileSystemEntry, prefix: string): Promise<void> => {
    if (entry.isFile) {
      const f = await new Promise<File>((res, rej) => (entry as FileSystemFileEntry).file(res, rej))
      Object.defineProperty(f, 'webkitRelativePath', { value: prefix + entry.name })
      files.push(f)
    } else if (entry.isDirectory) {
      const reader = (entry as FileSystemDirectoryEntry).createReader()
      let batch: FileSystemEntry[]
      do {
        batch = await new Promise((res, rej) => reader.readEntries(res, rej))
        await Promise.all(batch.map((e) => walk(e, `${prefix}${entry.name}/`)))
      } while (batch.length)
    }
  }
  await Promise.all(items.map((e) => walk(e, '')))
  return chosen(files.length ? new FilesSource(files) : null)
}
