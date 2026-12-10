/**
 * The drawing layers of the replay canvas. Each takes world coordinates; the canvas owns the view.
 * The network's state is drawn first and solid (faults, broken traffic); agents are the second layer.
 * Every animated mark also has a static one, so a screenshot says the same as the moving canvas.
 */
import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import type { Device, Episode, Item } from '@/data/types'
import { agentColor, agentOrg, orgShape, orgVar, shapePath } from '@/lib/orgs'
import {
  along,
  arc,
  bez,
  facing,
  mid,
  onArc,
  reverse,
  seg,
  segD,
  segRoute,
  spot,
  unit,
  type Box,
  type P,
  type Seg,
} from './geometry'
import { SvgIcon } from './icons'
import { CARD, HALF, HEADER_H, TILE, type Frame } from './frame'
import { actionTitle } from './inspect'
import { CHIP_H, chipWidth, clip, pickKey, shortName, STATE_WORD } from './pick'
import { alertAgent, type AgentState, type Scene } from './scene'
import { placed, tileBox, toBox, type Placement } from './team'
import { wireWay, type Way } from './wires'

/** An org's marker in world coordinates: `size` wide, centred on x, y. */
export function OrgShape({ org, x, y, size }: { org: string | null; x: number; y: number; size: number }) {
  const shape = orgShape(org)
  const ring = shape === 'ring'
  return (
    <path
      d={shapePath(shape)}
      transform={`translate(${x - size / 2} ${y - size / 2}) scale(${size / 12})`}
      fill={ring ? 'none' : orgVar(org)}
      stroke={ring ? orgVar(org) : 'none'}
      strokeWidth={ring ? 1.5 : 0}
      vectorEffect="non-scaling-stroke"
      pointerEvents="none"
    />
  )
}

const Badge = ({
  x,
  y,
  r,
  fill,
  icon,
  size,
}: {
  x: number
  y: number
  r: number
  fill: string
  icon: string
  size: number
}) => (
  <g pointerEvents="none">
    <circle cx={x} cy={y} r={r + 2} fill="var(--bg)" />
    <circle cx={x} cy={y} r={r} fill={fill} />
    <SvgIcon name={icon} x={x - size / 2} y={y - size / 2} size={size} color="var(--on-hue)" width={2.4} />
  </g>
)

/** Each org's frame, under the links. */
export function OrgFrames({ F }: { F: Map<string, Frame> }) {
  return [...F].map(([org, f]) => <rect key={org} className="frame" x={f.x} y={f.y} width={f.w} height={f.h} rx={12} />)
}

/**
 * What handles each org's frame, over the links so one crossing it leaves it to be grabbed. Like a
 * window, its header moves it and its left, right and bottom edges resize it (bands `k` keeps 10 px
 * wide on screen); its inside pans the canvas.
 */
export function FrameHandles({ ep, F, k }: { ep: Episode; F: Map<string, Frame>; k: number }) {
  const e = 5 / k
  return [...F].map(([org, f]) => (
    <g key={org} className="org">
      {/* The frame's outline again, drawn stronger while a handle is hovered. */}
      <rect className="ring" x={f.x} y={f.y} width={f.w} height={f.h} rx={12} />
      <rect className="hd" data-o={org} x={f.x} y={f.y} width={f.w} height={HEADER_H} rx={12}>
        <title>{`Drag to move ${org}`}</title>
      </rect>
      {(
        [
          ['l', f.x - e, f.y + HEADER_H, 2 * e, f.h - HEADER_H - 2 * e],
          ['r', f.x + f.w - e, f.y + HEADER_H, 2 * e, f.h - HEADER_H - 2 * e],
          ['b', f.x + 2 * e, f.y + f.h - e, f.w - 4 * e, 2 * e],
          ['rb', f.x + f.w - 2 * e, f.y + f.h - 2 * e, 3 * e, 3 * e],
        ] as const
      ).map(([edge, x, y, w, h]) => (
        <rect key={edge} className={`rz rz-${edge}`} data-r={org} data-edge={edge} x={x} y={y} width={w} height={h} />
      ))}
      {/* With one agent over every org, nothing else names the box. */}
      {!ep.agents.some((a) => a.org === org) && (
        <g pointerEvents="none">
          <OrgShape org={org} x={f.x + 22} y={f.y + 28} size={11} />
          <text x={f.x + 34} y={f.y + 33} fontSize={14} fill="var(--fg)" fontWeight={600} className="halo">
            {org}
          </text>
        </g>
      )}
    </g>
  ))
}

export function DeviceTiles({
  ep,
  pos,
  scene,
  selected,
  onPick,
}: {
  ep: Episode
  pos: Map<string, P>
  scene: Scene
  selected: string | null
  onPick(id: string): void
}) {
  return ep.topology.devices.map((d) => {
    const p = pos.get(d.id)
    if (!p) return null
    const c = orgVar(d.org)
    const acting = scene.actions.some((a) => a.node === d.id)
    const fault = scene.faultNodes.has(d.id)
    const alerting = scene.alerting.has(d.id)
    const fresh = scene.freshAlerts.has(d.id)
    const outline = fault ? 'var(--bad)' : alerting ? 'var(--warn)' : acting ? c : null
    const x = p.x - HALF
    const y = p.y - HALF
    return (
      <g
        key={d.id}
        data-pick={`device:${d.id}`}
        data-n={d.id}
        className="mv"
        tabIndex={0}
        role="button"
        aria-label={`${d.id}, ${d.kind}${fault ? ', fault here' : ''}${alerting ? ', alerting' : ''}`}
        onKeyDown={pickKey(() => onPick(d.id))}
      >
        {selected === d.id && (
          <rect
            x={x - 5}
            y={y - 5}
            width={TILE + 10}
            height={TILE + 10}
            rx={15}
            fill="none"
            stroke="var(--fg)"
            strokeWidth={2}
          />
        )}
        {acting && (
          <rect
            x={x - 5}
            y={y - 5}
            width={TILE + 10}
            height={TILE + 10}
            rx={15}
            fill="none"
            stroke={c}
            strokeWidth={1.5}
            className="pulse"
          />
        )}
        {/* A monitor that alerts shakes once and its ring pops; the bell and the outline stay. */}
        {fresh && (
          <rect
            x={x - 5}
            y={y - 5}
            width={TILE + 10}
            height={TILE + 10}
            rx={15}
            fill="none"
            stroke="var(--warn)"
            strokeWidth={2}
            className="pop"
          />
        )}
        <g className={fresh ? 'shake' : undefined}>
          <rect
            className="tile"
            x={x}
            y={y}
            width={TILE}
            height={TILE}
            rx={10}
            style={outline ? { stroke: outline, strokeWidth: fault || alerting ? 2 : 1.5 } : undefined}
          >
            <title>{`${d.id}${d.ip ? ` · ${d.ip}` : ''}\n${d.label}`}</title>
          </rect>
          <SvgIcon
            name={d.kind}
            x={p.x - 9}
            y={p.y - 9}
            size={18}
            color={alerting ? 'var(--warn)' : acting ? c : 'var(--dim)'}
          />
          {d.org && <OrgShape org={d.org} x={x + TILE - 8} y={y + 8} size={7} />}
        </g>
        <text className="nlabel" x={p.x} y={y + TILE + 14} textAnchor="middle" pointerEvents="none">
          {d.id}
        </text>
        {fault && <Badge x={x + TILE} y={y} r={8} fill="var(--bad)" icon="alert" size={13} />}
        {/* Bottom-right, clear of the org marker (top-right), the fault badge and the wrench. */}
        {alerting && <Badge x={x + TILE} y={y + TILE} r={8} fill="var(--warn)" icon="bell" size={11} />}
        {scene.changed.has(d.id) && <Badge x={x} y={y} r={8} fill={c} icon="wrench" size={10} />}
      </g>
    )
  })
}

/** Zoomed out: devices without an org stay tiles, each org becomes one card with its agent. */
export function CollapsedLayer({
  ep,
  pos,
  F,
  scene,
  cardS,
  looseS,
  orgOf,
}: {
  ep: Episode
  pos: Map<string, P>
  F: Map<string, Frame>
  scene: Scene
  cardS: number
  looseS: number
  /** Each device's org on this view: org-less devices folded into a card have that card's. */
  orgOf: Map<string, string | null>
}) {
  const loose = ep.topology.devices.filter((d) => !orgOf.get(d.id))
  return (
    <g>
      {loose.map((d) => {
        const p = pos.get(d.id)
        if (!p) return null
        return (
          <g
            key={d.id}
            transform={`translate(${p.x} ${p.y}) scale(${looseS})`}
            data-pick={`device:${d.id}`}
            data-n={d.id}
            className="mv"
          >
            <rect className="tile" x={-HALF} y={-HALF} width={TILE} height={TILE} rx={10} />
            <SvgIcon name={d.kind} x={-9} y={-9} size={18} color="var(--dim)" />
            <text className="nlabel" y={HALF + 14} textAnchor="middle">
              {d.id}
            </text>
          </g>
        )
      })}
      {[...F].map(([org, f]) => (
        <OrgCard key={org} ep={ep} org={org} f={f} scene={scene} scale={cardS} orgOf={orgOf} />
      ))}
    </g>
  )
}

function OrgCard({
  ep,
  org,
  f,
  scene,
  scale,
  orgOf,
}: {
  ep: Episode
  org: string
  f: Frame
  scene: Scene
  scale: number
  orgOf: Map<string, string | null>
}) {
  // With the devices folded into it, so a fault or change on one of them still shows on the card.
  const devs: Device[] = ep.topology.devices.filter((d) => orgOf.get(d.id) === org)
  const team = ep.agents.filter((a) => a.org === org)
  const agent = team.find((a) => !a.manager) // the org's own: the card stands for its whole team
  const state = agent ? (scene.agentState.get(agent.id) ?? 'idle') : 'idle'
  const c = orgVar(org)
  const acting = state === 'acting'
  const fault = devs.some((d) => scene.faultNodes.has(d.id))
  // As many icons as fit, the last place given to how many more there are.
  const n = devs.length > 7 ? 6 : 7
  return (
    <g
      transform={`translate(${f.cx} ${f.cy}) scale(${scale})`}
      data-pick={agent ? `agent:${agent.id}` : undefined}
      data-o={org}
      className="mv"
    >
      <title>{`Drag to move ${org}`}</title>
      {acting && (
        <rect
          x={-121}
          y={-71}
          width={242}
          height={142}
          rx={12}
          fill="none"
          stroke={c}
          strokeWidth={4}
          className="pulse"
        />
      )}
      <rect
        x={-115}
        y={-65}
        width={CARD.w}
        height={CARD.h}
        rx={12}
        className="tile"
        style={acting ? { stroke: c, strokeWidth: 3 } : undefined}
      />
      <OrgShape org={org} x={-82} y={-26} size={36} />
      {agent && <SvgIcon name="agent" x={-58} y={-42} size={30} color={c} width={2} />}
      <text x={agent ? -20 : -52} y={-16} fontSize={20} fontWeight={600} fill="var(--fg)">
        {clip(org, agent ? 10 : 13)}
      </text>
      {team.length > 1 && (
        <text x={-20} y={8} fontSize={16} fill="var(--dim)">
          {team.length} agents
        </text>
      )}
      {devs.slice(0, n).map((d, i) => (
        <SvgIcon key={d.id} name={d.kind} x={-96 + i * 27} y={22} size={20} color="var(--dim)" />
      ))}
      {devs.length > n && (
        <text x={-96 + n * 27} y={38} fontSize={16} fill="var(--dim)">
          +{devs.length - n}
        </text>
      )}
      {fault && <Badge x={110} y={-60} r={16} fill="var(--bad)" icon="alert" size={22} />}
      {devs.some((d) => scene.alerting.has(d.id)) && (
        <Badge x={fault ? 70 : 110} y={-60} r={16} fill="var(--warn)" icon="bell" size={20} />
      )}
      {devs.some((d) => scene.changed.has(d.id)) && <Badge x={-110} y={-60} r={16} fill={c} icon="wrench" size={18} />}
    </g>
  )
}

/** "70% loss" on a degraded link, lifted off the line. */
export function DegradedLabels({
  links,
  scale,
}: {
  links: { id: string; s: Seg; deg: string | null }[]
  scale: number
}) {
  return links
    .filter((l) => l.deg)
    .map((l) => {
      const m = mid(l.s)
      const w = l.deg!.length * 7 + 32
      return (
        <g key={l.id} transform={`translate(${m.x} ${m.y - 24 * scale}) scale(${scale})`} pointerEvents="none">
          <rect x={-w / 2} y={-12} width={w} height={24} rx={6} fill="var(--panel)" stroke="var(--warn)" />
          <SvgIcon name="wave" x={-w / 2 + 8} y={-6} size={12} color="var(--warn)" width={2.2} />
          <text x={-w / 2 + 24} y={4} fontSize={12} fill="var(--warn)" fontWeight={600}>
            {l.deg}
          </text>
        </g>
      )
    })
}

/** An agent: its org's marker, a robot, its name, and its state in words (acting also pulses). */
export function AgentChip({
  ep,
  id,
  box: b,
  state,
  selected,
  onPick,
}: {
  ep: Episode
  id: string
  box: Frame
  state: AgentState
  selected: boolean
  onPick(): void
}) {
  const name = shortName(id)
  const w = chipWidth(name)
  const color = agentColor(ep.agents, id)
  return (
    <g
      transform={`translate(${b.x} ${b.y})`}
      data-pick={`agent:${id}`}
      data-a={id}
      className="mv"
      tabIndex={0}
      role="button"
      aria-label={`agent ${id}${state === 'idle' ? '' : `, ${STATE_WORD[state]}`}`}
      onKeyDown={pickKey(onPick)}
    >
      {state === 'acting' && (
        <rect x={-3} y={-3} width={w + 6} height={CHIP_H + 6} rx={9} fill={color} className="pulse" />
      )}
      <rect
        className="chip"
        width={w}
        height={CHIP_H}
        rx={7}
        fill="var(--panel)"
        stroke={selected ? 'var(--fg)' : state === 'idle' ? 'var(--edge)' : color}
        strokeWidth={selected || state === 'acting' ? 1.5 : 1}
      />
      <OrgShape org={agentOrg(ep.agents, id)} x={12} y={14} size={8} />
      <SvgIcon name="agent" x={20} y={6} size={16} color={color} width={2} />
      <text x={41} y={19} fontSize={14} fill="var(--fg)" fontWeight={600}>
        {name}
      </text>
      {state !== 'idle' && (
        <text x={w - 9} y={18.5} textAnchor="end" fontSize={12} fill={state === 'acting' ? 'var(--fg)' : 'var(--dim)'}>
          {STATE_WORD[state]}
        </text>
      )}
      <title>{`${id}: ${state}`}</title>
    </g>
  )
}

/** Where failing transactions stop: a cross in a ring, which also ripples while it lasts. */
export function FailMarks({ marks, scale }: { marks: P[]; scale: number }) {
  return marks.map((m, i) => (
    <g key={i} transform={`translate(${m.x} ${m.y}) scale(${scale})`} pointerEvents="none">
      <circle className="ripple" r={11} fill="none" stroke="var(--bad)" strokeWidth={2} />
      <circle r={10} fill="var(--panel)" stroke="var(--bad)" strokeWidth={2} />
      <path d="M-3.5 -3.5l7 7m0-7l-7 7" stroke="var(--bad)" strokeWidth={2.5} strokeLinecap="round" />
    </g>
  ))
}

/** An arrowhead with its tip at `p`, pointing along the unit vector `u`, `s` times the usual size. */
const tipD = (p: P, u: P, s = 1) => {
  const [l, h] = [7 * s, 4.5 * s]
  return `M${p.x} ${p.y}L${p.x - l * u.x + h * u.y} ${p.y - l * u.y - h * u.x}L${p.x - l * u.x - h * u.y} ${p.y - l * u.y + h * u.x}z`
}

/** A wire along its way, with its badge. */
function Wire({
  way: { w, n, t },
  color,
  width = 1.5,
  s = 1,
  badge,
}: {
  way: Way
  color: string
  width?: number
  /** The size of its ends, as a multiple of the usual. */
  s?: number
  badge?: (m: P) => ReactNode
}) {
  return (
    <g pointerEvents="none">
      <path d={segD(w)} fill="none" stroke={color} strokeWidth={width} className="flow" />
      <circle cx={w.p0.x} cy={w.p0.y} r={3 * s} fill={color} />
      <path d={tipD(w.p1, { x: -n.x, y: -n.y }, s)} fill={color} />
      {badge?.(bez(w, t))}
    </g>
  )
}

/** The wire of each action (see `actionWays`), in its agent's colour, or red with a lock when denied. */
export function ActionWires({ ep, wires }: { ep: Episode; wires: { item: Item; way: Way }[] }) {
  return wires.map(({ item: a, way }) => (
    <Wire
      key={a.key}
      way={way}
      color={a.denied ? 'var(--bad)' : agentColor(ep.agents, a.actor)}
      badge={(m) => a.denied && <SvgIcon name="lock" x={m.x - 8} y={m.y - 8} size={16} color="var(--bad)" />}
    />
  ))
}

/**
 * What woke an agent: an arrow from where the work came from (the monitor of a delivered alert, the
 * customer of a ticket) into the agent, with a bell or a ticket on it, and the agent's chip
 * outlined. It leaves the source's side facing the agent and lands on the agent's
 * side facing it, left of where action wires leave. Zoomed out (`k` under 1), it keeps its size on
 * screen, so the network fitted to a small canvas still shows it plainly.
 */
export function WakeWires({
  ep,
  wakes,
  pos,
  agentBox,
  avoid,
  k,
}: {
  ep: Episode
  wakes: Scene['wakes']
  pos: Map<string, P>
  agentBox(agent: string): Box | null
  avoid: Box[]
  k: number
}) {
  const s = Math.max(1, 1 / k)
  return wakes.map(({ from, item }) => {
    const agent = alertAgent(ep, item)
    const to = agent ? agentBox(agent) : null
    const n = pos.get(from)
    if (!agent || !to || !n) return null
    const alert = item.kind === 'alert'
    const color = alert ? 'var(--warn)' : 'var(--fg)'
    return (
      <g key={`${from}-${item.key}`} pointerEvents="none">
        <rect
          x={to.x - to.hx - 3 * s}
          y={to.y - to.hy - 3 * s}
          width={2 * to.hx + 6 * s}
          height={2 * to.hy + 6 * s}
          rx={8}
          fill="none"
          stroke={color}
          strokeWidth={2 * s}
        />
        <Wire
          way={wireWay(tileBox(n), to, 0.5, 0.3, avoid)}
          color={color}
          width={2.5 * s}
          s={s}
          badge={(m) => (
            <g transform={`translate(${m.x} ${m.y}) scale(${s})`}>
              <Badge x={0} y={0} r={10} fill={color} icon={alert ? 'bell' : 'ticket'} size={13} />
            </g>
          )}
        />
      </g>
    )
  })
}

/**
 * The action in focus, in a few plain words (the events column has the rest), beside its device:
 * under it, or else above or beside it, slid along wherever it covers the least of the devices and
 * lines around it and of the agents (`marks`, which count four times as much), and as near the device
 * as that allows. It is drawn over them.
 */
export function FocusCard({
  ep,
  item,
  at,
  around,
  marks,
  teams,
}: {
  ep: Episode
  item: Item
  at: P
  around: Box[]
  marks: Box[]
  /** Whether each device has its operator's name under its own, which the card keeps clear of too. */
  teams: boolean
}) {
  const { title, status } = actionTitle(item)
  const label = status ? `${title} · ${status}` : title
  // As wide as its title, measured once drawn (before it is painted), from a guess at first.
  const text = useRef<SVGTextElement>(null)
  const [tw, setTw] = useState(label.length * 6.2)
  useLayoutEffect(() => setTw(text.current?.getComputedTextLength?.() || label.length * 6.2), [label])
  const w = tw + 38
  const h = 28
  const area = (x: number, y: number, bs: Box[]) =>
    bs.reduce(
      (s, b) =>
        s +
        Math.max(0, Math.min(x + w, b.x + b.hx) - Math.max(x, b.x - b.hx)) *
          Math.max(0, Math.min(y + h, b.y + b.hy) - Math.max(y, b.y - b.hy)),
      0,
    )
  // Its own device and name (and its operator's) are never covered.
  const own = [
    teams
      ? { x: at.x, y: at.y + 14, hx: HALF + 12, hy: HALF + 24 }
      : { x: at.x, y: at.y + 8, hx: HALF + 12, hy: HALF + 18 },
  ]
  const under = own[0].y + own[0].hy
  const cost = ([x, y]: number[]) =>
    area(x, y, around) +
    4 * area(x, y, marks) +
    100 * area(x, y, own) +
    4 * Math.hypot(x + w / 2 - at.x, y + h / 2 - at.y)
  const spots: number[][] = []
  for (const y of [under, at.y - HALF - 12 - h, at.y - h / 2])
    for (let x = at.x - w - HALF - 60; x <= at.x + HALF + 60; x += 8) spots.push([x, y])
  const [x, y] = spots.reduce((best, c) => (cost(c) < cost(best) ? c : best))
  return (
    <g pointerEvents="none" transform={`translate(${x} ${y})`}>
      <rect width={w} height={h} rx={7} fill="var(--panel)" stroke="var(--edge)" />
      <circle cx={15} cy={14} r={8} fill={agentColor(ep.agents, item.actor)} />
      <SvgIcon name={item.write ? 'wrench' : 'search'} x={10} y={9} size={10} color="var(--on-hue)" width={2.4} />
      <text ref={text} x={30} y={18} fontSize={12} fill="var(--fg)">
        {title}
        {status && (
          <>
            <tspan fill="var(--dim)"> · </tspan>
            <tspan fill="var(--bad)" fontWeight={600}>
              {status}
            </tspan>
          </>
        )}
      </text>
    </g>
  )
}

const ENVELOPE = 8

/**
 * An envelope `r` in radius, with how many when several lie together, in a bubble `s` times its size
 * zoomed in, so zoomed out it stays as small on screen as there.
 */
function Envelope({ at, color, n, r, s }: { at: P; color: string; n: number; r: number; s: number }) {
  return (
    <g transform={`translate(${at.x} ${at.y})`}>
      <g transform={`scale(${r / ENVELOPE})`}>
        <circle r={ENVELOPE} fill={color} stroke="var(--bg)" strokeWidth={1.5} />
        <SvgIcon name="mail" x={-5} y={-5} size={10} color="var(--on-hue)" width={2} />
      </g>
      {n > 1 && (
        <g transform={`translate(${r + 8 * s} 0) scale(${s})`}>
          <circle r={7.5} fill="var(--panel)" stroke={color} />
          <text y={4} textAnchor="middle" fontSize={12} fontWeight={600} fill="var(--fg)">
            {n}
          </text>
        </g>
      )}
    </g>
  )
}

/** A quadratic arc as the cubic curve it is, to place things along it like any other line. */
const arcSeg = (a: P, b: P, bend: number): Seg => {
  const c = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 - bend }
  return {
    p0: a,
    c1: { x: a.x + (2 / 3) * (c.x - a.x), y: a.y + (2 / 3) * (c.y - a.y) },
    c2: { x: b.x + (2 / 3) * (c.x - b.x), y: b.y + (2 / 3) * (c.y - b.y) },
    p1: b,
  }
}

/**
 * Messages in flight between agents, an envelope moving from sender to receiver, and an arrowhead on
 * the receiver. Between an agent and its manager it runs along their reporting line (`lines`); between
 * other agents of a team, along a dashed curve between their boxes; otherwise along a dashed arc out of
 * the sides of the agents' boxes that face each other. Envelopes keep off the boxes at both ends, so
 * neither name hides; ones that would touch are drawn as one, with the count, and ones crossing on the
 * same line keep to their own side of it.
 */
export function Messages({
  ep,
  messages,
  anchor,
  P,
  lines,
  scale,
}: {
  ep: Episode
  messages: Scene['messages']
  /** Where a message meets an agent zoomed out, on its org's card. */
  anchor(agent: string): P | null
  /** Where the agents are, when they are drawn (not zoomed out to cards). */
  P: Placement | null
  /** Each team agent's reporting line up to its manager. */
  lines: Map<string, Seg>
  scale: number
}) {
  const ways = new Set(messages.map((m) => `${m.item.actor}>${m.item.peer}`))
  const agent = (id?: string | null) => ep.agents.find((a) => a.id === id)
  const drawn: ReactNode[] = []
  const envelopes: { at: P; color: string; n: number; r: number }[] = []
  for (const { item, f } of messages) {
    const c = agentColor(ep.agents, item.actor)
    const ease = Math.min(1, f < 0.5 ? 2 * f * f : 1 - (-2 * f + 2) ** 2 / 2)
    const A = P && item.actor ? placed(P, item.actor) : undefined
    const B = P && item.peer ? placed(P, item.peer) : undefined
    let at: P
    let r = ENVELOPE
    if (A && B) {
      const a = toBox(A)
      const b = toBox(B)
      const down = agent(item.peer)?.manager === item.actor ? lines.get(item.peer!) : undefined
      const up = agent(item.actor)?.manager === item.peer ? lines.get(item.actor!) : undefined
      const team = agent(item.actor)?.manager || agent(item.peer)?.manager
      const s = down
        ? down
        : up
          ? reverse(up)
          : team
            ? seg(a, b)
            : arcSeg(facing(a, b).e, facing(b, a).e, Math.max(80, Math.abs(a.x - b.x) * 0.22))
      const route = segRoute(s)
      // To its own right when another comes the other way, unless the line is too short for that.
      const two = ways.has(`${item.peer}>${item.actor}`)
      const clear = [ENVELOPE + 6, ENVELOPE + 10] as const
      at =
        spot(route, a, b, ease, two ? ENVELOPE + 1 : 0, clear) ?? spot(route, a, b, ease, 0, clear) ?? along(route, 0.5)
      drawn.push(
        <g key={item.key}>
          {!down && !up && <path d={route.d} fill="none" stroke={c} strokeWidth={1.25} strokeDasharray="4 4" />}
          <path d={tipD(s.p1, unit({ x: s.p1.x - s.c2.x, y: s.p1.y - s.c2.y }))} fill={c} />
        </g>,
      )
    } else {
      const a = item.actor ? anchor(item.actor) : null
      const b = item.peer ? anchor(item.peer) : null
      // Between two agents of one org's card: its pulse already says the org is busy.
      if (!a || !b || Math.hypot(a.x - b.x, a.y - b.y) < 1) continue
      const pa = { x: a.x, y: a.y - 14 * scale }
      const pb = { x: b.x, y: b.y - 14 * scale }
      const bend = Math.max(80 * scale, Math.abs(pa.x - pb.x) * 0.22)
      at = onArc(pa, pb, bend, 0.06 + 0.88 * ease) // off the cards at either end
      r = 11 * scale
      drawn.push(
        <path
          key={item.key}
          d={arc(pa, pb, bend)}
          fill="none"
          stroke={c}
          strokeWidth={1.25}
          strokeDasharray="4 5"
          vectorEffect="non-scaling-stroke"
        />,
      )
    }
    const near = envelopes.find((e) => Math.hypot(e.at.x - at.x, e.at.y - at.y) < (e.r + r) * 1.1)
    if (near) near.n++
    else envelopes.push({ at, color: c, n: 1, r })
  }
  return (
    <g pointerEvents="none">
      {drawn}
      {envelopes.map((e, i) => (
        <Envelope key={i} {...e} s={scale} />
      ))}
    </g>
  )
}
