import { useEffect } from 'react'
import { create } from 'zustand'

export const SPEEDS = [0.02, 0.05, 0.1, 0.25, 0.5, 1, 2, 4, 10]

interface Playback {
  now: number
  duration: number
  playing: boolean
  /** Episode seconds per wall second. */
  speed: number
  selected: string | null
  reset(duration: number): void
  seek(t: number): void
  setPlaying(p: boolean): void
  setSpeed(s: number): void
  select(key: string | null): void
  /** Pause at `t` and select the event `key` there: what picking an event does. */
  seekTo(t: number, key?: string): void
}

/** A speed that plays the whole episode in about 30 s of wall time, capped at real time. */
export const naturalSpeed = (duration: number) => SPEEDS.findLast((s) => s <= Math.max(duration / 30, SPEEDS[0])) ?? 1

export const usePlayback = create<Playback>((set, get) => ({
  now: 0,
  duration: 1,
  playing: false,
  speed: 1,
  selected: null,
  // At least a millisecond: the timeline divides by it, and an episode can end at t = 0.
  reset: (duration) =>
    set({
      duration: Math.max(duration, 1e-3),
      now: 0,
      playing: false,
      speed: Math.min(1, naturalSpeed(duration)),
      selected: null,
    }),
  seek: (t) => set({ now: Math.max(0, Math.min(get().duration, t)) }),
  setPlaying: (playing) =>
    set({
      playing,
      ...(playing ? { selected: null } : {}),
      ...(playing && get().now >= get().duration ? { now: 0 } : {}),
    }),
  setSpeed: (speed) => set({ speed }),
  select: (selected) => set({ selected }),
  seekTo: (t, key) => {
    get().seek(t)
    set({ playing: false, ...(key ? { selected: key } : {}) })
  },
}))

/** Advance `now` while playing. */
export function usePlayLoop() {
  useEffect(() => {
    let raf = 0
    let last = performance.now()
    const tick = (ts: number) => {
      const dt = (ts - last) / 1000
      last = ts
      const s = usePlayback.getState()
      if (s.playing) {
        const now = s.now + dt * s.speed
        if (now >= s.duration) usePlayback.setState({ now: s.duration, playing: false })
        else usePlayback.setState({ now })
      }
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [])
}

/** How long a short-lived visual stays on screen, in episode seconds: `wall` seconds of wall time. */
export const visual = (speed: number, wall = 1.4) => wall * speed
