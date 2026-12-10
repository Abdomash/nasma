import type { ReactNode } from 'react'
import { OrgName } from '@/components/OrgMark'
import type { Episode } from '@/data/types'
import { cn } from '@/lib/utils'
import { DEVICE_LABEL } from './icon-paths'
import { SvgIcon } from './icons'
import { hasTeams } from './team'

const Row = ({ g, children }: { g: ReactNode; children: ReactNode }) => (
  <div className="flex items-center gap-2 whitespace-nowrap">
    <svg width={24} height={16} viewBox="0 0 24 16" className="flex-none overflow-visible" aria-hidden>
      {g}
    </svg>
    {children}
  </div>
)

/** One line per group: its name, then its keys, wrapping when the canvas is narrow. */
const Group = ({ title, children }: { title: string; children: ReactNode }) => (
  <div className="contents">
    <h3 className="m-0 py-0.5 text-xs leading-5 font-semibold text-dim">{title}</h3>
    <div className="flex flex-wrap gap-x-4 gap-y-1">{children}</div>
  </div>
)

/**
 * The key to the canvas, in its corner at full text size and on by default, so it is in every
 * screenshot: the network's state first, then the orgs, the agents and the devices.
 */
export function Legend({ ep, className }: { ep: Episode; className?: string }) {
  const kinds = [...new Set(ep.topology.devices.map((d) => d.kind))]
  const native = ep.agents.some((a) => !a.org)
  const teams = hasTeams(ep)
  return (
    <div
      className={cn(
        'pointer-events-auto grid grid-cols-[auto_1fr] items-start gap-x-4 gap-y-1 overflow-x-auto rounded-xl border border-line bg-panel px-4 py-3',
        className,
      )}
      aria-label="Legend"
    >
      <Group title="Network">
        <Row g={<path d="M0 8h24" stroke="var(--edge)" strokeWidth={1} />}>link</Row>
        <Row
          g={
            <>
              <path d="M0 8h24" stroke="var(--bad)" strokeWidth={2} />
              <circle cx={12} cy={8} r={6} fill="var(--panel)" stroke="var(--bad)" strokeWidth={1.5} />
              <path d="M9.5 5.5l5 5m0-5l-5 5" stroke="var(--bad)" strokeWidth={2} strokeLinecap="round" />
            </>
          }
        >
          traffic failing, stops at ✕
        </Row>
        <Row g={<path d="M0 8h24" stroke="var(--warn)" strokeWidth={2} strokeDasharray="6 3" />}>degraded link</Row>
        <Row
          g={
            <>
              <circle cx={12} cy={8} r={7} fill="var(--bad)" />
              <SvgIcon name="alert" x={5} y={1} size={14} color="var(--on-hue)" width={2.6} />
            </>
          }
        >
          fault on a device
        </Row>
        {kinds.includes('monitor') && (
          <Row
            g={
              <>
                <circle cx={12} cy={8} r={7} fill="var(--warn)" />
                <SvgIcon name="bell" x={6.5} y={2.5} size={11} color="var(--on-hue)" width={2.4} />
              </>
            }
          >
            monitor alerting
          </Row>
        )}
      </Group>
      <Group title={native ? 'Orgs, one agent for all' : teams ? 'Orgs' : 'Orgs and agents'}>
        {ep.topology.orgs.map((o) => (
          <OrgName key={o} org={o} className="h-5" />
        ))}
      </Group>
      <Group title="Agents">
        <Row g={<SvgIcon name="agent" x={4} y={0} size={16} color="var(--dim)" width={2} />}>agent</Row>
        <Row
          g={
            <>
              <path d="M0 8h18" stroke="var(--warn)" strokeWidth={2.5} />
              <path d="M24 8l-7 -4.5v9z" fill="var(--warn)" />
              <circle cx={9} cy={8} r={6} fill="var(--warn)" />
              <SvgIcon name="bell" x={4.5} y={3.5} size={9} color="var(--on-hue)" width={2.4} />
            </>
          }
        >
          an alert or a ticket wakes it
        </Row>
        <Row
          g={
            <>
              <path d="M2 2C2 10 22 4 22 12" fill="none" stroke="var(--dim)" strokeWidth={1.5} strokeDasharray="4 3" />
              <path d="M18 11h8l-4 5z" fill="var(--dim)" />
            </>
          }
        >
          acts on a device
        </Row>
        <Row
          g={
            <>
              <circle cx={12} cy={8} r={7} fill="var(--dim)" />
              <SvgIcon name="wrench" x={7} y={3} size={10} color="var(--on-hue)" width={2.4} />
            </>
          }
        >
          device it changed
        </Row>
        <Row
          g={
            <>
              <path d="M0 14Q12 -4 24 14" fill="none" stroke="var(--dim)" strokeWidth={1.5} strokeDasharray="3 3" />
              <circle cx={12} cy={5} r={5} fill="var(--dim)" />
            </>
          }
        >
          message between agents
        </Row>
        {teams && (
          <>
            <Row g={<path d="M12 1V7M12 7C12 11 4 9 4 15M12 7C12 11 20 9 20 15" fill="none" stroke="var(--dim)" />}>
              reports to
            </Row>
            <Row
              g={
                <>
                  <rect x={7} y={0} width={10} height={8} rx={2} fill="var(--panel)" stroke="var(--edge)" />
                  <SvgIcon name="agent" x={8} y={9} size={8} color="var(--dim)" width={2} />
                </>
              }
            >
              under a device: the agent that runs it
            </Row>
          </>
        )}
      </Group>
      <Group title="Devices">
        {kinds.map((k) => (
          <Row
            key={k}
            g={
              <>
                <rect x={4} y={0} width={16} height={16} rx={4} fill="var(--panel)" stroke="var(--edge)" />
                <SvgIcon name={k} x={7} y={3} size={10} color="var(--dim)" width={2.2} />
              </>
            }
          >
            {DEVICE_LABEL[k]}
          </Row>
        ))}
      </Group>
    </div>
  )
}
