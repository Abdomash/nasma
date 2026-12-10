import { MOD_KEY } from './sidebar'

/**
 * Every shortcut in one place: the `?` sheet shows them, and each control's tooltip shows its own
 * from here, so the two can't disagree.
 */
export const KEYS = {
  help: { keys: ['?'], label: 'Show shortcuts' },
  sidebar: { keys: [MOD_KEY, 'B'], label: 'Fold or unfold the sidebar' },
  theme: { keys: ['Shift', 'T'], label: 'Switch between light and dark' },
  search: { keys: [MOD_KEY, 'K'], label: 'Search everything' },
  filter: { keys: ['/'], label: 'Filter the scenarios (Runs)' },
  play: { keys: ['Space'], label: 'Play or pause' },
  prev: { keys: ['←'], label: 'Previous event' },
  next: { keys: ['→'], label: 'Next event' },
  slower: { keys: ['['], label: 'Slower' },
  faster: { keys: [']'], label: 'Faster' },
  events: { keys: ['E'], label: 'Fold or unfold the events column' },
  legend: { keys: ['L'], label: 'Show or hide the legend' },
  fit: { keys: ['0'], label: 'Fit the network to the view' },
  zoomIn: { keys: ['+'], label: 'Zoom in' },
  zoomOut: { keys: ['−'], label: 'Zoom out' },
  full: { keys: ['F'], label: 'Full screen' },
  close: { keys: ['Esc'], label: 'Close the open card or dialog' },
  // Pairs the sheet shows on one line; each control's tooltip uses the single keys above.
  step: { keys: ['←', '→'], label: 'Previous or next event' },
  speed: { keys: ['[', ']'], label: 'Slower or faster' },
  zoom: { keys: ['+', '−', '0'], label: 'Zoom in, out, or fit' },
} as const

export type Shortcut = keyof typeof KEYS

// Two columns of about the same height: what works everywhere and the canvas's gestures, then the replay's keys.
export const SHEET: { title: string; keys: Shortcut[]; gestures?: [string, string][] }[] = [
  { title: 'Everywhere', keys: ['search', 'filter', 'sidebar', 'theme', 'help'] },
  {
    title: 'On the canvas',
    keys: [],
    // Only what isn't obvious: clicking and dragging the timeline or the canvas needs no telling.
    gestures: [
      ['Pinch, or ' + MOD_KEY + ' and scroll', 'Zoom at the pointer'],
      ['Drag it; an org by its top', 'Move a device or an org'],
    ],
  },
  { title: 'Replay', keys: ['play', 'step', 'speed', 'zoom', 'events', 'legend', 'full'] },
]

/** True when a key press is meant for a text field, not for a shortcut. */
export const typing = (e: KeyboardEvent) =>
  e.target instanceof HTMLElement && (/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) || e.target.isContentEditable)
