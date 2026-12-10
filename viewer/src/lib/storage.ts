// localStorage can throw (private mode, blocked storage): then nothing is remembered.

export const read = (key: string) => {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

export const write = (key: string, value: string) => {
  try {
    localStorage.setItem(key, value)
  } catch {
    /* not remembered */
  }
}

export const remove = (key: string) => {
  try {
    localStorage.removeItem(key)
  } catch {
    /* nothing was remembered */
  }
}

export const keys = (): string[] => {
  try {
    return Object.keys(localStorage)
  } catch {
    return []
  }
}

/** An IndexedDB call that may fail (tests, a private window, blocked storage): then nothing is kept. */
export async function quietly<T>(f: () => Promise<T>): Promise<T | undefined> {
  try {
    return await f()
  } catch {
    return undefined
  }
}
