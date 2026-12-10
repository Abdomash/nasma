/**
 * Teams on the canvas, drawn as an org chart in each org's header: a tag per team agent, a thin line
 * from each up to its manager, and under each device the agent that operates it.
 */
import type { Episode } from '@/data/types'
import { orgVar } from '@/lib/orgs'
import { HALF, TILE } from './frame'
import { segD, type P, type Seg } from './geometry'
import { SvgIcon } from './icons'
import { clip, pickKey, shortName, STATE_WORD, TAG_H, tagWidth } from './pick'
import type { Scene } from './scene'
import { operator, pairKey, teamAgents, type Placement } from './team'

/**
 * The line from each team agent up to its manager (`lines`): quiet, in the org's colour, and brighter
 * while a message runs along it or when the agent at either end is selected.
 */
export function ReportLines({
  ep,
  lines,
  lit,
  selected,
}: {
  ep: Episode
  lines: Map<string, Seg>
  lit: Set<string>
  selected: string | null
}) {
  return (
    <g pointerEvents="none">
      {teamAgents(ep).map((a) => {
        const s = lines.get(a.id)
        if (!s) return null
        const on = lit.has(pairKey(a.id, a.manager!)) || selected === a.id || selected === a.manager
        return (
          <path
            key={a.id}
            d={segD(s)}
            fill="none"
            stroke={orgVar(a.org)}
            strokeOpacity={on ? 0.9 : 0.55}
            strokeWidth={on ? 1.5 : 1}
          />
        )
      })}
    </g>
  )
}

/** The tags of every team agent: a robot, its short name, and its state in words (acting also pulses). */
export function TeamTags({
  ep,
  P,
  scene,
  selected,
  onPick,
}: {
  ep: Episode
  P: Placement
  scene: Scene
  selected: string | null
  onPick(id: string): void
}) {
  return teamAgents(ep).map((a) => {
    const b = P.tags.get(a.id)
    if (!b) return null
    const state = scene.agentState.get(a.id) ?? 'idle'
    const color = orgVar(a.org)
    const w = tagWidth(a.id, STATE_WORD[state])
    return (
      <g
        key={a.id}
        // Centred where the widest state word would leave it, so it grows both ways as the state changes.
        transform={`translate(${b.cx - w / 2} ${b.y})`}
        data-pick={`agent:${a.id}`}
        data-a={a.id}
        className="mv"
        tabIndex={0}
        role="button"
        aria-label={`agent ${a.id}${state === 'idle' ? '' : `, ${STATE_WORD[state]}`}`}
        onKeyDown={pickKey(() => onPick(a.id))}
      >
        {state === 'acting' && (
          <rect x={-3} y={-3} width={w + 6} height={TAG_H + 6} rx={7} fill={color} className="pulse" />
        )}
        <rect
          className="chip"
          width={w}
          height={TAG_H}
          rx={5}
          fill="var(--panel)"
          stroke={selected === a.id ? 'var(--fg)' : state === 'idle' ? 'var(--edge)' : color}
          strokeWidth={selected === a.id || state === 'acting' ? 1.5 : 1}
        />
        <SvgIcon name="agent" x={4} y={3} size={12} color={color} width={2} />
        <text x={20} y={13.5} fontSize={12} fill="var(--fg)" fontWeight={600}>
          {shortName(a.id)}
        </text>
        {state !== 'idle' && (
          <text
            x={w - 6}
            y={13.5}
            textAnchor="end"
            fontSize={12}
            fill={state === 'acting' ? 'var(--fg)' : 'var(--dim)'}
          >
            {STATE_WORD[state]}
          </text>
        )}
        <title>{`${a.id}: ${state}`}</title>
      </g>
    )
  })
}

/** An owner's name under a device is cut to this many characters, so neighbours' names never meet. */
const OWNER_CHARS = 11

/**
 * Under each device of an org with a team, a robot and the short name of the agent that operates it.
 * The devices of the `selected` agent, in any org, get a ring in its org's colour, and their names stand out.
 */
export function OwnerMarks({ ep, pos, selected }: { ep: Episode; pos: Map<string, P>; selected: string | null }) {
  const teams = new Set(teamAgents(ep).map((a) => a.org))
  return ep.topology.devices.map((d) => {
    const p = pos.get(d.id)
    const a = p && operator(ep, d.id)
    if (!p || !a) return null
    const on = selected === a.id
    const named = teams.has(d.org)
    if (!on && !named) return null
    const name = clip(shortName(a.id), OWNER_CHARS)
    const w = 15 + name.length * 6.6
    return (
      <g key={d.id} pointerEvents="none">
        {on && (
          <rect
            x={p.x - HALF - 5}
            y={p.y - HALF - 5}
            width={TILE + 10}
            height={TILE + 10}
            rx={15}
            fill={orgVar(a.org)}
            fillOpacity={0.1}
            stroke={orgVar(a.org)}
            strokeWidth={1.5}
          />
        )}
        {named && (
          <g transform={`translate(${p.x - w / 2} ${p.y + HALF + 20})`}>
            <SvgIcon name="agent" x={0} y={1} size={12} color={orgVar(a.org)} width={2} />
            <text
              x={15}
              y={11}
              fontSize={12}
              fill={on ? 'var(--fg)' : 'var(--dim)'}
              className={on ? 'halo font-semibold' : 'halo'}
            >
              {name}
            </text>
          </g>
        )}
      </g>
    )
  })
}
