import type { DeviceKind } from '@/data/types'

/** Icon paths drawn inside the canvas SVG (24 px grid, stroke icons). */
export const PATHS: Record<string, string> = {
  switch: '<rect x="3" y="8" width="18" height="8" rx="2"/><path d="M7 12h.01M10.5 12h.01M14 12h3"/>',
  // The usual router symbol: a disc with arrows out and in.
  router: '<circle cx="12" cy="12" r="9"/><path d="M8 9h6m-2-2 2 2-2 2M16 15h-6m2-2-2 2 2 2"/>',
  server:
    '<rect x="4" y="4" width="16" height="7" rx="2"/><rect x="4" y="13" width="16" height="7" rx="2"/><path d="M8 7.5h.01M8 16.5h.01"/>',
  monitor: '<path d="M3 12h4l3-7 4 14 3-7h4"/>',
  customer: '<rect x="3" y="5" width="18" height="11" rx="2"/><path d="M8 20h8M12 16v4"/>',
  phone: '<rect x="7" y="3" width="10" height="18" rx="2.5"/><path d="M11 18h2"/>',
  host: '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M8 9h8M8 13h5"/>',
  // A robot's head: antenna, two eyes, ears.
  agent:
    '<rect x="4.5" y="8" width="15" height="12" rx="3"/><circle cx="12" cy="3.5" r="1.5"/><path d="M12 5v3M9 12.5v2.5M15 12.5v2.5M2 12.5v3.5M22 12.5v3.5"/>',
  bell: '<path d="M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15z"/><path d="M10 21h4"/>',
  ticket:
    '<path d="M3 9a3 3 0 0 1 0 6v2a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-2a3 3 0 0 1 0-6V7a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2z"/><path d="M13 5v2M13 11v2M13 17v2"/>',
  mail: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/>',
  wrench:
    '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.8-3.8a6 6 0 0 1-7.9 7.9l-6.9 6.9a2.1 2.1 0 0 1-3-3l6.9-6.9a6 6 0 0 1 7.9-7.9z"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
  alert: '<path d="M12 8v5M12 16.5h.01"/>',
  wave: '<path d="M2 12c2-4 4-4 6 0s4 4 6 0 4-4 6 0"/>',
  lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
}

export const DEVICE_LABEL: Record<DeviceKind, string> = {
  switch: 'switch',
  router: 'router',
  server: 'server',
  monitor: 'monitor',
  customer: 'customer',
  phone: 'phone',
  host: 'host',
}
