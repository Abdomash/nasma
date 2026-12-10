import type { KeyboardEvent } from 'react'
import type { AgentState } from './scene'

/** Enter or Space on a focused device, agent or link picks it, as a click does. */
export const pickKey = (onPick: () => void) => (e: KeyboardEvent) => {
  if (e.key === 'Enter' || e.key === ' ') {
    e.preventDefault()
    e.stopPropagation()
    onPick()
  }
}

// The sizes of an agent's marks, which the layouts make room for.

/** A team agent's short name: the last part of its path (`ran/west/cluster-1` is `cluster-1`). */
export const shortName = (id: string) => id.slice(id.lastIndexOf('/') + 1)
/** A name cut to `n` characters, an ellipsis standing for the rest. */
export const clip = (s: string, n: number) => (s.length > n ? `${s.slice(0, n - 1)}…` : s)
export const STATE_WORD: Record<AgentState, string> = { idle: '', waiting: 'waiting', acting: 'acting', done: 'done' }

export const CHIP_H = 28
/** An agent chip's width: its marker and robot, its name, and room for its state in words. */
export const chipWidth = (name: string) => 104 + name.length * 8.4

export const TAG_H = 18
/** A team agent's tag: a robot, the short name, and the state in words when there is one. */
export const tagWidth = (id: string, state = '') =>
  20 + shortName(id).length * 7.2 + (state ? 20 + state.length * 6.6 : 6)
