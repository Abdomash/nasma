import {
  Bell,
  CircleCheck,
  CircleX,
  Cpu,
  Flag,
  Lock,
  Mail,
  Radar,
  Reply,
  Search,
  ShieldCheck,
  Ticket,
  TriangleAlert,
  Wrench,
  type LucideIcon,
} from 'lucide-react'
import type { Episode, Item } from '@/data/types'
import { agentColor } from '@/lib/orgs'

/** Each kind's icon (the event search's `error` too); an action and a reply have their own in `look`. */
export const ICON: Record<string, LucideIcon> = {
  fault: TriangleAlert,
  'fault-cleared': ShieldCheck,
  ticket: Ticket,
  alert: Bell,
  action: Wrench,
  monitor: Radar,
  message: Mail,
  turn: Cpu,
  stop: Flag,
  recovered: CircleCheck,
  error: CircleX,
}

/** Kinds coloured by who did them; the rest by what happened. */
const BY_ACTOR = new Set(['ticket', 'alert', 'message', 'turn'])

/** An event's icon (what happened) and colour (who did it). */
export function look(it: Item, ep: Episode): { icon: LucideIcon; color: string } {
  const actor = () => agentColor(ep.agents, it.actor)
  if (it.kind === 'action')
    return { icon: it.denied ? Lock : it.write ? Wrench : Search, color: it.denied ? 'var(--bad)' : actor() }
  const icon = it.kind === 'message' && it.title === 'Reply' ? Reply : (ICON[it.kind] ?? Flag)
  if (BY_ACTOR.has(it.kind)) return { icon, color: actor() }
  return { icon, color: it.kind === 'fault' ? 'var(--bad)' : it.kind === 'recovered' ? 'var(--ok)' : 'var(--dim)' }
}
