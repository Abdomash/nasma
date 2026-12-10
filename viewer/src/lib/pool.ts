/** Run `work` on each item, `size` at a time; the items it returns are queued too. */
export function pool<T>(items: T[], size: number, work: (item: T) => Promise<T[]>): Promise<void> {
  return new Promise((resolve, reject) => {
    const queue = [...items]
    let active = 0
    let failed = false
    const next = () => {
      if (!queue.length && !active) return resolve()
      while (active < size && queue.length) {
        active++
        work(queue.shift()!).then(
          (more) => {
            active--
            if (failed) return // start nothing more
            queue.push(...more)
            next()
          },
          (e) => {
            failed = true
            reject(e)
          },
        )
      }
    }
    next()
  })
}
