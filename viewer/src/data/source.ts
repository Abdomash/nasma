/**
 * Where runs come from. Everything is read in the browser: a folder the user picks
 * (File System Access API), files dropped or chosen with a folder input, or, in
 * development, the repository's `runs/` served by the Vite dev server.
 */
export interface Entry {
  name: string
  kind: 'file' | 'directory'
}

export interface Source {
  label: string
  /** Where the opened folder is: an absolute path when known (dev server), else its name. */
  root: string
  list(path: string): Promise<Entry[]>
  read(path: string): Promise<string>
  /** The first `bytes` of a file, to read an episode's first event without loading it all. */
  head(path: string, bytes: number): Promise<string>
  /**
   * The file itself, where reading is slow (a picked folder): its size and modification time say
   * whether it changed, so what has not need not be read again.
   */
  file?(path: string): Promise<File>
}

export const join = (...p: string[]) => p.filter(Boolean).join('/')

export class HttpSource implements Source {
  label: string
  root: string
  private base: string
  constructor(base: string, label = 'runs') {
    this.base = base
    this.label = label
    this.root = label
  }
  async list(path: string) {
    const r = await fetch(`${this.base}/${path}`)
    if (!r.ok) return []
    this.root = r.headers.get('x-runs-root') ?? this.root
    return (await r.json()) as Entry[]
  }
  async read(path: string) {
    const r = await fetch(`${this.base}/${path}`)
    if (!r.ok) throw new Error(`${path}: ${r.status}`)
    return r.text()
  }
  async head(path: string, bytes: number) {
    const r = await fetch(`${this.base}/${path}`, { headers: { Range: `bytes=0-${bytes - 1}` } })
    if (!r.ok) throw new Error(`${path}: ${r.status}`)
    return (await r.text()).slice(0, bytes)
  }
}

/**
 * The demo the web build ships (`viewer/public/demo`, from `scripts/viewer_demo.py`): plain files
 * next to the site, and an `index.json` listing every folder, since a static host lists none. It
 * also names the episode to start on.
 */
export class StaticSource implements Source {
  label: string
  root: string
  private index?: Promise<{ start: { experiment: string; episode: string; t?: number }; folders: Record<string, Entry[]> }>
  constructor(
    private base: string,
    label: string,
  ) {
    this.label = label
    this.root = label
  }
  private load() {
    return (this.index ??= this.read('index.json').then(JSON.parse))
  }
  /** The experiment and episode to open first, and the moment to start at. */
  async start() {
    return (await this.load()).start
  }
  async list(path: string) {
    return (await this.load()).folders[path] ?? []
  }
  async read(path: string) {
    const r = await fetch(`${this.base}/${path}`)
    if (!r.ok) throw new Error(`${path}: ${r.status}`)
    return r.text()
  }
  async head(path: string, bytes: number) {
    return (await this.read(path)).slice(0, bytes)
  }
}

export class DirectorySource implements Source {
  label: string
  root: string
  /** Handles by path, so a deep folder is looked up once, not segment by segment on every call. */
  private dirs = new Map<string, Promise<FileSystemDirectoryHandle>>()
  constructor(readonly handle: FileSystemDirectoryHandle) {
    this.dirs.set('', Promise.resolve(handle))
    this.label = handle.name
    this.root = handle.name
  }
  private dir(path: string): Promise<FileSystemDirectoryHandle> {
    let d = this.dirs.get(path)
    if (!d) {
      const cut = path.lastIndexOf('/')
      d = this.dir(path.slice(0, Math.max(0, cut))).then((p) => p.getDirectoryHandle(path.slice(cut + 1)))
      d.catch(() => this.dirs.delete(path)) // a folder missing now may be there on a refresh
      this.dirs.set(path, d)
    }
    return d
  }
  /**
   * File handles a listing returned. Each call on a handle is a round trip, and a slow one where the
   * folder is on another system (Windows reading WSL), so a handle already seen is not looked up again.
   */
  private files = new Map<string, FileSystemFileHandle>()
  async file(path: string) {
    const parts = path.split('/').filter(Boolean)
    const name = parts.pop()!
    return (this.files.get(path) ?? (await (await this.dir(parts.join('/'))).getFileHandle(name))).getFile()
  }
  async list(path: string) {
    const out: Entry[] = []
    // @ts-expect-error: entries() is in every browser that has showDirectoryPicker, but not in TS's lib yet.
    for await (const [name, h] of (await this.dir(path)).entries()) {
      out.push({ name, kind: h.kind })
      const at = join(path, name)
      if (h.kind === 'directory') this.dirs.set(at, Promise.resolve(h))
      else this.files.set(at, h)
    }
    return out
  }
  async read(path: string) {
    return (await this.file(path)).text()
  }
  async head(path: string, bytes: number) {
    return (await this.file(path)).slice(0, bytes).text()
  }
}

/** Files from `<input webkitdirectory>` or a drop; paths come from `webkitRelativePath`. */
export class FilesSource implements Source {
  label: string
  root = ''
  private files = new Map<string, File>()
  constructor(files: File[], label?: string) {
    for (const f of files) {
      const rel = (f as File & { webkitRelativePath?: string }).webkitRelativePath || f.name
      this.files.set(rel, f)
    }
    // Strip the common top folder so paths start inside what the user picked.
    const tops = new Set([...this.files.keys()].map((p) => p.split('/')[0]))
    if (tops.size === 1 && [...this.files.keys()].every((p) => p.includes('/'))) {
      const top = [...tops][0]
      this.files = new Map([...this.files].map(([p, f]) => [p.slice(top.length + 1), f]))
      this.label = label ?? top
    } else this.label = label ?? 'files'
    this.root = this.label
  }
  /** Each folder's entries, built on the first listing: a walk lists hundreds of folders of thousands of files. */
  private dirs?: Map<string, Map<string, Entry>>
  async list(path: string) {
    if (!this.dirs) {
      this.dirs = new Map()
      for (const p of this.files.keys()) {
        const parts = p.split('/')
        parts.forEach((name, i) => {
          const dir = parts.slice(0, i).join('/')
          if (!this.dirs!.has(dir)) this.dirs!.set(dir, new Map())
          this.dirs!.get(dir)!.set(name, { name, kind: i < parts.length - 1 ? 'directory' : 'file' })
        })
      }
    }
    return [...(this.dirs.get(path)?.values() ?? [])]
  }
  private get(path: string) {
    const f = this.files.get(path)
    if (!f) throw new Error(`${path}: not found`)
    return f
  }
  async read(path: string) {
    return this.get(path).text()
  }
  async head(path: string, bytes: number) {
    return this.get(path).slice(0, bytes).text()
  }
}
