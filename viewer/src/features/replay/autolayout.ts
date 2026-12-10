import type { Topology } from '@/data/types'
import { COLLAPSE_AT, FIT_EDGE, FRAME_PAD, HALF, TEAM_HEADER, fitZoom } from './frame'
import { bez, seg, type P } from './geometry'

/**
 * Orthogonal "network diagram" layout, no layout library.
 *
 * 1. Degree-1 devices (hosts) fold into their switch and are drawn as a straight line of tiles beside it
 *    (a square around it when the switch has nothing else).
 * 2. Every org is a group; every org-less device that is not a folded leaf is a group of its own.
 * 3. Groups are ranked by distance from the customer's group (columns along the flow axis).
 * 4. Each group is laid out on its own as a small layered drawing whose flow runs from the side facing
 *    earlier columns to the side facing later ones, with org-less hosts fanned outside its frame.
 * 5. Groups are stacked in their column and slid along it to straighten the links between columns;
 *    a long run of columns wraps into a snake, and a column far wider than the screen can be cut in
 *    several. Steps 4 and 5 alternate a few rounds so each sees the other; gaps then widen where a
 *    link would skim past tiles, and near-straight chains are put exactly straight.
 * 6. Both flow axes and a few snake splits are tried, and a replica of what the viewer will show
 *    (fitted zoom on desk and phone, crossings, links over tiles or through other orgs' frames) picks
 *    one. The customer -> service path pulls harder everywhere, so it runs straight where it can.
 */

type Ax = 'x' | 'y'
type UV = { u: number; v: number }
type Ext = { uMin: number; uMax: number; vMin: number; vMax: number }
type Pull = Map<string, { v: number; w: number }[]> // outside neighbours' v, and how hard they pull

const FRAME = { ...FRAME_PAD, t: FRAME_PAD.t + TEAM_HEADER }
const other = (a: Ax): Ax => (a === 'x' ? 'y' : 'x')
const toXY = (ax: Ax, u: number, v: number): P => (ax === 'x' ? { x: u, y: v } : { x: v, y: u })
const TH = { x: 34, y: 44 } // half extent of a tile with its label
const PITCH = { x: 96, y: 112 } // centre distance of neighbouring tiles across a layer (and in fanSquare)
const LGAP = { x: 112, y: 72 } // least gap between layers along the flow axis
const BOX = { l: 34, r: 34, t: 26, b: 48 } // a device tile with its label
const GGAP = 56 // between group footprints
const GRID = 8
const SCREENS = [
  { w: 1100, h: 760, k: 0.7 },
  { w: 470, h: 1250, k: 0.3 },
] // desk, phone; k = weight
const FIT_SLACK = 52 // room beyond the layout's box for the corner readouts and an agent row, which the canvas may also keep
const PATH_W = 4 // links on the customer -> service path pull this much harder, so it runs straight
const CHAIN_W = 10 // a device in a plain chain follows the one before it, so chains don't wobble
const STEEP = 0.5 // a link that would skim past tiles gets at most this much depth per unit of sideways run
const STEEP_MAX = 600 // ...and never more than this much extra depth, so wide graphs don't stretch without bound

// ---------- small helpers ----------

const snap = (x: number) => Math.round(x / GRID) * GRID
const mean = (a: number[]) => a.reduce((s, x) => s + x, 0) / a.length
const wmean = (a: { v: number; w: number }[]) => a.reduce((s, p) => s + p.v * p.w, 0) / a.reduce((s, p) => s + p.w, 0)

/** Positions x_i nearest to targets t_i (weights w_i) with x_{i+1} - x_i >= g_i (isotonic regression). */
function pav(t: number[], w: number[], g: number[]): number[] {
  const n = t.length
  const off = new Array(n).fill(0)
  for (let i = 1; i < n; i++) off[i] = off[i - 1] + g[i - 1]
  const bw: number[] = [],
    bs: number[] = [],
    bc: number[] = []
  for (let i = 0; i < n; i++) {
    bw.push(w[i])
    bs.push(w[i] * (t[i] - off[i]))
    bc.push(1)
    while (bw.length > 1) {
      const k = bw.length - 1
      if (bs[k - 1] / bw[k - 1] <= bs[k] / bw[k]) break
      bw[k - 1] += bw[k]
      bs[k - 1] += bs[k]
      bc[k - 1] += bc[k]
      bw.pop()
      bs.pop()
      bc.pop()
    }
  }
  const x: number[] = []
  for (let b = 0; b < bw.length; b++) for (let j = 0; j < bc[b]; j++) x.push(bs[b] / bw[b] + off[x.length])
  return x
}

/** Number of pairs i < j with a[i] > a[j] + t (merge sort, O(n log n)); sorts a. */
function inversions(a: number[], t = 0): number {
  if (a.length < 2) return 0
  const m = a.length >> 1,
    l = a.slice(0, m),
    r = a.slice(m)
  let c = inversions(l, t) + inversions(r, t)
  for (let i = 0, j = 0; i < l.length; i++) {
    // l and r are sorted now
    while (j < r.length && l[i] > r[j] + t) j++
    c += j
  }
  let i = 0,
    j = 0,
    k = 0
  while (i < l.length && j < r.length) a[k++] = l[i] <= r[j] ? l[i++] : r[j++]
  while (i < l.length) a[k++] = l[i++]
  while (j < r.length) a[k++] = r[j++]
  return c
}

function bfs(starts: string[], adj: Map<string, string[]>, allowed?: Set<string>): Map<string, number> {
  const d = new Map<string, number>()
  const q: string[] = []
  for (const s of starts)
    if (!d.has(s)) {
      d.set(s, 0)
      q.push(s)
    }
  for (let i = 0; i < q.length; i++) {
    for (const m of adj.get(q[i]) ?? []) {
      if (allowed && !allowed.has(m)) continue
      if (!d.has(m)) {
        d.set(m, d.get(q[i])! + 1)
        q.push(m)
      }
    }
  }
  return d
}

/** Connected components, each in input order. */
function components(nodes: string[], adj: Map<string, string[]>): string[][] {
  const set = new Set(nodes),
    seen = new Set<string>(),
    out: string[][] = []
  for (const n of nodes) {
    if (seen.has(n)) continue
    const cs = new Set(bfs([n], adj, set).keys())
    cs.forEach((m) => seen.add(m))
    out.push(nodes.filter((m) => cs.has(m)))
  }
  return out
}

/** A cycle through every node of a small, nearly cyclic component, or null. */
function hamCycle(c: string[], adj: Map<string, string[]>): string[] | null {
  const n = c.length
  if (n < 4 || n > 14) return null
  const cs = new Set(c)
  let m = 0
  for (const d of c) m += adj.get(d)!.filter((x) => cs.has(x)).length
  m /= 2
  if (m < n || m > n + 2) return null
  const path = [c[0]],
    used = new Set(path)
  const go = (): boolean => {
    const last = path[path.length - 1]
    if (path.length === n) return adj.get(last)!.includes(c[0])
    for (const x of adj.get(last)!) {
      if (!cs.has(x) || used.has(x)) continue
      path.push(x)
      used.add(x)
      if (go()) return true
      path.pop()
      used.delete(x)
    }
    return false
  }
  return go() ? path : null
}

/**
 * Offsets of n fanned leaves from their hub, fanning along `dir` (sign s): one straight line across
 * the fan, far enough out (|along| >= |across| + 24) that the viewer's curves leave the hub toward the
 * fan and enter each leaf head-on, so no link runs through a neighbouring tile however long the line.
 * `toIn` lines a sideways fan up from the hub back toward the group's in side.
 */
function fanCells(n: number, dir: Ax, s: number, loose: boolean, toIn = false): P[] {
  // a straight fan packs tiles closer in x than a layer does: its leaves sit far enough from the hub
  // that no link runs between them. Halves stay on the grid.
  const pitch = dir === 'x' ? PITCH.y : 64
  const half = ((n - 1) / 2) * pitch
  const shift = toIn ? -half : 0
  const base = dir === 'x' ? (loose ? 160 : 152) : loose ? 192 : 152
  const D = Math.max(base, Math.ceil((half + Math.abs(shift) + 24) / GRID) * GRID)
  return Array.from({ length: n }, (_, i) => {
    const off = i * pitch - half + shift
    return dir === 'x' ? { x: s * D, y: off } : { x: off, y: s * D }
  })
}

/** A hub with nothing but leaves: four such lines around it, a square, instead of one very long line. */
function fanSquare(n: number): P[] {
  const per = [0, 1, 2, 3].map((k) => Math.floor(n / 4) + (k < n % 4 ? 1 : 0)) // below, right, above, left
  const half = per.map((k, i) => ((k - 1) / 2) * (i % 2 ? PITCH.y : PITCH.x))
  const D = Math.max(176, Math.ceil((Math.max(...half) + 64) / GRID) * GRID) // corners stay clear
  const out: P[] = []
  per.forEach((k, i) => {
    for (let j = 0; j < k; j++) {
      const off = j * (i % 2 ? PITCH.y : PITCH.x) - half[i]
      out.push(
        [
          { x: off, y: D },
          { x: D, y: off },
          { x: off, y: -D },
          { x: -D, y: off },
        ][i],
      )
    }
  })
  return out
}

// ---------- the topology model ----------

interface Model {
  ids: string[]
  org: Map<string, string | null>
  adj: Map<string, string[]>
  core: Set<string> // devices that are not folded leaves
  coreAdj: Map<string, string[]>
  leavesOf: Map<string, string[]>
  groupOf: Map<string, string>
  groups: Map<string, string[]>
  gAdj: Map<string, string[]>
  isOrg: Map<string, boolean>
  onPath: Set<string> // core devices on a shortest customer -> service path
  customer?: string
  service?: string
}

function model(topo: Topology): Model {
  const ids = topo.devices.map((d) => d.id)
  const known = new Set(ids)
  const org = new Map(topo.devices.map((d) => [d.id, d.org ?? null] as const))
  const adj = new Map<string, string[]>(ids.map((i) => [i, []]))
  const seenPair = new Set<string>()
  for (const l of topo.links) {
    const a = l.a.node,
      b = l.b.node
    if (a === b || !known.has(a) || !known.has(b)) continue
    const k = a < b ? `${a}|${b}` : `${b}|${a}`
    if (seenPair.has(k)) continue
    seenPair.add(k)
    adj.get(a)!.push(b)
    adj.get(b)!.push(a)
  }
  const deg = (i: string) => adj.get(i)!.length
  // a leaf folds into its hub unless that would put another org's device inside the hub's frame
  const leafHub = new Map<string, string>()
  for (const i of ids) {
    if (deg(i) !== 1) continue
    const h = adj.get(i)![0]
    if (deg(h) <= 1) continue
    if (org.get(i) === null || org.get(i) === org.get(h)) leafHub.set(i, h)
  }
  const core = new Set(ids.filter((i) => !leafHub.has(i)))
  const coreAdj = new Map([...core].map((i) => [i, adj.get(i)!.filter((m) => core.has(m))]))
  const leavesOf = new Map<string, string[]>()
  for (const [l, h] of leafHub) leavesOf.set(h, [...(leavesOf.get(h) ?? []), l])
  const groupOf = new Map<string, string>()
  const groups = new Map<string, string[]>()
  const isOrg = new Map<string, boolean>()
  for (const o of topo.orgs) {
    groups.set(o, [])
    isOrg.set(o, true)
  }
  for (const i of core) {
    const o = org.get(i)
    const g = o ? o : `~${i}`
    if (!groups.has(g)) {
      groups.set(g, [])
      isOrg.set(g, !!o)
    }
    groups.get(g)!.push(i)
    groupOf.set(i, g)
  }
  for (const [g, m] of [...groups])
    if (!m.length) {
      groups.delete(g)
      isOrg.delete(g)
    }
  for (const [l, h] of leafHub) groupOf.set(l, groupOf.get(h)!)
  const gAdj = new Map<string, string[]>([...groups.keys()].map((g) => [g, []]))
  for (const a of core)
    for (const b of coreAdj.get(a)!) {
      const ga = groupOf.get(a)!,
        gb = groupOf.get(b)!
      if (ga !== gb && !gAdj.get(ga)!.includes(gb)) gAdj.get(ga)!.push(gb)
    }
  const customer = topo.customer && known.has(topo.customer) ? topo.customer : undefined
  const service = topo.service && known.has(topo.service) ? topo.service : undefined
  // the main workload's path: walk BFS parents back from the service
  const onPath = new Set<string>()
  if (customer && service) {
    const parent = new Map<string, string>([[customer, customer]])
    const q = [customer]
    for (let i = 0; i < q.length; i++)
      for (const m of adj.get(q[i])!)
        if (!parent.has(m)) {
          parent.set(m, q[i])
          q.push(m)
        }
    if (parent.has(service))
      for (let d = service; ; d = parent.get(d)!) {
        if (core.has(d)) onPath.add(d)
        if (d === customer) break
      }
  }
  return { ids, org, adj, core, coreAdj, leavesOf, groupOf, groups, gAdj, isOrg, onPath, customer, service }
}

/**
 * Twins (devices with the same two or more core neighbours) spread their targets t over `span` of the
 * first one's neighbours, centred on its target. A null device takes no part; a null span leaves the
 * twins as they are.
 */
function spreadTwins(
  M: Model,
  ds: (string | null)[],
  t: (number | null)[],
  pitch: number,
  span: (d: string) => number | null,
) {
  const cls = new Map<string, number[]>()
  ds.forEach((d, i) => {
    const nb = d === null ? [] : M.coreAdj.get(d)!
    if (nb.length < 2) return
    const key = [...nb].sort().join(',')
    cls.set(key, [...(cls.get(key) ?? []), i])
  })
  for (const idx of cls.values()) {
    const sp = idx.length < 2 ? null : span(ds[idx[0]]!)
    if (sp === null) continue
    const step = Math.min(sp / idx.length, 1.5 * pitch)
    const m0 = t[idx[0]]!
    idx.forEach((i, j) => (t[i] = m0 + (j - (idx.length - 1) / 2) * step))
  }
}

/** How hard the link a-b pulls its ends into line. */
const linkW = (M: Model, a: string, b: string) => (M.onPath.has(a) && M.onPath.has(b) ? PATH_W : 1)

// ---------- one group, laid out on its own ----------

interface GroupLayout {
  pos: Map<string, UV> // u along the flow axis, v across it; world-positive directions; on the grid
}

type Side = 'in' | 'out' | 'perp'
type Fan = { side: Side; leaves: string[]; loose: boolean; square?: boolean; flip?: boolean } // flip: the other perp side

function layoutGroup(
  M: Model,
  g: string,
  rank: Map<string, number>,
  ax: Ax,
  pull: Pull | null,
  perpSign: number,
): GroupLayout {
  const cx = other(ax)
  const members = M.groups.get(g)!
  const r = rank.get(g)!
  const isIn = new Set<string>(),
    isOut = new Set<string>()
  for (const d of members)
    for (const m of M.coreAdj.get(d)!) {
      const h = M.groupOf.get(m)!
      if (h === g) continue
      if (rank.get(h)! < r) isIn.add(d)
      else if (rank.get(h)! > r) isOut.add(d)
    }
  // org-less hosts of an org's switch must sit outside its frame, on a side with no outside links
  const loose = (d: string) => (M.leavesOf.get(d) ?? []).filter((l) => M.org.get(l) === null && M.isOrg.get(g))
  const looseHubs = new Set(members.filter((d) => loose(d).length))
  const looseSide: Side = !isIn.size ? 'in' : !isOut.size ? 'out' : 'perp'
  const inAdj = new Map(members.map((d) => [d, M.coreAdj.get(d)!.filter((m) => M.groupOf.get(m) === g)]))
  const comps = components(members, inAdj)
  const hubOf = (d?: string) => d && (M.core.has(d) ? d : M.adj.get(d)![0])
  const custHub = hubOf(M.customer),
    svcHub = hubOf(M.service)
  const inSide = (d: string) => isIn.has(d) || (looseSide === 'in' && looseHubs.has(d))
  const outSide = (d: string) => isOut.has(d) || (looseSide === 'out' && looseHubs.has(d))
  // where each device's outside links pull it, on average
  const pmOf = new Map(
    members.map((d) => {
      const ps = pull?.get(d)
      return [d, ps?.length ? wmean(ps) : null] as const
    }),
  )

  // layers per component
  const layerOf = new Map<string, number>()
  const nLayers: number[] = []
  const fixed = new Map<number, string[][]>()
  const wideRing = new Set<number>()
  comps.forEach((c, ci) => {
    const cs = new Set(c)
    const cyc = hamCycle(c, inAdj)
    if (cyc) {
      // a ring: draw it as a rectangle, two rows, turned so its ports face their sides and its
      // chords stay short (across one column, not corner to corner)
      const n = cyc.length,
        h = Math.ceil(n / 2)
      const col = (i: number) => (i < h ? i : n - 1 - i)
      const chords: [string, string][] = []
      cyc.forEach((a, i) => {
        for (const b of inAdj.get(a)!)
          if (a < b && b !== cyc[(i + 1) % n] && b !== cyc[(i + n - 1) % n]) chords.push([a, b])
      })
      // two shapes: h layers deep and two across (tall), or two layers deep and h across (wide)
      let best: string[] = cyc,
        bestCost = Infinity,
        wide = false
      for (const w of [false, true])
        for (const seq0 of [cyc, [...cyc].reverse()])
          for (let r0 = 0; r0 < n; r0++) {
            const seq = [...seq0.slice(r0), ...seq0.slice(0, r0)]
            const at = new Map(seq.map((d, i) => [d, i]))
            const layer = (i: number) => (w ? (i < h ? 0 : 1) : col(i))
            const deep = w ? 1 : h - 1
            let cost = 0
            seq.forEach((d, i) => {
              if (inSide(d)) cost += layer(i)
              if (outSide(d)) cost += deep - layer(i)
            })
            for (const [a, b] of chords) cost += 0.5 * Math.abs(col(at.get(a)!) - col(at.get(b)!))
            if (cost < bestCost - 1e-9) {
              bestCost = cost
              best = seq
              wide = w
            }
          }
      // a ring that can't keep every hub of org-less hosts on the outer layer is layered like the rest
      const layer = (i: number) => (wide ? (i < h ? 0 : 1) : col(i))
      const outer = looseSide === 'in' ? 0 : wide ? 1 : h - 1
      if (looseSide === 'perp' || best.every((d, i) => !looseHubs.has(d) || layer(i) === outer)) {
        const L: string[][] = wide ? [best.slice(0, h), best.slice(h).reverse()] : Array.from({ length: h }, () => [])
        best.forEach((d, i) => {
          layerOf.set(d, layer(i))
          if (!wide) L[col(i)].push(d)
        })
        nLayers[ci] = L.length
        fixed.set(ci, L)
        if (wide) wideRing.add(ci)
        return
      }
    }
    // otherwise layer by (distance from the in side) - (distance from the out side)
    let S = c.filter(inSide),
      T = c.filter(outSide)
    if (!S.length && custHub && cs.has(custHub)) S = [custHub]
    if (!T.length && !S.length && svcHub && cs.has(svcHub)) T = [svcHub]
    const dS = bfs(S, inAdj, cs),
      dT = bfs(T, inAdj, cs)
    let key: (d: string) => number
    if (S.length && T.length) key = (d) => dS.get(d)! - dT.get(d)!
    else if (S.length) key = (d) => dS.get(d)!
    else if (T.length) key = (d) => -dT.get(d)!
    else {
      // no ports: lay the component along its longest path
      const d0 = bfs([c[0]], inAdj, cs)
      const far = c.reduce((a, b) => (d0.get(b)! > d0.get(a)! ? b : a), c[0])
      const d1 = bfs([far], inAdj, cs)
      key = (d) => d1.get(d)!
    }
    const k = new Map(c.map((d) => [d, key(d)]))
    const lo = Math.min(...k.values()),
      hi = Math.max(...k.values())
    for (const d of c) {
      if (looseSide === 'in' && looseHubs.has(d)) k.set(d, lo)
      if (looseSide === 'out' && looseHubs.has(d)) k.set(d, hi)
    }
    const distinct = [...new Set(k.values())].sort((a, b) => a - b)
    for (const d of c) layerOf.set(d, distinct.indexOf(k.get(d)!))
    nLayers[ci] = distinct.length
  })
  const compOf = new Map<string, number>()
  comps.forEach((c, ci) => c.forEach((d) => compOf.set(d, ci)))

  // fans: which leaves go where. Org leaves of a first or last layer point away from the group's
  // links, so a whole layer fans one way; else they go beside the hub.
  const anyLooseOut = looseSide === 'out' && looseHubs.size > 0
  const fans = new Map<string, Fan[]>()
  for (const d of members) {
    const lz = loose(d)
    const ol = (M.leavesOf.get(d) ?? []).filter((l) => !lz.includes(l))
    const f: Fan[] = []
    if (lz.length) f.push({ side: looseSide, leaves: lz, loose: true })
    if (ol.length) {
      const last = layerOf.get(d) === nLayers[compOf.get(d)!] - 1
      const first = layerOf.get(d) === 0
      let side: Side = 'perp'
      if (last && !isOut.has(d) && !anyLooseOut && !(isOut.size && looseSide === 'out')) side = 'out'
      else if (first && !isIn.has(d) && !isIn.size) side = 'in'
      // sharing a side with the loose fan beyond it is fine only if its link passes between two tiles
      if (f.length && f[0].side === side && (side === 'perp' || ol.length % 2)) side = 'perp'
      // two fans beside the hub take opposite sides, or their lines would land on each other
      f.push({ side, leaves: ol, loose: !M.isOrg.get(g), flip: side === 'perp' && f[0]?.side === 'perp' })
    }
    // a big fan on a hub with no other links surrounds it
    if (!lz.length && ol.length > 5 && !M.coreAdj.get(d)!.length) f[0].square = true
    fans.set(d, f)
  }
  // fan offsets relative to the hub, in (u, v), and each hub's extent with its fans
  const fanPos = new Map<string, UV>()
  const ext = new Map<string, Ext>()
  for (const d of members) {
    const e: Ext = { uMin: -TH[ax], uMax: TH[ax], vMin: -TH[cx], vMax: TH[cx] }
    for (const f of fans.get(d)!) {
      const dir: Ax = f.side === 'perp' ? cx : ax
      const s = f.side === 'in' ? -1 : f.side === 'perp' ? (f.flip ? -perpSign : perpSign) : 1
      const cells = f.square
        ? fanSquare(f.leaves.length)
        : fanCells(f.leaves.length, dir, s, f.loose, f.side === 'perp')
      f.leaves.forEach((l, i) => {
        const c = cells[i]
        const uv = ax === 'x' ? { u: c.x, v: c.y } : { u: c.y, v: c.x }
        fanPos.set(l, uv)
        e.uMin = Math.min(e.uMin, uv.u - TH[ax])
        e.uMax = Math.max(e.uMax, uv.u + TH[ax])
        e.vMin = Math.min(e.vMin, uv.v - TH[cx])
        e.vMax = Math.max(e.vMax, uv.v + TH[cx])
      })
    }
    ext.set(d, e)
  }

  // per component: order and place
  const vGap = PITCH[cx] - 2 * TH[cx]
  const placed = new Map<string, UV>()
  const compBox: Ext[] = []
  const Ls: string[][][] = [],
    vAll = new Map<string, number>()
  comps.forEach((c, ci) => {
    const L: string[][] = Array.from({ length: nLayers[ci] }, () => [])
    // initial order: BFS from layer-0 nodes, in member order
    const starts = c.filter((d) => layerOf.get(d) === 0)
    for (const d of bfs(starts, inAdj, new Set(c)).keys()) L[layerOf.get(d)!].push(d)
    const fx = fixed.get(ci)
    if (fx) fx.forEach((l, i) => (L[i] = [...l]))
    const v = new Map<string, number>()
    const pack = () => {
      for (const layer of L) {
        let at = 0
        for (const d of layer) {
          v.set(d, at - ext.get(d)!.vMin)
          at += ext.get(d)!.vMax - ext.get(d)!.vMin + vGap
        }
        for (const d of layer) v.set(d, v.get(d)! - at / 2)
      }
    }
    pack()
    // outside pulls can spread far wider than the component itself; following them all the way lets
    // spread feed on spread between groups over the rounds, so targets stay within reach of the packing
    const reach =
      Math.max(0, ...[...v].map(([d, x]) => Math.max(x + ext.get(d)!.vMax, -(x + ext.get(d)!.vMin)))) + 16 * PITCH[cx]
    const target = (d: string) => {
      let sw = 0,
        s = 0
      for (const m of inAdj.get(d)!) {
        const k = linkW(M, d, m)
        s += k * v.get(m)!
        sw += k
      }
      // outside neighbours pull more softly: they move with their own group
      for (const p of pull?.get(d) ?? []) {
        s += p.w * p.v
        sw += p.w
      }
      return sw ? Math.max(-reach, Math.min(reach, s / sw)) : null
    }
    if (fx && wideRing.has(ci)) {
      // a wide ring: column j holds the j-th device of each layer; mirror it to suit the outside pulls
      const cols = L[0].map((_, j) => L.map((l) => l[j]).filter(Boolean))
      const lo = cols.map((cl) => Math.min(...cl.map((d) => ext.get(d)!.vMin))),
        hi = cols.map((cl) => Math.max(...cl.map((d) => ext.get(d)!.vMax)))
      const xs: number[] = [0]
      for (let j = 1; j < cols.length; j++) xs.push(xs[j - 1] + hi[j - 1] - lo[j] + vGap + 48) // room to read as a ring
      const at = (j: number) => xs[j] - (xs[xs.length - 1] + lo[0] + hi[hi.length - 1]) / 2
      const cost = (s: number) =>
        L.reduce(
          (a, l) =>
            a + l.reduce((b, d, j) => b + (pull?.get(d) ?? []).reduce((x, p) => x + (s * at(j) - p.v) ** 2, 0), 0),
          0,
        )
      const s = cost(-1) < cost(1) ? -1 : 1
      for (const l of L) l.forEach((d, j) => v.set(d, s * at(j)))
    } else if (fx) {
      // rigid rectangle; pick which row goes on which side from the external pulls
      let sep = 0
      for (const l of L) if (l.length > 1) sep = Math.max(sep, ext.get(l[0])!.vMax - ext.get(l[1])!.vMin + vGap)
      const cost = (flip: boolean) => {
        let c = 0
        for (const l of L)
          l.forEach((d, i) => {
            const vv = (i === 0) !== flip ? -sep / 2 : sep / 2
            for (const p of pull?.get(d) ?? []) c += (vv - p.v) ** 2
          })
        return c
      }
      const flip = cost(true) < cost(false)
      // fans hanging off the ring point away from it
      for (const l of L)
        l.forEach((d, i) => {
          const want = (i === 0) !== flip ? -1 : 1
          if (fans.get(d)!.filter((f) => f.side === 'perp').length > 1) return // one each side already
          for (const f of fans.get(d)!) {
            if (f.side !== 'perp') continue
            const cur = Math.sign(mean(f.leaves.map((x) => fanPos.get(x)!.v))) || 1
            if (cur === want) continue
            for (const x of f.leaves) {
              const o = fanPos.get(x)!
              fanPos.set(x, { u: o.u, v: -o.v })
            }
            const e = ext.get(d)!
            ext.set(d, { ...e, vMin: -e.vMax, vMax: -e.vMin })
          }
        })
      sep = 0
      for (const l of L)
        if (l.length > 1) {
          const [a, b] = flip ? [l[1], l[0]] : [l[0], l[1]]
          sep = Math.max(sep, ext.get(a)!.vMax - ext.get(b)!.vMin + vGap)
        }
      for (const l of L) l.forEach((d, i) => v.set(d, (i === 0) !== flip ? -sep / 2 : sep / 2))
    }
    const crossings = (li: number) => {
      let c = 0
      for (const lj of [li - 1, li + 1]) {
        if (lj < 0 || lj >= L.length) continue
        const at = new Map(L[lj].map((d, i) => [d, i]))
        const es: [number, number][] = []
        L[li].forEach((d, i) => {
          for (const m of inAdj.get(d)!) if (at.has(m)) es.push([i, at.get(m)!])
        })
        // pairs crossing = strict inversions of the far ends once sorted by near end (O(e log e))
        es.sort((x, y) => x[0] - y[0] || x[1] - y[1])
        c += inversions(es.map((e) => e[1]))
      }
      // a link inside a layer should join neighbours
      const pos0 = new Map(L[li].map((d, i) => [d, i]))
      L[li].forEach((d, i) => {
        for (const m of inAdj.get(d)!) if (pos0.has(m) && pos0.get(m)! > i) c += pos0.get(m)! - i - 1
      })
      // links out of the group cross when their order disagrees with the layer's
      c += inversions(
        L[li].map((d) => pmOf.get(d)!).filter((x): x is number => x !== null),
        1,
      )
      return c
    }
    // ordering: layer sweeps by index barycentre, keeping the order with fewest crossings
    if (!fx && L.length) {
      const total = () => L.reduce((a, _, li) => a + crossings(li), 0)
      const sortBy = (li: number, key: (d: string, i: number) => number | null) => {
        const l = L[li]
        const ks = l.map((d, i) => key(d, i))
        const idx = l.map((_, i) => i)
        idx.sort((a, b) => (ks[a] ?? a) - (ks[b] ?? b) || a - b)
        L[li] = idx.map((i) => l[i])
      }
      // every layer starts in the order of its outside links (devices without any keep their place)
      if (pull)
        for (let li = 0; li < L.length; li++) {
          const l = L[li],
            withP = l.filter((d) => pmOf.get(d) !== null).sort((a, b) => pmOf.get(a)! - pmOf.get(b)!)
          let k = 0
          L[li] = l.map((d) => (pmOf.get(d) !== null ? withP[k++] : d))
        }
      let best = L.map((l) => [...l]),
        bestC = total()
      for (let sweep = 0; sweep < 8; sweep++) {
        const down = sweep % 2 === 0
        const seq = down ? [...L.keys()].slice(1) : [...L.keys()].reverse().slice(1)
        for (const li of seq) {
          const ref = L[down ? li - 1 : li + 1]
          const at = new Map(ref.map((d, i) => [d, i]))
          const scale = ref.length / Math.max(1, L[li].length)
          sortBy(li, (d, i) => {
            const ns = inAdj
              .get(d)!
              .filter((m) => at.has(m))
              .map((m) => at.get(m)!)
            return ns.length ? mean(ns) / scale : i
          })
        }
        const c = total()
        if (c < bestC) {
          bestC = c
          best = L.map((l) => [...l])
        }
      }
      best.forEach((l, i) => (L[i] = l))
      // transpose: swap neighbours in a layer while that removes crossings
      // (each swap is judged by the crossings it changes, which only involve the two devices swapped)
      for (let sweep = 0; sweep < 4; sweep++) {
        let improved = false
        for (let li = 0; li < L.length; li++) {
          const l = L[li]
          const ats = [li - 1, li + 1]
            .filter((lj) => lj >= 0 && lj < L.length)
            .map((lj) => new Map(L[lj].map((d, k) => [d, k])))
          const here = new Map(l.map((d, k) => [d, k]))
          for (let i = 0; i + 1 < l.length; i++) {
            const u = l[i],
              w = l[i + 1]
            let before = 0,
              after = 0
            for (const at of ats) {
              const eu = inAdj
                .get(u)!
                .filter((m) => at.has(m))
                .map((m) => at.get(m)!)
              const ew = inAdj
                .get(w)!
                .filter((m) => at.has(m))
                .map((m) => at.get(m)!)
              for (const x of eu)
                for (const y of ew) {
                  if (x > y) before++
                  else if (x < y) after++
                }
            }
            for (const [d, k0, k1] of [
              [u, i, i + 1],
              [w, i + 1, i],
            ] as const)
              for (const m of inAdj.get(d)!)
                if (here.has(m) && m !== u && m !== w) {
                  before += Math.abs(here.get(m)! - k0) - 1
                  after += Math.abs(here.get(m)! - k1) - 1
                }
            const pu = pmOf.get(u)!,
              pw = pmOf.get(w)!
            if (pu !== null && pw !== null) {
              if (pu > pw + 1) before++
              if (pw > pu + 1) after++
            }
            if (after < before) {
              l[i] = w
              l[i + 1] = u
              here.set(w, i)
              here.set(u, i + 1)
              improved = true
            }
          }
        }
        if (!improved) break
      }
      pack()
    }
    // coordinates: alternate sweeps, each layer placed by weighted isotonic regression on its targets
    const passes = fx ? 0 : 11 // odd, so the last sweep runs forward and chains line up from their start
    for (let it = 0; it < passes; it++) {
      const seq = it % 2 ? [...L.keys()].reverse() : [...L.keys()]
      for (const li of seq) {
        const lay = L[li]
        const tg = lay.map(target)
        const t = lay.map((d, i) => tg[i] ?? v.get(d)!)
        const w: number[] = lay.map((d, i) => (tg[i] === null ? 0.05 : M.onPath.has(d) ? PATH_W : 1))
        // twins in the same layer spread over the span of their neighbours
        spreadTwins(M, lay, t, PITCH[cx], (d) => {
          const ps = [...inAdj.get(d)!.map((m) => v.get(m)!), ...(pull?.get(d) ?? []).map((p) => p.v)]
          return ps.length < 2 ? null : Math.max(...ps) - Math.min(...ps)
        })
        // a plain chain link (one neighbour back, one forward, nothing else) lines up with the one before
        lay.forEach((d, i) => {
          if (M.coreAdj.get(d)!.length !== 2 || pull?.get(d)?.length) return
          const back = inAdj.get(d)!.filter((m) => layerOf.get(m) === li - 1)
          const fwd = inAdj.get(d)!.filter((m) => layerOf.get(m) === li + 1)
          if (back.length === 1 && fwd.length === 1) {
            t[i] = v.get(back[0])!
            w[i] = CHAIN_W
          }
        })
        const gaps = lay.slice(1).map((d, i) => ext.get(lay[i])!.vMax - ext.get(d)!.vMin + vGap)
        const x = pav(t, w, gaps)
        lay.forEach((d, i) => v.set(d, x[i]))
      }
    }
    for (const [d, x] of v) vAll.set(d, snap(x))
    Ls[ci] = L
  })
  // u per layer, shared by all components so identical clusters stay identical. A link that would
  // run along a layer past another tile (|dv| > |du|, so the viewer draws it sideways) gets enough
  // depth to be drawn head-on instead.
  const nL = Math.max(...Ls.map((L) => L.length))
  const lu: number[] = []
  let prevMax = 0
  for (let li = 0; li < nL; li++) {
    const layer = Ls.flatMap((L) => L[li] ?? [])
    const mn = Math.min(...layer.map((d) => ext.get(d)!.uMin)),
      mx = Math.max(...layer.map((d) => ext.get(d)!.uMax))
    lu[li] = li === 0 ? 0 : snap(prevMax + LGAP[ax] - mn)
    const base = lu[li]
    if (li)
      for (const L of Ls)
        for (const d of L[li] ?? [])
          for (const m of inAdj.get(d)!) {
            if (layerOf.get(m) !== li - 1) continue
            const a = vAll.get(d)!,
              b = vAll.get(m)!
            if (Math.abs(a - b) <= lu[li] - lu[li - 1]) continue
            const pts = curve(toXY(ax, lu[li - 1], b), toXY(ax, lu[li], a))
            const skims = [li, li - 1].some((lj) =>
              L[lj].some((o) => o !== d && o !== m && overTile(pts, toXY(ax, lu[lj], vAll.get(o)!))),
            )
            if (skims) lu[li] = Math.max(lu[li], Math.min(snap(lu[li - 1] + STEEP * Math.abs(a - b)), base + STEEP_MAX))
          }
    prevMax = lu[li] + mx
  }
  comps.forEach((c, ci) => {
    const box: Ext = { uMin: Infinity, uMax: -Infinity, vMin: Infinity, vMax: -Infinity }
    Ls[ci].forEach((layer, li) =>
      layer.forEach((d) => {
        placed.set(d, { u: lu[li], v: vAll.get(d)! })
        const e = ext.get(d)!
        box.uMin = Math.min(box.uMin, lu[li] + e.uMin)
        box.uMax = Math.max(box.uMax, lu[li] + e.uMax)
        box.vMin = Math.min(box.vMin, vAll.get(d)! + e.vMin)
        box.vMax = Math.max(box.vMax, vAll.get(d)! + e.vMax)
      }),
    )
    // centre the component on v = 0, so its target below is where its centre wants to be
    const mid = snap((box.vMin + box.vMax) / 2)
    for (const d of c) placed.get(d)!.v -= mid
    box.vMin -= mid
    box.vMax -= mid
    compBox[ci] = box
  })
  // stack components across the flow; components that only lead out align to the out side
  const uHi = Math.max(...compBox.map((b) => b.uMax))
  const order = comps.map((_, i) => i)
  const compTarget = comps.map((c) => {
    const ts: { v: number; w: number }[] = []
    for (const d of c) for (const p of pull?.get(d) ?? []) ts.push({ v: p.v - placed.get(d)!.v, w: p.w })
    return ts.length ? wmean(ts) : null
  })
  if (pull) {
    // single-device components that are twins spread over their outside neighbours' span
    spreadTwins(
      M,
      comps.map((c, ci) => (c.length === 1 && compTarget[ci] !== null ? c[0] : null)),
      compTarget,
      PITCH[cx],
      (d) => {
        const ps = pull.get(d)!.map((p) => p.v)
        return Math.max(...ps) - Math.min(...ps)
      },
    )
    order.sort((a, b) => (compTarget[a] ?? 0) - (compTarget[b] ?? 0) || a - b)
  }
  const t: number[] = [],
    w: number[] = []
  let acc = 0
  for (const ci of order) {
    const b = compBox[ci],
      tt = compTarget[ci]
    t.push(tt ?? acc - b.vMin)
    w.push(tt === null ? 0.05 : 1)
    acc += b.vMax - b.vMin + 56
  }
  const gaps = order.slice(1).map((ci, i) => compBox[order[i]].vMax - compBox[ci].vMin + 56)
  const vs = pav(t, w, gaps).map(snap)
  const pos = new Map<string, UV>()
  order.forEach((ci, k) => {
    const c = comps[ci]
    const outOnly = c.some((d) => isOut.has(d)) && !c.some((d) => isIn.has(d))
    const du = outOnly ? snap(uHi - compBox[ci].uMax) : 0
    for (const d of c) {
      const p = placed.get(d)!
      const hub = { u: p.u + du, v: p.v + vs[k] }
      pos.set(d, hub)
      for (const f of fans.get(d)!)
        for (const l of f.leaves) {
          const o = fanPos.get(l)!
          pos.set(l, { u: hub.u + o.u, v: hub.v + o.v })
        }
    }
  })
  // a fan beside its hub goes to the side fewer of the hub's links leave by, if there is room
  for (const d of members)
    for (const f of fans.get(d)!) {
      if (f.side !== 'perp') continue
      const h = pos.get(d)!
      const side = Math.sign(mean(f.leaves.map((l) => pos.get(l)!.v - h.v))) || 1
      const rel: UV[] = [
        ...inAdj.get(d)!.map((m) => ({ u: pos.get(m)!.u - h.u, v: pos.get(m)!.v - h.v })),
        ...(pull?.get(d) ?? []).map((p) => ({ u: 300, v: p.v - h.v })),
      ]
      const cost = (sg: number) =>
        rel.filter((r) => Math.abs(r.v) >= Math.abs(r.u) * 0.7 && Math.sign(r.v) === sg).length
      if (cost(-side) >= cost(side)) continue
      const moved = f.leaves.map((l) => ({ l, u: pos.get(l)!.u, v: 2 * h.v - pos.get(l)!.v }))
      const clash = moved.some((m) =>
        [...pos].some(
          ([o, q]) =>
            !f.leaves.includes(o) && Math.abs(q.u - m.u) < 2 * TH[ax] + 8 && Math.abs(q.v - m.v) < 2 * TH[cx] + 8,
        ),
      )
      if (clash) continue
      for (const m of moved) pos.set(m.l, { u: m.u, v: m.v })
    }
  const orgIds = M.isOrg.get(g) ? [...pos.keys()].filter((i) => M.org.get(i) === g) : []
  // org-less leaves fanned along the flow sit clear of the frame
  if (orgIds.length) {
    const us = orgIds.map((i) => pos.get(i)!.u)
    const lo = Math.min(...us),
      hi = Math.max(...us)
    const D = ax === 'x' ? 144 : 176
    for (const d of members)
      for (const f of fans.get(d)!) {
        if (!f.loose || f.side === 'perp') continue
        const fu = f.leaves.map((l) => pos.get(l)!.u)
        const du = f.side === 'in' ? Math.min(0, lo - D - Math.max(...fu)) : Math.max(0, hi + D - Math.min(...fu))
        if (du) for (const l of f.leaves) pos.get(l)!.u += du
      }
  }
  return { pos }
}

/** Footprint (frame and tiles) of a group's local layout, after mirroring u by s, in (u, v). */
function footprint(M: Model, gl: GroupLayout, ax: Ax, s: number): Ext {
  const r = bboxOf(
    M,
    [...gl.pos].map(([d, p]) => [d, toXY(ax, s * p.u, p.v)] as const),
  )
  return ax === 'x'
    ? { uMin: r.x0, uMax: r.x1, vMin: r.y0, vMax: r.y1 }
    : { uMin: r.y0, uMax: r.y1, vMin: r.x0, vMax: r.x1 }
}

// ---------- one connected set of groups ----------

/**
 * Lays out one connected set of groups with its columns split into `nRows` snake rows (when it can).
 * With `split`, a column far wider than the screen is cut into several consecutive columns.
 */
function layoutComponent(
  M: Model,
  gs: string[],
  ax: Ax,
  nRows: number,
  split: boolean,
): { pos: Map<string, P>; rows: number; wide: boolean } {
  const gset = new Set(gs)
  // root: the customer's group, else the group farthest from the service's, else a peripheral group
  const gOf = (d?: string) => (d ? M.groupOf.get(d) : undefined)
  let root = gOf(M.customer)
  if (!root || !gset.has(root)) {
    const sg = gOf(M.service)
    const from = sg && gset.has(sg) ? sg : gs[0]
    const d = bfs([from], M.gAdj, gset)
    root = gs.reduce((a, b) => (d.get(b)! > d.get(a)! ? b : a), from)
    if (!(sg && gset.has(sg))) {
      const d2 = bfs([root], M.gAdj, gset)
      root = gs.reduce((a, b) => (d2.get(b)! > d2.get(a)! ? b : a), root)
    }
  }
  const rank = bfs([root], M.gAdj, gset)
  let cols: string[][] = Array.from({ length: Math.max(...rank.values()) + 1 }, () => [])
  for (const g of rank.keys()) cols[rank.get(g)!].push(g)
  const colOf = new Map<string, number>()
  const index = () => cols.forEach((c, ci) => c.forEach((g) => colOf.set(g, ci)))
  index()
  let wide = false

  const ou = new Map<string, number>(),
    ov = new Map<string, number>(),
    sgn = new Map<string, number>()
  let layouts = new Map<string, GroupLayout>()
  const world = (d: string): UV => {
    const g = M.groupOf.get(d)!
    const p = layouts.get(g)!.pos.get(d)!
    return { u: ou.get(g)! + sgn.get(g)! * p.u, v: ov.get(g)! + p.v }
  }
  let rows: number[][] = []
  const rowIdx = new Map<number, number>()
  const rowOf = (c: number) => rowIdx.get(c)!
  let colGap: number[] = [] // gap after column c

  // u: columns along each row, alternating direction (a snake)
  const placeU = (colW: number[]) => {
    let cursor = 0
    rows.forEach((rw, ri) => {
      const s = ri % 2 ? -1 : 1
      rw.forEach((c, k) => {
        const w = colW[c]
        const lo = s > 0 ? cursor : cursor - w
        const centre = lo + w / 2
        for (const g of cols[c]) {
          sgn.set(g, s)
          const f = footprint(M, layouts.get(g)!, ax, s)
          ou.set(g, snap(centre - (f.uMin + f.uMax) / 2))
        }
        const last = k === rw.length - 1
        // the next row starts under this row's last column
        cursor = s > 0 ? lo + w + (last ? 0 : colGap[c]) : lo - (last ? 0 : colGap[c])
      })
    })
  }
  let colW: number[]

  for (let round = 0; round < 4; round++) {
    const pullsOf = (g: string) => {
      const m: Pull = new Map()
      for (const d of M.groups.get(g)!)
        for (const n of M.coreAdj.get(d)!) {
          const h = M.groupOf.get(n)!
          if (h === g || rowOf(colOf.get(h)!) !== rowOf(colOf.get(g)!)) continue
          m.set(d, [...(m.get(d) ?? []), { v: world(n).v - ov.get(g)!, w: 0.5 * linkW(M, d, n) }])
        }
      return m
    }
    // a column at the end of a snake row turns: its sideways fans point back along the next row
    const turn = (g: string) => {
      const c = colOf.get(g)!
      const ri = rows.findIndex((rw) => rw.includes(c))
      return ri >= 0 && ri < rows.length - 1 && rows[ri][rows[ri].length - 1] === c ? -1 : 1
    }
    if (round === 0) layouts = new Map(gs.map((g) => [g, layoutGroup(M, g, rank, ax, null, 1)]))
    else {
      // Gauss-Seidel: each group sees the latest layout of the groups before it
      const seq = round % 2 ? [...cols.keys()] : [...cols.keys()].reverse()
      for (const ci of seq) for (const g of cols[ci]) layouts.set(g, layoutGroup(M, g, rank, ax, pullsOf(g), turn(g)))
    }
    const fp = new Map(gs.map((g) => [g, footprint(M, layouts.get(g)!, ax, 1)]))
    const span = (c: string[]) => c.reduce((s, g) => s + fp.get(g)!.vMax - fp.get(g)!.vMin + GGAP, -GGAP)
    if (round === 0) {
      // a column of several groups far wider than the screen becomes several columns in a row
      const limit = 1.6 * (ax === 'x' ? SCREENS[0].h : SCREENS[0].w)
      wide = cols.some((c) => c.length > 1 && span(c) > limit)
      if (split)
        cols = cols.flatMap((c) => {
          const k = c.length > 1 ? Math.min(c.length, Math.ceil(span(c) / limit)) : 1
          const per = span(c) / k,
            out: string[][] = [[]]
          let at = 0
          for (const g of c) {
            const w = fp.get(g)!.vMax - fp.get(g)!.vMin + GGAP
            if (out[out.length - 1].length && at + w / 2 > per * out.length && out.length < k) out.push([])
            out[out.length - 1].push(g)
            at += w
          }
          return out
        })
      index()
      colGap = new Array(cols.length).fill(GGAP)
    }
    colW = cols.map((c) => Math.max(...c.map((g) => fp.get(g)!.uMax - fp.get(g)!.uMin)))
    if (round === 0) {
      rows = splitRows(colW, colGap, nRows)
      rows.forEach((rw, ri) => rw.forEach((c) => rowIdx.set(c, ri)))
    }
    placeU(colW)
    // v: stack groups in each column, then slide them to straighten links (weighted isotonic regression)
    for (const c of cols) {
      let at = 0
      for (const g of c) {
        const f = footprint(M, layouts.get(g)!, ax, sgn.get(g)!)
        ov.set(g, at - f.vMin)
        at += f.vMax - f.vMin + GGAP
      }
      for (const g of c) ov.set(g, snap(ov.get(g)! - at / 2))
    }
    for (let it = 0; it < 8; it++) {
      const seq = it % 2 ? [...cols.keys()].reverse() : [...cols.keys()]
      for (const ci of seq) {
        const c = cols[ci]
        const ws: number[] = [],
          plain: (number | null)[] = []
        const tg = c.map((g) => {
          const ts: { v: number; w: number }[] = []
          for (const d of M.groups.get(g)!)
            for (const n of M.coreAdj.get(d)!) {
              const h = M.groupOf.get(n)!
              if (h === g || colOf.get(h) === ci || rowOf(colOf.get(h)!) !== rowOf(ci)) continue
              ts.push({ v: world(n).v - layouts.get(g)!.pos.get(d)!.v, w: linkW(M, d, n) })
            }
          ws.push(ts.length ? Math.max(...ts.map((x) => x.w)) : 0.05)
          plain.push(ts.length ? mean(ts.map((x) => x.v)) : null)
          return ts.length ? wmean(ts) : null
        })
        if (it < 6) {
          const idx = c.map((_, i) => i)
          // order by the plain mean (the main path's extra pull must not reorder look-alike groups);
          // near-ties keep their first order
          const key = (i: number) => Math.round((plain[i] ?? ov.get(c[i])!) / 64)
          idx.sort((a, b) => key(a) - key(b) || a - b) // near-ties keep their current order
          c.splice(0, c.length, ...idx.map((i) => c[i]))
          const nt = idx.map((i) => tg[i]),
            nw = idx.map((i) => ws[i])
          tg.splice(0, tg.length, ...nt)
          ws.splice(0, ws.length, ...nw)
        }
        const fps = c.map((g) => footprint(M, layouts.get(g)!, ax, sgn.get(g)!))
        const x = pav(
          c.map((g, i) => tg[i] ?? ov.get(g)!),
          ws,
          c.slice(1).map((_, i) => fps[i].vMax - fps[i + 1].vMin + GGAP),
        )
        c.forEach((g, i) => ov.set(g, snap(x[i])))
      }
    }
    // a link between neighbouring columns that would run sideways past a tile gets enough gap to be
    // drawn head-on; u never feeds back into v, so the columns can simply be placed again
    colGap.fill(GGAP)
    placeU(colW)
    const xy = (p: UV) => toXY(ax, p.u, p.v)
    const tiles = cols.map((c) =>
      c.flatMap((g) => [...layouts.get(g)!.pos.keys()].map((o) => ({ o, p: xy(world(o)) }))),
    )
    for (const a of M.core) {
      const ga = M.groupOf.get(a)
      if (!ga || !gset.has(ga)) continue
      for (const b of M.coreAdj.get(a)!) {
        const ca = colOf.get(ga)!,
          cb = colOf.get(M.groupOf.get(b)!)!
        if (cb !== ca + 1 || rowOf(ca) !== rowOf(cb)) continue
        const A = world(a),
          B = world(b)
        const du = Math.abs(A.u - B.u),
          dv = Math.abs(A.v - B.v)
        if (dv <= du) continue
        const pa = xy(A),
          pb = xy(B),
          pts = curve(pa, pb)
        const x0 = Math.min(pa.x, pb.x) - 26,
          x1 = Math.max(pa.x, pb.x) + 26,
          y0 = Math.min(pa.y, pb.y) - 40,
          y1 = Math.max(pa.y, pb.y) + 26
        const skims = [...tiles[ca], ...tiles[cb]].some(
          ({ o, p }) => o !== a && o !== b && p.x > x0 && p.x < x1 && p.y > y0 && p.y < y1 && overTile(pts, p),
        )
        if (skims) colGap[ca] = Math.max(colGap[ca], snap(Math.min(GGAP + dv - du + 16, STEEP * dv, GGAP + STEEP_MAX)))
      }
    }
    placeU(colW)
    // rows apart
    let rowAt = 0
    rows.forEach((rw, ri) => {
      let lo = Infinity,
        hi = -Infinity
      for (const c of rw)
        for (const g of cols[c]) {
          const f = footprint(M, layouts.get(g)!, ax, sgn.get(g)!)
          lo = Math.min(lo, ov.get(g)! + f.vMin)
          hi = Math.max(hi, ov.get(g)! + f.vMax)
        }
      const shift = ri === 0 ? 0 : snap(rowAt - lo)
      for (const c of rw) for (const g of cols[c]) ov.set(g, ov.get(g)! + shift)
      rowAt = hi + shift + GGAP * 2
    })
  }
  // read from the customer's side: mirror across the flow if the customer ended up on the far side
  const ws = new Map(gs.flatMap((g) => [...layouts.get(g)!.pos.keys()].map((d) => [d, world(d)] as const)))
  // a chain that ends up a few px off line (the groups settle separately) is put straight: walking
  // out from the customer, a chain device lines up with the one before it when nothing is in the way
  const start = M.customer && ws.has(M.customer) ? M.customer : gs.flatMap((g) => M.groups.get(g)!)[0]
  const seen = new Set<string>()
  for (const b of bfs([start], M.adj, new Set(ws.keys())).keys()) {
    seen.add(b)
    if (!M.core.has(b) || M.coreAdj.get(b)!.length > 2) continue
    const B = ws.get(b)!
    for (const a of M.coreAdj.get(b)!) {
      const A = seen.has(a) ? ws.get(a) : undefined
      const dv = A ? A.v - B.v : 0
      if (!A || !dv || Math.abs(dv) > 24 || Math.abs(A.u - B.u) < Math.abs(dv)) continue
      const moving = [b, ...(M.leavesOf.get(b) ?? [])]
      const free = moving.every((m) =>
        [...ws].every(
          ([o, O]) =>
            moving.includes(o) || Math.abs(O.u - ws.get(m)!.u) >= 96 || Math.abs(O.v - ws.get(m)!.v - dv) >= 96,
        ),
      )
      if (free) {
        for (const m of moving) ws.get(m)!.v += dv
        break
      }
    }
  }
  const vs = [...ws.values()].map((w) => w.v)
  const flip =
    rows.length === 1 &&
    M.customer &&
    ws.has(M.customer) &&
    ws.get(M.customer)!.v - Math.min(...vs) > 0.6 * (Math.max(...vs) - Math.min(...vs))
      ? -1
      : 1
  const out = new Map<string, P>()
  for (const [d, w] of ws) out.set(d, toXY(ax, w.u, flip * w.v))
  return { pos: out, rows: rows.length, wide }
}

/** Columns cut into r contiguous rows of about equal length (fewer if there are not enough columns). */
function splitRows(colW: number[], gap: number[], r: number): number[][] {
  const n = colW.length
  r = Math.max(1, Math.min(r, Math.floor(n / 2))) // a row of one column is no snake
  const total = colW.reduce((a, w, i) => a + w + (i < n - 1 ? gap[i] : 0), 0)
  const goal = total / r
  const rows: number[][] = [[]]
  let w = 0
  for (let i = 0; i < n; i++) {
    const left = n - i,
      rowsLeft = r - rows.length
    if (rows[rows.length - 1].length && rowsLeft > 0 && (w + colW[i] / 2 > goal || left <= rowsLeft)) {
      rows.push([])
      w = 0
    }
    rows[rows.length - 1].push(i)
    w += colW[i] + gap[i]
  }
  return rows
}

// ---------- what the viewer will show ----------

type Rect = { x0: number; y0: number; x1: number; y1: number }
const area = (r: Rect) => (r.x1 - r.x0) * (r.y1 - r.y0)

type Placed = Iterable<readonly [string, P]>

/** Org frames as the viewer draws them, with the label strip on top. */
function frames(M: Model, pos: Placed): Map<string, Rect> {
  const out = new Map<string, Rect>()
  for (const [d, p] of pos) {
    const o = M.org.get(d)
    if (!o) continue
    let r = out.get(o)
    if (!r) out.set(o, (r = { x0: Infinity, y0: Infinity, x1: -Infinity, y1: -Infinity }))
    r.x0 = Math.min(r.x0, p.x - FRAME.l)
    r.y0 = Math.min(r.y0, p.y - FRAME.t)
    r.x1 = Math.max(r.x1, p.x + FRAME.r)
    r.y1 = Math.max(r.y1, p.y + FRAME.b)
  }
  return out
}

/** The box around the tiles and frames of a layout. */
function bboxOf(M: Model, pos: Placed): Rect {
  const r: Rect = { x0: Infinity, y0: Infinity, x1: -Infinity, y1: -Infinity }
  for (const [, p] of pos) {
    r.x0 = Math.min(r.x0, p.x - BOX.l)
    r.x1 = Math.max(r.x1, p.x + BOX.r)
    r.y0 = Math.min(r.y0, p.y - BOX.t)
    r.y1 = Math.max(r.y1, p.y + BOX.b)
  }
  for (const f of frames(M, pos).values()) {
    r.x0 = Math.min(r.x0, f.x0)
    r.x1 = Math.max(r.x1, f.x1)
    r.y0 = Math.min(r.y0, f.y0)
    r.y1 = Math.max(r.y1, f.y1)
  }
  return r
}

/** The link as the viewer draws it (geometry.ts seg(): a cubic leaving the tiles' facing edges), sampled. */
function curve(a: P, b: P, n = 12): P[] {
  const s = seg({ ...a, hx: HALF, hy: HALF }, { ...b, hx: HALF, hy: HALF })
  return Array.from({ length: n + 1 }, (_, i) => bez(s, i / n))
}

/** Does the drawn link (sampled by curve()) pass over the tile or label of a device at p? */
const overTile = (pts: P[], p: P) =>
  pts.some((q, i) => {
    // sample between the curve's points too: a tile is narrower than one step of a long link
    const r = pts[i + 1] ?? q
    for (let k = 0; k <= 4; k++) {
      const x = q.x + ((r.x - q.x) * k) / 4,
        y = q.y + ((r.y - q.y) * k) / 4
      if (x > p.x - 26 && x < p.x + 26 && y > p.y - 26 && y < p.y + 40) return true
    }
    return false
  })

/** Score of a finished layout: readable when fitted to desk and phone, few crossings, no link over a tile. */
function quality(M: Model, pos: Map<string, P>, ax: Ax): number {
  const b = bboxOf(M, pos)
  // fitted zoom per screen, as the canvas fits it
  const zoom = SCREENS.map((s) =>
    fitZoom((s.w - 2 * FIT_EDGE) / (b.x1 - b.x0 + FIT_SLACK), (s.h - 2 * FIT_EDGE) / (b.y1 - b.y0 + FIT_SLACK)),
  )
  // each link as drawn, with its bounding box for a cheap first test
  const segs: { a: string; b: string; pts: P[]; r: Rect }[] = []
  for (const a of M.ids)
    for (const n of M.adj.get(a)!)
      if (a < n && pos.has(a) && pos.has(n)) {
        const pts = curve(pos.get(a)!, pos.get(n)!)
        const xs = pts.map((p) => p.x),
          ys = pts.map((p) => p.y)
        segs.push({
          a,
          b: n,
          pts,
          r: { x0: Math.min(...xs), x1: Math.max(...xs), y0: Math.min(...ys), y1: Math.max(...ys) },
        })
      }
  const o = (p: P, q: P, r: P) => Math.sign((q.x - p.x) * (r.y - p.y) - (q.y - p.y) * (r.x - p.x))
  const hit = (A: P, B: P, C: P, D: P) => o(A, B, C) * o(A, B, D) < 0 && o(C, D, A) * o(C, D, B) < 0
  let cr = 0,
    over = 0
  for (let i = 0; i < segs.length; i++)
    for (let j = i + 1; j < segs.length; j++) {
      const S = segs[i],
        T = segs[j]
      if (S.r.x1 < T.r.x0 || T.r.x1 < S.r.x0 || S.r.y1 < T.r.y0 || T.r.y1 < S.r.y0) continue
      if (S.a === T.a || S.a === T.b || S.b === T.a || S.b === T.b) continue
      outer: for (let p = 0; p + 1 < S.pts.length; p++)
        for (let q = 0; q + 1 < T.pts.length; q++)
          if (hit(S.pts[p], S.pts[p + 1], T.pts[q], T.pts[q + 1])) {
            cr++
            break outer
          }
    }
  // links cutting through an org's frame they don't belong to read as part of that org
  let cut = 0
  const F = frames(M, pos)
  for (const S of segs)
    for (const [o, f] of F) {
      if (
        M.org.get(S.a) === o ||
        M.org.get(S.b) === o ||
        S.r.x1 < f.x0 ||
        S.r.x0 > f.x1 ||
        S.r.y1 < f.y0 ||
        S.r.y0 > f.y1
      )
        continue
      if (S.pts.some((q) => q.x > f.x0 && q.x < f.x1 && q.y > f.y0 && q.y < f.y1)) cut++
    }
  for (const S of segs)
    for (const [d, p] of pos) {
      if (d === S.a || d === S.b || p.x + 26 < S.r.x0 || p.x - 26 > S.r.x1 || p.y + 40 < S.r.y0 || p.y - 26 > S.r.y1)
        continue
      if (overTile(S.pts, p)) {
        over++
        break
      }
    }
  // a desk view collapsed into org cards hides every device, and loose devices pile up on top of it
  const collapse = zoom[0] < COLLAPSE_AT ? 1 + 0.01 * M.ids.filter((d) => !M.org.get(d)).length : 0
  const z = SCREENS.reduce((s, sc, i) => s + sc.k * zoom[i], 0)
  const q = Math.log(z) - collapse - 0.015 * cr - 0.15 * over - 0.05 * cut + (ax === 'x' ? 0.05 : 0)
  return q
}

// ---------- the whole topology ----------

function layoutAll(M: Model, ax: Ax): Map<string, P> {
  const comps = components([...M.groups.keys()], M.gAdj)
  const parts = comps.map((c) => {
    // try a few snake splits and keep the one that reads best
    let best: Map<string, P> | null = null,
      bestQ = -Infinity
    let anyWide = false
    for (const split of [false, true]) {
      if (split && !anyWide) break
      // more snake rows while that keeps helping
      for (let r = 1, prev = -Infinity; r <= Math.min(4, c.length); r++) {
        const { pos, rows, wide } = layoutComponent(M, c, ax, r, split)
        anyWide ||= wide
        if (rows < r) break
        const q = quality(M, pos, ax)
        if (q > bestQ + 1e-9) {
          bestQ = q
          best = pos
        }
        if (q < prev) break
        prev = q
      }
    }
    return { pos: best!, box: bboxOf(M, best!) }
  })
  // shelf-pack the components, biggest first
  const order = parts.map((_, i) => i).sort((a, b) => area(parts[b].box) - area(parts[a].box) || a - b)
  const totalArea = parts.reduce((s, p) => s + area(p.box), 0)
  const rowW = Math.max(Math.max(...parts.map((p) => p.box.x1 - p.box.x0)), Math.sqrt(totalArea * 1.5))
  const out = new Map<string, P>()
  let x = 0,
    y = 0,
    rowH = 0
  for (const i of order) {
    const { pos, box } = parts[i]
    const w = box.x1 - box.x0,
      h = box.y1 - box.y0
    if (x > 0 && x + w > rowW) {
      x = 0
      y += rowH + GGAP
      rowH = 0
    }
    for (const [d, p] of pos) out.set(d, { x: snap(p.x - box.x0 + x), y: snap(p.y - box.y0 + y) })
    x += snap(w + GGAP)
    rowH = Math.max(rowH, h)
  }
  return out
}

/**
 * Last pass: push a device out of any tile it overlaps or any frame it does not belong to, along the
 * axis that moves it least. It never fires on the small fixtures, but it does on arbitrary topologies
 * (on about 40% of random ones of 3-70 devices, and on an 8-org one of 400), where it is what clears
 * devices out of other orgs' frames, at some cost in crossings.
 */
function settle(M: Model, pos: Map<string, P>) {
  const inside = (p: P, r: Rect) => p.x > r.x0 && p.x < r.x1 && p.y > r.y0 && p.y < r.y1
  for (let round = 0; round < 6; round++) {
    let moved = false
    const F = frames(M, pos)
    const ids = [...pos.keys()]
    for (const d of ids) {
      const p = pos.get(d)!
      const blocks: Rect[] = []
      // grown by a tile's extent so the whole tile clears it; at the top it need only clear the frame, not the label strip
      for (const [o, f] of F)
        if (M.org.get(d) !== o)
          blocks.push({ x0: f.x0 - BOX.r, x1: f.x1 + BOX.l, y0: f.y0 + TEAM_HEADER - BOX.b, y1: f.y1 + BOX.t })
      for (const e of ids)
        if (e !== d) {
          const q = pos.get(e)!
          blocks.push({ x0: q.x - 64, x1: q.x + 64, y0: q.y - 80, y1: q.y + 80 })
        }
      const hit = blocks.filter((r) => inside(p, r))
      if (!hit.length) continue
      // the nearest way out of every block it is in that does not land in another one
      const opts = hit
        .flatMap((r) => [
          { x: r.x0 - GRID, y: p.y },
          { x: r.x1 + GRID, y: p.y },
          { x: p.x, y: r.y0 - GRID },
          { x: p.x, y: r.y1 + GRID },
        ])
        .map((c) => ({ x: snap(c.x), y: snap(c.y) }))
        .sort((a, b) => Math.hypot(a.x - p.x, a.y - p.y) - Math.hypot(b.x - p.x, b.y - p.y))
      const to = opts.find((c) => !blocks.some((r) => inside(c, r))) ?? opts[0]
      p.x = to.x
      p.y = to.y
      moved = true
    }
    if (!moved) return
  }
}

export function autoLayout(topo: Topology): Map<string, P> {
  const M = model(topo)
  if (!M.ids.length) return new Map()
  let best: Map<string, P> | null = null,
    bestQ = -Infinity
  for (const ax of ['x', 'y'] as Ax[]) {
    const pos = layoutAll(M, ax)
    const q = quality(M, pos, ax)
    if (q > bestQ) {
      bestQ = q
      best = pos
    }
  }
  settle(M, best!)
  return best!
}
