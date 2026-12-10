import { ChevronLeft, Ellipsis, Maximize2, Minimize2, PanelRight } from 'lucide-react'
import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useEffectEvent, useMemo, useRef, useState } from 'react'
import { useHelp } from '@/app/help'
import { format, type Route } from '@/app/route'
import { KEYS, typing } from '@/app/shortcuts'
import { scrollFade } from '@/lib/scrollFade'
import { layoutKey, useEpisode, useExperiment, useExperiments, useLayout } from '@/app/queries'
import { useApp } from '@/app/store'
import { useTitle } from '@/app/title'
import { Page, PageTitle } from '@/components/Page'
import { StatusMark } from '@/components/StatusMark'
import { resultStatus, resultWords } from '@/lib/status'
import { cn, fmtSeconds } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { CopyButton } from '@/components/ui/copy-button'
import { Menu, MenuContent, MenuItem, MenuTrigger } from '@/components/ui/menu'
import { Notice } from '@/components/ui/notice'
import { Tooltip } from '@/components/ui/tooltip'
import { locate } from '@/data'
import type { Episode } from '@/data/types'
import { Canvas, type CanvasHandle, type Corners } from './Canvas'
import { KeyHints, ZoomControls } from './CanvasControls'
import { EventsPanel } from './EventsPanel'
import { download, fileName, pickFile } from './export'
import { clearLayout, layoutFile, readLayoutFile, saveLayout, type Layout } from './layout'
import type { Selection } from './inspect'
import { Legend } from './Legend'
import { useShownPanes } from './panes'
import { ServiceState } from './ServiceState'
import { SPEEDS, usePlayback, usePlayLoop, visual } from './playback'
import { currentIndex, DEFAULT_KINDS, sceneAt, visibleKinds } from './scene'
import { Timeline } from './Timeline'
import { ZOOM_STEP } from './zoom'

/** `route` is a new object on each visit, even to the same `?t=&k=` after seeking elsewhere. */
export function ReplayPage({ route }: { route: Extract<Route, { view: 'replay' }> }) {
  // `item`, from `?k=`: an event to select; the episode starts at it unless `at` says otherwise.
  const { exp: expKey, ep: epId, t: at, k: item } = route
  const source = useApp((s) => s.source)
  const queries = useQueryClient()
  const exp = useExperiment(expKey)
  const finding = useExperiments().isFetching
  const episode = useEpisode(exp, epId)
  const ep = episode.data ?? null
  const layout = useLayout(ep?.topology)
  /** The layout while the user drags, until the next layout load. */
  const [dragged, setDragged] = useState<Layout | null>(null)
  const shown = dragged ?? layout.data
  const error =
    episode.error?.message ??
    layout.error?.message ??
    (!exp && !finding ? `No experiment “${expKey}” in this folder.` : undefined)
  const [kinds, setKinds] = useState(() => new Set<string>(DEFAULT_KINDS))
  const [sel, setSel] = useState<Selection | null>(null)
  const [full, setFull] = useState(false)
  const [layoutProblem, setLayoutProblem] = useState<string | null>(null)
  const canvas = useRef<CanvasHandle>(null)
  usePlayLoop()
  const { now, speed, selected, reset, seek, select, seekTo } = usePlayback()

  // A newly loaded episode starts at the beginning, or at the link's `?t=` or `?k=` event; a new
  // link to this episode (the page stays mounted) jumps there without starting over.
  const loaded = useRef<Episode | null>(null)
  const onLink = useEffectEvent((e: Episode) => {
    if (loaded.current !== e) reset(e.duration)
    loaded.current = e
    const hit = item ? e.items.find((i) => i.key === item) : undefined
    const start = at ?? hit?.t
    if (start != null) seek(start)
    if (hit) select(hit.key)
  })
  useEffect(() => {
    if (ep) onLink(ep)
  }, [ep, route])

  const setLayout = (l: Layout, done: boolean) => {
    setDragged(l)
    if (done && ep) {
      saveLayout(ep.topology, l)
      queries.setQueryData(layoutKey(ep.topology), l)
    }
  }
  const resetLayout = async () => {
    if (!ep) return
    clearLayout(ep.topology)
    setDragged(null)
    await queries.invalidateQueries({ queryKey: layoutKey(ep.topology) })
    requestAnimationFrame(() => canvas.current?.fit())
  }

  // A figure is the canvas at this moment, as on screen: the light theme gives the paper look.
  const saveFigure = () => {
    const svg = canvas.current?.figure()
    if (ep && svg)
      download(`${fileName(ep.scenario, ep.treatment, ep.model, `t${now.toFixed(1)}s`)}.svg`, svg, 'image/svg+xml')
  }
  const saveLayoutFile = () => {
    if (ep && shown)
      download(`${fileName(ep.topology.name, 'layout')}.json`, layoutFile(ep.topology, shown), 'application/json')
  }
  const loadLayoutFile = async () => {
    const text = ep && (await pickFile('.json,application/json'))
    if (!ep || text == null) return
    const l = readLayoutFile(text, ep.topology)
    if (typeof l === 'string') return setLayoutProblem(l)
    setLayout(l, true)
    requestAnimationFrame(() => canvas.current?.fit())
  }

  const focus = selected ? (ep?.items.find((i) => i.key === selected) ?? null) : null
  // The selected event stays listed when its kind is filtered out: a link or a search picked it.
  // Only then does selecting change the list (not on each step through shown events).
  const hidden = focus && !visibleKinds(kinds)(focus.kind) ? focus : null
  const items = useMemo(() => {
    const shown = visibleKinds(kinds)
    return ep ? ep.items.filter((i) => shown(i.kind) || i === hidden) : []
  }, [ep, kinds, hidden])
  const current = currentIndex(items, now)
  const win = visual(speed)
  const scene = useMemo(() => (ep ? sceneAt(ep, now, win) : null), [ep, now, win])

  const step = (dir: 1 | -1) => {
    // Step from the selected event when it is the one shown, so events that share a time are visited one by one.
    const s = selected ? items.findIndex((i) => i.key === selected) : -1
    const i = s >= 0 && items[s].t === now ? s : current
    const next = dir === 1 ? items[i + 1] : items[i >= 0 && items[i].t === now ? i - 1 : i]
    if (next) seekTo(next.t, next.key)
  }

  const { eventsOpen, legend, toggleEvents, toggleLegend } = useShownPanes()
  const [zoom, setZoom] = useState(1)
  // Full screen takes the whole document, so menus and tooltips, which open at the end of <body>,
  // still show; the page then drops its sidebar and header (`bare` below). Where full screen isn't
  // available (iPhone, a frame that doesn't allow it) F does nothing.
  const fullScreen = () => {
    if (!document.fullscreenEnabled) return
    const done = document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen()
    done.catch(() => {})
  }

  // Space plays, arrows step between events, [ ] change speed, E L F 0 + − work the panes and the
  // view, Escape closes the open card. A key a focused control has already used is left alone.
  const onKey = useEffectEvent((e: KeyboardEvent) => {
    if (typing(e) || e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey) return
    // A dialog over the page (the shortcuts sheet, a notice) has the keys to itself.
    if (useHelp.getState().open || (e.target instanceof Element && e.target.closest('[role="dialog"], [role="alertdialog"]')))
      return
    const p = usePlayback.getState()
    const onControl = e.target instanceof HTMLElement && e.target.closest('button, a, [role="button"], [role="slider"]')
    if (e.key === ' ') {
      if (onControl) return
      e.preventDefault()
      p.setPlaying(!p.playing)
    } else if (e.key === 'ArrowRight') step(1)
    else if (e.key === 'ArrowLeft') step(-1)
    else if (e.key === ']' || e.key === '[') {
      const i = SPEEDS.indexOf(p.speed)
      p.setSpeed(SPEEDS[Math.max(0, Math.min(SPEEDS.length - 1, (i < 0 ? 5 : i) + (e.key === ']' ? 1 : -1)))])
    } else if (e.key === 'e' || e.key === 'E') toggleEvents()
    else if (e.key === 'l' || e.key === 'L') toggleLegend()
    else if (e.key === 'f' || e.key === 'F') fullScreen()
    else if (e.key === '0') canvas.current?.fit()
    else if (e.key === '+' || e.key === '=') canvas.current?.zoom(ZOOM_STEP)
    else if (e.key === '-' || e.key === '_') canvas.current?.zoom(1 / ZOOM_STEP)
    else if (e.key === 'Escape') setSel(null)
  })
  useEffect(() => {
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  // What sits in each corner of the canvas, so fitting the network leaves it clear.
  const none = { w: 0, h: 0 }
  const [corner, setCorner] = useState<Corners>({ top: none, bottom: none, topRight: none, bottomRight: none })
  const topCorner = useRef<HTMLDivElement>(null)
  const bottomCorner = useRef<HTMLDivElement>(null)
  const topRightCorner = useRef<HTMLDivElement>(null)
  const bottomRightCorner = useRef<HTMLDivElement>(null)
  // The shortcut hint hides where it would meet the service's state. Its width is the last one seen
  // while it showed, so hiding it doesn't change the answer.
  const hints = useRef<HTMLDivElement>(null)
  const hintsW = useRef(0)
  const [crowded, setCrowded] = useState(false)
  const ready = !!(ep && layout.data)
  useEffect(() => {
    const els = { top: topCorner, bottom: bottomCorner, topRight: topRightCorner, bottomRight: bottomRightCorner }
    const size = (el: HTMLElement | null) => ({ w: el?.offsetWidth ?? 0, h: el?.offsetHeight ?? 0 })
    const read = () => {
      setCorner((c) => {
        const next = Object.fromEntries(Object.entries(els).map(([k, r]) => [k, size(r.current)])) as Corners
        return JSON.stringify(next) === JSON.stringify(c) ? c : next
      })
      const shown = hints.current?.offsetWidth ?? 0
      if (shown) hintsW.current = shown
      const top = topCorner.current
      const right = (topRightCorner.current?.offsetWidth ?? 0) - shown + hintsW.current
      // 16 px gutters on either side and 16 px between the two.
      setCrowded(!!top && top.offsetWidth + right + 48 > (top.parentElement?.clientWidth ?? 0))
    }
    const ro = new ResizeObserver(read)
    for (const r of [...Object.values(els), hints]) if (r.current) ro.observe(r.current)
    if (topCorner.current?.parentElement) ro.observe(topCorner.current.parentElement)
    read()
    return () => ro.disconnect()
  }, [legend, ready, full])

  useEffect(() => {
    const onFs = () => {
      canvas.current?.refit()
      setFull(!!document.fullscreenElement)
    }
    document.addEventListener('fullscreenchange', onFs)
    return () => document.removeEventListener('fullscreenchange', onFs)
  }, [])

  const eventsButton = (
    <Tooltip label={eventsOpen ? 'Fold events' : 'Show events'} keys={[...KEYS.events.keys]} side="bottom">
      <Button
        variant="ghost"
        size="icon"
        aria-label="Events column"
        aria-pressed={eventsOpen}
        className={cn(eventsOpen && 'bg-fg text-bg hover:bg-fg')}
        onClick={toggleEvents}
      >
        <PanelRight size={16} />
      </Button>
    </Tooltip>
  )
  const fullButton = document.fullscreenEnabled && (
    <Tooltip label={full ? 'Exit full screen' : 'Full screen'} keys={[...KEYS.full.keys]} side="bottom">
      <Button variant="ghost" size="icon" aria-label={full ? 'Exit full screen' : 'Full screen'} onClick={fullScreen}>
        {full ? <Minimize2 size={16} /> : <Maximize2 size={16} />}
      </Button>
    </Tooltip>
  )

  const result = exp?.results.find((r) => r.id === epId)
  const scenario = ep?.scenario ?? result?.scenario ?? epId
  useTitle(scenario, ep ? `${ep.treatment} · ${ep.model}` : null, 'Replay')
  const status = result && resultStatus(result)
  // The scenario's other episodes: each treatment, model and repeat, one click away.
  const siblings = exp?.results.filter((r) => r.scenario === result?.scenario) ?? []

  return (
    <Page
      active="runs"
      bare={full}
      sidebar={
        <nav aria-label="Episodes of this scenario" className="flex min-h-0 flex-col gap-1">
          <a
            href={format({ view: 'runs', exp: exp?.key ?? expKey })}
            title={exp?.key}
            className="flex h-8 flex-none items-center gap-2 rounded-md px-2 text-fg hover:bg-hover"
          >
            <ChevronLeft size={16} />
            <span className="truncate">All runs of {exp?.name ?? expKey}</span>
          </a>
          <div className="mt-2 mb-1 px-2 text-xs font-semibold text-dim">Episodes of this scenario</div>
          <div ref={scrollFade} className="scroll-fade -mx-3 flex flex-col gap-1 overflow-auto px-3 pb-3">
            {siblings.map((r) => {
              const st = resultStatus(r)
              const here = r.id === epId
              return (
                <a
                  key={r.id}
                  href={format({ view: 'replay', exp: exp?.key ?? expKey, ep: r.id })}
                  aria-current={here ? 'page' : undefined}
                  className={cn(
                    'flex flex-none items-center gap-2 rounded-md px-2 py-1.5 hover:bg-hover',
                    here && 'bg-fg text-bg hover:bg-fg',
                    !exp?.episodes.has(r.id) && 'pointer-events-none text-mut',
                  )}
                >
                  <StatusMark status={st} />
                  <span className="min-w-0 flex-1">
                    <span className={cn('block truncate', here && 'font-semibold')}>
                      {r.treatment} · {r.model}
                      {r.repeat ? ` · r${r.repeat}` : ''}
                    </span>
                    <span className={cn('block truncate text-xs', !here && 'text-dim')}>{resultWords(r, st)}</span>
                  </span>
                </a>
              )
            })}
          </div>
        </nav>
      }
      title={
        <>
          <PageTitle>{scenario}</PageTitle>
          {source && exp && <CopyButton text={locate(source, exp, epId)} label="Copy this run's folder path" />}
          {ep && (
            <span className="truncate text-dim max-md:hidden">
              {ep.treatment} · {ep.model}
            </span>
          )}
        </>
      }
      actions={
        <>
          {result && status && (
            <span className="inline-flex items-center gap-2 whitespace-nowrap">
              <StatusMark status={status} />
              <span className="max-md:sr-only">
                {status === 'recovered' ? `Recovered in ${fmtSeconds(result.ttr)}` : resultWords(result, status)}
              </span>
            </span>
          )}
          {eventsButton}
          {fullButton}
          <Menu>
            <MenuTrigger render={<Button variant="ghost" size="icon" aria-label="More" />}>
              <Ellipsis size={16} />
            </MenuTrigger>
            <MenuContent>
              <MenuItem onClick={saveFigure} disabled={!ready}>
                Save figure as SVG
              </MenuItem>
              <MenuItem onClick={saveLayoutFile} disabled={!ready}>
                Save layout to file
              </MenuItem>
              <MenuItem onClick={loadLayoutFile} disabled={!ready}>
                Load layout from file…
              </MenuItem>
              <MenuItem onClick={resetLayout}>Reset layout</MenuItem>
              <MenuItem onClick={() => queries.invalidateQueries({ queryKey: ['episode'] })}>Reload from disk</MenuItem>
            </MenuContent>
          </Menu>
        </>
      }
    >
      {/* Full screen keeps the events column; the header's buttons move onto the canvas. */}
      <div className="relative flex h-full bg-bg">
        <div className="flex min-w-0 flex-1 flex-col">
          <div className="@container relative min-h-0 flex-1 overflow-hidden">
            {error && <div className="grid h-full place-items-center text-bad">{error}</div>}
            {!(ep && shown) && !error && (
              <div className="grid h-full place-items-center text-dim">Loading episode…</div>
            )}
            {ep && scene && shown && (
              <>
                <Canvas
                  ref={canvas}
                  ep={ep}
                  layout={shown}
                  setLayout={setLayout}
                  scene={scene}
                  now={now}
                  win={win}
                  focus={focus}
                  sel={sel}
                  setSel={setSel}
                  onEvent={(i) => seekTo(i.t, i.key)}
                  onZoom={setZoom}
                  corners={corner}
                />
                <div ref={topCorner} className="pointer-events-none absolute top-4 left-4 max-w-[calc(100%-32px)]">
                  <ServiceState ep={ep} scene={scene} now={now} />
                </div>
                {/* Hidden where it would crowd the service's state. */}
                <div ref={topRightCorner} className="absolute top-4 right-4 flex items-center gap-2">
                  <div ref={hints} className={crowded ? 'hidden' : '@max-3xl:hidden'}>
                    <KeyHints />
                  </div>
                  {full && (
                    <div className="float flex gap-1 p-1">
                      {eventsButton}
                      {fullButton}
                    </div>
                  )}
                </div>
                {/* On a narrow canvas the legend takes the whole width, so it stays short, and the zoom
                    controls hide under it: the keys and the timeline's zoom menu still zoom. */}
                {legend && (
                  <div
                    ref={bottomCorner}
                    className="absolute bottom-4 left-4 max-w-[calc(100%-88px)] @max-xl:max-w-[calc(100%-32px)]"
                  >
                    <Legend ep={ep} />
                  </div>
                )}
                <ZoomControls
                  ref={bottomRightCorner}
                  className={legend ? '@max-xl:hidden' : undefined}
                  onZoom={(f) => canvas.current?.zoom(f)}
                  onFit={() => canvas.current?.fit()}
                />
              </>
            )}
          </div>
          {ep && layout.data && (
            <Timeline
              ep={ep}
              items={items}
              onStep={step}
              zoom={zoom}
              onZoom={(f) => canvas.current?.zoom(f)}
              onFit={() => canvas.current?.fit()}
            />
          )}
        </div>
        {ep && eventsOpen && <EventsPanel ep={ep} items={items} current={current} kinds={kinds} setKinds={setKinds} />}
      </div>
      <Notice title="Layout not loaded" message={layoutProblem} onClose={() => setLayoutProblem(null)} />
    </Page>
  )
}
