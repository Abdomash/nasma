import { useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState, type Ref } from 'react'
import type { Episode, Item } from '@/data/types'
import { cn } from '@/lib/utils'
import { along, bez, mid, route, seg, segD, tail, type Box, type P, type Seg } from './geometry'
import { CARD, COLLAPSE_AT, FIT_EDGE, fitZoom, HALF, viewOrgs } from './frame'
import {
  ActionWires,
  AgentChip,
  CollapsedLayer,
  DegradedLabels,
  DeviceTiles,
  FailMarks,
  FocusCard,
  FrameHandles,
  Messages,
  OrgFrames,
  WakeWires,
} from './layers'
import type { Selection } from './inspect'
import { pickKey, STATE_WORD, tagWidth } from './pick'
import { dragged, placement, type Edge, type Target } from './arrange'
import { figureSvg } from './export'
import type { Layout } from './layout'
import { AgentCard, DeviceCard, Floating } from './Inspector'
import { reportLines } from './chart'
import { LinkCard } from './LinkCard'
import { firstBreak, lastSample, path, type Scene } from './scene'
import { agentMarks, hasTeams, obstacles, operator, pairKey, placed, tileArea, toBox } from './team'
import { OwnerMarks, ReportLines, TeamTags } from './team-layers'
import { actionWays } from './wires'
import { easeOut, reducedMotion, TWEEN_MS, tweenView, wheelZoom, zoomAbout, type View } from './zoom'

type Size = { w: number; h: number }
export type Corners = { top: Size; bottom: Size; topRight: Size; bottomRight: Size }
type Rect = { x0: number; y0: number; x1: number; y1: number }
const overlap = (a: Rect, b: Rect) => a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1

export interface CanvasHandle {
  /** Fit the network to the view; it eases there unless `animate` is false. */
  fit(animate?: boolean): void
  /** Fit the network once the canvas has taken its next size, as on entering or leaving full screen. */
  refit(): void
  /** Zoom about the centre by a factor. */
  zoom(f: number): void
  /** The canvas as it is now, as a standalone SVG file. */
  figure(): string | null
}

interface Props {
  ep: Episode
  layout: Layout
  /** Told the layout as the user drags; `done` when the drag ends, to remember it. */
  setLayout(l: Layout, done: boolean): void
  scene: Scene
  now: number
  /** How long short-lived visuals last, in episode seconds. */
  win: number
  focus: Item | null
  sel: Selection | null
  setSel(s: Selection | null): void
  /** Jump to an event (from a card's recent list). */
  onEvent(i: Item): void
  /** What sits in each corner of the canvas: fitting keeps the network clear of it. */
  corners: Corners
  /** Told the zoom level as it changes, for the zoom readout in the timeline bar. */
  onZoom?(k: number): void
  ref?: Ref<CanvasHandle>
}

interface DrawnLink {
  id: string
  d: string
  s: Seg
  bad: boolean
  width: number
  deg: string | null
}

type Drag =
  | { mode: 'pan'; p: P; tx: number; ty: number; id: number }
  /** Moving a device, an org or an agent, or resizing a frame: `to` is the layout after dragging by dx, dy (world units). */
  | {
      mode: 'edit'
      p: P
      to(dx: number, dy: number): Layout
      from: Layout
      last: Layout | null
      sel: Selection | null
      cursor: string
    }
  | { mode: 'pick'; p: P; sel: Selection }

export function Canvas({
  ep,
  layout,
  setLayout,
  scene,
  now,
  win,
  focus,
  sel,
  setSel,
  onEvent,
  corners,
  onZoom,
  ref,
}: Props) {
  const svgRef = useRef<SVGSVGElement>(null)
  const [size, setSize] = useState({ w: 0, h: 0 })
  const [view, setView] = useState<View>({ k: 1, tx: 0, ty: 0 })
  /** The cursor while dragging, whatever is under the pointer. */
  const [dragCursor, setDragCursor] = useState<string | null>(null)
  const fitted = useRef(false)
  const { k, tx, ty } = view
  const collapsed = k < COLLAPSE_AT
  /** Collapsed things keep a constant size on screen. */
  const screen = collapsed ? 1 / k : 1

  const pos = layout.devices
  /** A run with teams is drawn as an org chart in each org's header, each device naming its operator. */
  const teams = hasTeams(ep)
  /** Where the orgs' frames and the agents go, with what the user moved and resized. */
  const P = useMemo(() => placement(ep, layout), [ep, layout])
  const F = P.F
  /** Each team agent's reporting line up to its manager. */
  const lines = useMemo(() => (collapsed ? new Map<string, Seg>() : reportLines(ep, P)), [ep, P, collapsed])
  const orgOf = useMemo(() => viewOrgs(ep.topology), [ep])
  /** Each workload's paths, one to each server it reaches. */
  const paths = useMemo(
    () => new Map(ep.workloads.map((w) => [w.name, w.servers.map((s) => path(ep, w.client, s))])),
    [ep],
  )
  const cardS = useMemo(() => {
    const cap = Math.min(...[...F.values()].map((f) => Math.min((f.w + 260) / CARD.w, (f.h + 70) / CARD.h))) * 0.92
    return Math.min(0.62 / k, Number.isFinite(cap) ? cap : 1)
  }, [F, k])
  const looseS = Math.min(3.2, 0.9 / k)

  /** The box a device occupies on screen: itself, or its org's card when collapsed. */
  const box = useCallback(
    (id: string): Box & { org?: string } => {
      const p = pos.get(id) ?? { x: 0, y: 0 }
      const org = orgOf.get(id)
      if (!collapsed) return { ...p, hx: HALF, hy: HALF }
      const f = org ? F.get(org) : undefined
      if (org && f) return { x: f.cx, y: f.cy, hx: (CARD.w / 2) * cardS, hy: (CARD.h / 2) * cardS, org }
      return { ...p, hx: HALF * looseS, hy: HALF * looseS }
    },
    [pos, orgOf, collapsed, F, cardS, looseS],
  )

  /** Where messages between orgs meet an agent: by the robot on its chip, or on its org's card when zoomed out. */
  const anchor = useCallback(
    (agent: string): P | null => {
      const b = placed(P, agent)
      const chip = b ? { x: b.x + Math.min(46, b.w / 2), y: b.cy } : null
      if (!collapsed) return chip
      const a = ep.agents.find((x) => x.id === agent)
      const org = a?.org ?? (ep.topology.orgs.includes(agent) ? agent : null)
      const f = org ? F.get(org) : undefined
      // An agent over every org keeps its place above them.
      return f ? { x: f.cx - 78 * cardS, y: f.cy - 22 * cardS } : chip
    },
    [ep, F, collapsed, cardS, P],
  )
  /** The chip or tag an agent is drawn as, where wires meet it; null when collapsed. */
  const agentBox = useCallback(
    (agent: string): Box | null => {
      if (collapsed) return null
      const chip = P.chips.get(agent)
      if (chip) return toBox(chip)
      const tag = P.tags.get(agent)
      // A tag is as wide as its state word makes it, centred where it sits.
      const tw = tagWidth(agent, STATE_WORD[scene.agentState.get(agent) ?? 'idle'])
      return tag ? { x: tag.cx, y: tag.cy, hx: tw / 2, hy: tag.h / 2 } : null
    },
    [collapsed, P, scene],
  )

  // ---- size and fit ----
  useEffect(() => {
    const el = svgRef.current!
    const ro = new ResizeObserver(() => setSize({ w: el.clientWidth, h: el.clientHeight }))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  // ---- moving the view: a step (a wheel notch, a key, a button, a fit) eases there; a drag or pinch follows at once ----
  const shown = useRef(view)
  useEffect(() => {
    shown.current = view
  })
  const tween = useRef<{ raf: number; to: View | null }>({ raf: 0, to: null })
  const stop = useCallback(() => {
    cancelAnimationFrame(tween.current.raf)
    tween.current.to = null
  }, [])
  const moveTo = useCallback(
    (next: (v: View) => View, animate: boolean) => {
      // Steps taken while one is still easing add up, from where it was going.
      const pending = tween.current.to
      stop()
      if (!animate || reducedMotion()) return setView((v) => next(pending ?? v))
      const to = next(pending ?? shown.current)
      const from = shown.current
      const t0 = performance.now()
      tween.current.to = to
      const tick = (t: number) => {
        const f = Math.min(1, (t - t0) / TWEEN_MS)
        setView(tweenView(from, to, easeOut(f)))
        if (f < 1) tween.current.raf = requestAnimationFrame(tick)
        else tween.current.to = null
      }
      tween.current.raf = requestAnimationFrame(tick)
    },
    [stop],
  )
  useEffect(() => stop, [stop])

  const fit = useCallback(
    (animate = true) => {
      if (!pos.size || !size.w) return
      // What has to show: each device with its label, and each org's frame with its header.
      const boxes: Rect[] = [...pos.values()].map((p) => ({ x0: p.x - 60, y0: p.y - 60, x1: p.x + 60, y1: p.y + 60 }))
      for (const f of F.values()) boxes.push({ x0: f.x, y0: f.y - 40, x1: f.x + f.w, y1: f.y + f.h })
      // And each agent, wherever it is (above the network, for one over every org).
      for (const c of agentMarks(P)) boxes.push({ x0: c.x, y0: c.y - 40, x1: c.x + c.w, y1: c.y + c.h })
      const x0 = Math.min(...boxes.map((b) => b.x0))
      const y0 = Math.min(...boxes.map((b) => b.y0))
      const w = Math.max(...boxes.map((b) => b.x1)) - x0
      const h = Math.max(...boxes.map((b) => b.y1)) - y0
      const place = (top: number, bottom: number, right: number) => {
        const W = size.w - FIT_EDGE - right
        const H = size.h - top - bottom
        let k = fitZoom(W / w, H / h)
        // Cropped, it keeps the top-left, where the orgs' headers are. A fit raised to the detailed view
        // that would crop an org's frame past its middle is not raised: the orgs then show as cards.
        if ([...F.values()].some((f) => (f.cx - x0) * k > W || (f.cy - y0) * k > H)) k = Math.min(1.4, W / w, H / h)
        return {
          k,
          tx: FIT_EDGE + Math.max(0, (W - w * k) / 2) - x0 * k,
          ty: top + Math.max(0, (H - h * k) / 2) - y0 * k,
        }
      }
      // Use the whole canvas when the network then stays clear of what is in the corners; otherwise
      // keep it between the top and bottom ones, or left of the right-hand ones (they are narrow),
      // whichever leaves it larger.
      const { top: t, bottom: b, topRight: tr, bottomRight: br } = corners
      const inCorner = (s: Size, right: boolean, bottom: boolean): Rect => {
        const x0 = right ? size.w - 16 - s.w : 16
        const y0 = bottom ? size.h - 16 - s.h : 16
        return { x0, y0, x1: x0 + s.w, y1: y0 + s.h }
      }
      const readouts = [
        inCorner(t, false, false),
        inCorner(b, false, true),
        inCorner(tr, true, false),
        inCorner(br, true, true),
      ].filter((r) => r.x1 > r.x0 && r.y1 > r.y0)
      const clear = (v: View) =>
        boxes.every((n) => {
          const s = { x0: n.x0 * v.k + v.tx, y0: n.y0 * v.k + v.ty, x1: n.x1 * v.k + v.tx, y1: n.y1 * v.k + v.ty }
          return readouts.every((r) => !overlap(s, r))
        })
      const band = (h: number) => (h ? h + 16 + FIT_EDGE : FIT_EDGE)
      const side = Math.max(tr.w, br.w)
      const top = band(Math.max(t.h, tr.h))
      const bottom = band(Math.max(b.h, br.h))
      const right = band(side)
      const tries = [
        place(FIT_EDGE, FIT_EDGE, FIT_EDGE),
        place(band(t.h), band(b.h), right),
        place(top, bottom, FIT_EDGE),
        place(top, bottom, right),
      ]
      // When nothing clears them (a small canvas under a tall legend), the network takes the whole
      // canvas and the readouts lie over it.
      const best = tries.filter((v) => v.k > 0 && clear(v)).sort((p, q) => q.k - p.k)[0] ?? tries[0]
      moveTo(() => best, animate)
    },
    [pos, F, P, size, corners, moveTo],
  )
  useEffect(() => onZoom?.(k), [k, onZoom])
  const refit = useRef(false)
  useEffect(() => {
    if ((!fitted.current || refit.current) && pos.size && size.w) {
      fitted.current = true
      refit.current = false
      fit(false)
    }
  }, [pos, size, fit])

  // ---- pan and zoom ----
  const toLocal = (e: { clientX: number; clientY: number }) => {
    const m = svgRef.current!.getScreenCTM()!
    return { x: (e.clientX - m.e) / m.a, y: (e.clientY - m.f) / m.d, s: m.a }
  }
  useImperativeHandle(
    ref,
    () => ({
      fit,
      refit: () => {
        refit.current = true
      },
      zoom: (f) => moveTo((v) => zoomAbout(v, { x: size.w / 2, y: size.h / 2 }, f), true),
      figure: () => {
        const el = svgRef.current
        return el && figureSvg(el, getComputedStyle(el.parentElement ?? el).backgroundColor)
      },
    }),
    [fit, moveTo, size],
  )
  useEffect(() => {
    const el = svgRef.current!
    // Trackpad scroll pans; pinch (ctrl) or ⌘-scroll zooms at the pointer, a mouse wheel a notch at a time.
    const onWheel = (e: WheelEvent) => {
      e.preventDefault()
      const p = toLocal(e)
      if (e.ctrlKey || e.metaKey) {
        const z = wheelZoom(e)
        moveTo((v) => zoomAbout(v, p, z.f), z.step)
      } else {
        stop()
        setView((v) => ({ ...v, tx: v.tx - e.deltaX / p.s, ty: v.ty - e.deltaY / p.s }))
      }
    }
    el.addEventListener('wheel', onWheel, { passive: false })
    return () => el.removeEventListener('wheel', onWheel)
  }, [moveTo, stop])

  // ---- drag: a device, an agent, an org's card or its frame's header moves it, a frame's edge resizes
  // it, and a still click on any of them or on a link selects it; anything else pans ----
  const drag = useRef<Drag | null>(null)
  const raf = useRef(0)
  /** What dragging this element does to the layout, by dx, dy in world units. */
  const editor = (el: Element): ((dx: number, dy: number) => Layout) => {
    const [n, o, a, r, edge] = ['n', 'o', 'a', 'r', 'edge'].map((x) => el.getAttribute(`data-${x}`))
    const t: Target = a
      ? { kind: 'agent', id: a }
      : r
        ? { kind: 'edge', org: r, edge: edge as Edge }
        : n
          ? { kind: 'device', id: n }
          : { kind: 'org', id: o! }
    return (dx, dy) => dragged(layout, P, ep, t, dx, dy)
  }
  const onDown = (e: React.PointerEvent) => {
    // Only the main button: a right-click's menu can swallow the release, leaving a drag running.
    if (e.pointerType === 'mouse' && e.button !== 0) return
    const p = toLocal(e)
    svgRef.current!.setPointerCapture(e.pointerId)
    // A second finger pans, wherever the first one started, putting back anything it was dragging.
    const d0 = drag.current
    if (d0) {
      cancelAnimationFrame(raf.current)
      if (d0.mode === 'edit' && d0.last) setLayout(d0.from, false)
      drag.current = { mode: 'pan', p, tx, ty, id: e.pointerId }
      return
    }
    const t = e.target as Element
    const link = t.closest('[data-l]')?.getAttribute('data-l')
    const el = t.closest('[data-n],[data-o],[data-a],[data-r]')
    const pick = t.closest('[data-pick]')?.getAttribute('data-pick')
    const [kind, ...id] = pick?.split(':') ?? []
    const sel = pick ? { kind: kind as Selection['kind'], id: id.join(':') } : null
    if (link) drag.current = { mode: 'pick', p, sel: { kind: 'link', id: link } }
    else if (el) {
      const cursor = el.getAttribute('data-r') ? getComputedStyle(el).cursor : 'grabbing'
      drag.current = { mode: 'edit', p, to: editor(el), from: layout, last: null, sel, cursor }
    } else {
      stop()
      drag.current = { mode: 'pan', p, tx, ty, id: e.pointerId }
      setDragCursor('grabbing')
    }
  }
  const onMove = (e: React.PointerEvent) => {
    const d = drag.current
    if (!d || d.mode === 'pick') return
    const p = toLocal(e)
    if (d.mode === 'pan') {
      if (e.pointerId === d.id) setView((v) => ({ ...v, tx: d.tx + p.x - d.p.x, ty: d.ty + p.y - d.p.y }))
      return
    }
    // Until it passes the still-click threshold, a press on a device or an agent is still a click.
    if (!d.last && Math.hypot(p.x - d.p.x, p.y - d.p.y) < 4) return
    if (!d.last) setDragCursor(d.cursor)
    const next = d.to((p.x - d.p.x) / k, (p.y - d.p.y) / k)
    d.last = next
    cancelAnimationFrame(raf.current)
    raf.current = requestAnimationFrame(() => setLayout(next, false))
  }
  const onUp = (e: React.PointerEvent) => {
    const d = drag.current
    // The first finger lifted while a second one pans: the pan goes on.
    if (d?.mode === 'pan' && e.pointerId !== d.id) return
    drag.current = null
    setDragCursor(null)
    if (!d) return
    const p = toLocal(e)
    const still = Math.hypot(p.x - d.p.x, p.y - d.p.y) < 4
    if (d.mode === 'edit' && d.last) {
      cancelAnimationFrame(raf.current)
      setLayout(d.last, true)
    } else if (d.mode !== 'pan' && d.sel && still)
      setSel(sel?.kind === d.sel.kind && sel.id === d.sel.id ? null : d.sel)
    else if (d.mode === 'pan' && still) setSel(null)
  }
  /** The browser took the pointer (a gesture, a lost touch): put back whatever was dragged, and select nothing. */
  const onCancel = (e: React.PointerEvent) => {
    const d = drag.current
    if (d?.mode === 'pan' && e.pointerId !== d.id) return
    drag.current = null
    setDragCursor(null)
    cancelAnimationFrame(raf.current)
    if (d?.mode === 'edit' && d.last) setLayout(d.from, false)
  }

  // ---- links: one per link, or one per pair of orgs when collapsed ----
  const failingLinks = useMemo(() => {
    const out = new Set<string>()
    for (const w of ep.workloads) {
      if (lastSample(w.samples, now)?.ok !== false) continue
      // The paths with a break on them, or all of them when none has.
      const all = paths.get(w.name) ?? []
      const broken = all.filter((p) => firstBreak(p, scene.faultNodes, scene.degraded) != null)
      for (const p of broken.length ? broken : all)
        for (let i = 1; i < p.length; i++) out.add([p[i - 1], p[i]].sort().join('|'))
    }
    return out
  }, [ep, paths, now, scene.faultNodes, scene.degraded])

  const links = useMemo((): DrawnLink[] => {
    if (!collapsed)
      return ep.topology.links.map((l) => {
        const s = seg(box(l.a.node), box(l.b.node))
        return {
          id: l.id,
          d: segD(s),
          s,
          bad: failingLinks.has(l.id),
          width: 1,
          deg: scene.degraded.get(l.id)?.short ?? null,
        }
      })
    const groups = new Map<string, { a: string; b: string; n: number; bad: boolean; deg: string | null }>()
    for (const l of ep.topology.links) {
      const oa = orgOf.get(l.a.node) ?? l.a.node
      const ob = orgOf.get(l.b.node) ?? l.b.node
      if (oa === ob) continue
      const key = [oa, ob].sort().join('|')
      const g = groups.get(key) ?? { a: l.a.node, b: l.b.node, n: 0, bad: false, deg: null }
      g.n++
      g.bad ||= failingLinks.has(l.id)
      g.deg ??= scene.degraded.get(l.id)?.short ?? null
      groups.set(key, g)
    }
    return [...groups].map(([key, g]) => {
      const s = seg(box(g.a), box(g.b))
      return { id: `~${key}`, d: segD(s), s, bad: g.bad, width: 1.2 + Math.log2(g.n), deg: g.deg }
    })
  }, [ep, collapsed, box, orgOf, failingLinks, scene.degraded])

  // ---- traffic: one dot per recorded transaction, cut where it fails ----
  const traffic = useMemo(() => {
    const travel = win * 1.8
    const dots: { key: string; p: P; ok: boolean; r: number; fade: number }[] = []
    const marks: P[] = []
    const boxes = (ids: string[]) => {
      const bs = ids.map(box)
      return bs.filter((b, i) => !i || !b.org || b.org !== bs[i - 1].org)
    }
    for (const w of ep.workloads) {
      // A failing transaction stops before the first broken device or link on its path.
      const cuts = (paths.get(w.name) ?? []).map((p) => ({ p, cut: firstBreak(p, scene.faultNodes, scene.degraded) }))
      // It failed on a broken path, when one of its paths is.
      const broken = cuts.some((c) => c.cut != null)
      const failing = lastSample(w.samples, now)?.ok === false
      for (const [n, { p, cut }] of cuts.entries()) {
        const full = boxes(p)
        if (full.length < 2) continue
        const failBoxes = boxes(p.slice(0, (cut ?? p.length - 1) + 1))
        const okRoute = route(full)
        const badRoute = failBoxes.length >= 2 ? route(failBoxes, 22 * screen) : okRoute
        for (const s of w.samples.filter((s) => s.start <= now && now <= s.start + travel * 1.15).slice(-16)) {
          if (!s.ok && broken && cut == null) continue
          const f = (now - s.start) / travel
          dots.push({
            key: `${w.name}-${n}-${s.start}`,
            p: along(s.ok ? okRoute : badRoute, f),
            ok: s.ok,
            r: (w.kind === 'k6' ? 2 : 3.2) * screen,
            fade: f > 1 ? Math.max(0, 1 - (f - 1) / 0.15) : 1,
          })
        }
        if (failing && !(broken && cut == null)) marks.push(along(badRoute, 1))
      }
    }
    return { dots, marks }
  }, [ep, paths, now, win, box, screen, scene.faultNodes, scene.degraded])

  // Where the card for the selection sits.
  const selAt = ((): Box | null => {
    if (!sel) return null
    if (sel.kind === 'link') {
      const l = links.find((x) => x.id === sel.id)
      return l ? { ...mid(l.s), hx: 8, hy: 8 } : null
    }
    if (sel.kind === 'agent') {
      if (!collapsed) return agentBox(sel.id)
      // Collapsed, the anchor is the card's avatar.
      const a = anchor(sel.id)
      return a && { x: a.x + 78 * cardS, y: a.y, hx: 115 * cardS, hy: 65 * cardS }
    }
    return box(sel.id)
  })()
  /** What the card for a selected agent keeps clear of: the devices it operates, which are ringed. */
  const keep =
    sel?.kind === 'agent' && !collapsed
      ? ep.topology.devices
          .filter((d) => pos.has(d.id) && operator(ep, d.id)?.id === sel.id)
          .map((d) => tileArea(pos.get(d.id)!))
      : []
  const focusAction = focus?.kind === 'action' ? focus : (scene.actions.at(-1) ?? null)
  const focusAt = focusAction?.node ? pos.get(focusAction.node) : undefined
  const chips =
    !collapsed &&
    [...P.chips].map(([id, b]) => (
      <AgentChip
        key={id}
        ep={ep}
        id={id}
        box={b}
        state={scene.agentState.get(id) ?? 'idle'}
        selected={sel?.kind === 'agent' && sel.id === id}
        onPick={() => setSel({ kind: 'agent', id })}
      />
    ))
  /** What wires keep clear of: every device and agent. */
  const avoid = useMemo(() => (collapsed ? [] : obstacles(P, pos)), [collapsed, P, pos])
  const wires = collapsed ? [] : actionWays(scene.actions, pos, agentBox, avoid)
  /**
   * What the focus card keeps clear of: every other device with its label (and its operator's name,
   * with teams), the reporting lines, and, counting more, the agents, where traffic stops, and the
   * arrowhead end of each action's wire.
   */
  const around = collapsed
    ? []
    : [
        ...[...pos]
          .filter(([id]) => id !== focusAction?.node)
          .map(([, p]) =>
            teams
              ? { x: p.x, y: p.y + 14, hx: HALF + 8, hy: HALF + 24 }
              : { x: p.x, y: p.y + 8, hx: HALF + 8, hy: HALF + 16 },
          ),
        ...[...lines.values()].flatMap((s) => [0.2, 0.4, 0.6, 0.8].map((t) => ({ ...bez(s, t), hx: 6, hy: 6 }))),
      ]
  const marks = collapsed
    ? []
    : [
        ...agentMarks(P).map(toBox),
        ...traffic.marks.map((m) => ({ ...m, hx: 14, hy: 14 })),
        ...wires.map(({ way }) => {
          const b = tail(way.w, 24)
          return { ...b, hx: b.hx + 6, hy: b.hy + 6 }
        }),
      ]
  const lit = new Set(scene.messages.map((m) => pairKey(m.item.actor ?? '', m.item.peer ?? '')))

  return (
    <div className="absolute inset-0 overflow-hidden bg-bg">
      <svg
        ref={svgRef}
        className={cn('cv absolute inset-0 size-full touch-none select-none', dragCursor && 'dragging')}
        style={dragCursor ? { cursor: dragCursor } : undefined}
        onPointerDown={onDown}
        onPointerMove={onMove}
        onPointerUp={onUp}
        onPointerCancel={onCancel}
      >
        <defs>
          <pattern
            id="dots"
            width={22}
            height={22}
            patternUnits="userSpaceOnUse"
            patternTransform={`translate(${tx} ${ty}) scale(${k})`}
          >
            <circle cx={1} cy={1} r={1} fill="var(--dotc)" />
          </pattern>
        </defs>
        <rect width="100%" height="100%" fill="url(#dots)" />
        <g transform={`translate(${tx} ${ty}) scale(${k})`}>
          {!collapsed && <OrgFrames F={F} />}
          {links.map((l) => (
            <g key={l.id}>
              <path
                className={cn('link', l.bad && 'bad', l.deg && 'deg', sel?.kind === 'link' && sel.id === l.id && 'sel')}
                d={l.d}
                vectorEffect={collapsed ? 'non-scaling-stroke' : undefined}
                style={collapsed ? { strokeWidth: l.width } : undefined}
              />
              <path
                className="hit"
                d={l.d}
                data-l={l.id}
                vectorEffect={collapsed ? 'non-scaling-stroke' : undefined}
                tabIndex={collapsed ? undefined : 0}
                role="button"
                aria-label={`link ${l.id.replace('|', ' to ')}${l.bad ? ', traffic failing' : ''}${l.deg ? `, ${l.deg}` : ''}`}
                onKeyDown={pickKey(() => setSel({ kind: 'link', id: l.id }))}
              />
            </g>
          ))}
          {!collapsed && <FrameHandles ep={ep} F={F} k={k} />}
          <g className="pk">
            {traffic.dots.map((d) => (
              <circle
                key={d.key}
                cx={d.p.x}
                cy={d.p.y}
                r={d.r}
                fill={d.ok ? 'var(--ok)' : 'var(--bad)'}
                opacity={d.fade}
              />
            ))}
          </g>
          {collapsed ? (
            <CollapsedLayer ep={ep} pos={pos} F={F} scene={scene} cardS={cardS} looseS={looseS} orgOf={orgOf} />
          ) : (
            <DeviceTiles
              ep={ep}
              pos={pos}
              scene={scene}
              selected={sel?.kind === 'device' ? sel.id : null}
              onPick={(id) => setSel({ kind: 'device', id })}
            />
          )}
          {!collapsed && teams && <OwnerMarks ep={ep} pos={pos} selected={sel?.kind === 'agent' ? sel.id : null} />}
          <DegradedLabels links={links} scale={screen} />
          {!collapsed && (
            <ReportLines ep={ep} lines={lines} lit={lit} selected={sel?.kind === 'agent' ? sel.id : null} />
          )}
          {!teams && chips}
          {/* Under the fail marks, so the cross where traffic stops stays on top. */}
          {!collapsed && <WakeWires ep={ep} wakes={scene.wakes} pos={pos} agentBox={agentBox} avoid={avoid} k={k} />}
          <FailMarks marks={traffic.marks} scale={screen} />
          {!collapsed && <ActionWires ep={ep} wires={wires} />}
          {!collapsed && focusAction && focusAt && (
            <FocusCard ep={ep} item={focusAction} at={focusAt} around={around} marks={marks} teams={teams} />
          )}
          {/* In the header, over the wires, so a wire passing an agent goes behind it. */}
          {teams && chips}
          {teams && !collapsed && (
            <TeamTags
              ep={ep}
              P={P}
              scene={scene}
              selected={sel?.kind === 'agent' ? sel.id : null}
              onPick={(id) => setSel({ kind: 'agent', id })}
            />
          )}
          <Messages
            ep={ep}
            messages={scene.messages}
            anchor={anchor}
            P={collapsed ? null : P}
            lines={lines}
            scale={screen}
          />
        </g>
      </svg>

      {sel && selAt && (
        <Floating
          at={selAt}
          keep={keep}
          view={view}
          bounds={{ w: size.w, h: size.h }}
          onClose={() => setSel(null)}
          label={
            sel.kind === 'link'
              ? `Link ${sel.id.replace('|', '–')}`
              : sel.kind === 'device'
                ? (ep.topology.devices.find((d) => d.id === sel.id)?.label ?? sel.id)
                : sel.id
          }
        >
          {sel.kind === 'link' && <LinkCard ep={ep} id={sel.id} scene={scene} now={now} />}
          {sel.kind === 'device' && <DeviceCard ep={ep} id={sel.id} now={now} onPick={setSel} onEvent={onEvent} />}
          {sel.kind === 'agent' && (
            <AgentCard ep={ep} id={sel.id} now={now} state={scene.agentState.get(sel.id) ?? 'idle'} onPick={setSel} />
          )}
        </Floating>
      )}
    </div>
  )
}
