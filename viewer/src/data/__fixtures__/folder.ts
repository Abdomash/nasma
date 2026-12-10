export type Tree = { [name: string]: string | Tree }

/**
 * A folder as Chromium's picker gives it, over a tree of names and texts. Its methods are on the
 * prototype, so IndexedDB keeps a handle as plain data (as a browser keeps a real one); `id` says
 * which folder on disk it is, and `log`, when given, records each lookup (a round trip in a browser).
 */
export class Folder {
  readonly kind = 'directory'
  constructor(
    readonly name: string,
    readonly tree: Tree,
    readonly id = name,
    readonly log?: string[],
  ) {}
  child(n: string) {
    const v = this.tree[n]
    if (v == null) throw new DOMException(n, 'NotFoundError')
    return typeof v === 'string' ? new Leaf(n, v) : new Folder(n, v, `${this.id}/${n}`, this.log)
  }
  async getDirectoryHandle(n: string) {
    this.log?.push(`dir ${n}`)
    return this.child(n)
  }
  async getFileHandle(n: string) {
    this.log?.push(`file ${n}`)
    return this.child(n)
  }
  async *entries() {
    for (const n of Object.keys(this.tree)) yield [n, this.child(n)]
  }
  async isSameEntry(other: { id?: string }) {
    return other.id === this.id
  }
}

export class Leaf {
  readonly kind = 'file'
  constructor(
    readonly name: string,
    readonly text: string,
  ) {}
  async getFile() {
    // Fixed, as a file on disk not written since; a new text changes its size.
    return new File([this.text], this.name, { lastModified: 1 })
  }
}
