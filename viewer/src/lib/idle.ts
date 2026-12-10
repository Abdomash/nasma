/** Run `f` when the browser is idle (by `timeout` ms at the latest); where it can't tell, soon after. */
export const idle = (f: (d: IdleDeadline) => void, timeout?: number): number =>
  'requestIdleCallback' in globalThis
    ? requestIdleCallback(f, { timeout })
    : (setTimeout(() => f({ didTimeout: true, timeRemaining: () => 8 }), 50) as unknown as number)
