import { QueryClientProvider } from '@tanstack/react-query'
import { FolderOpen, Play } from 'lucide-react'
import { createElement, lazy, Suspense, useEffect, useState } from 'react'
import { Mark } from '@/components/Logo'
import { useTitle } from '@/app/title'
import { Page, PageTitle } from '@/components/Page'
import { ShortcutSheet } from '@/components/ShortcutSheet'
import { Button } from '@/components/ui/button'
import { Notice } from '@/components/ui/notice'
import { TooltipProvider } from '@/components/ui/tooltip'
import { DirectorySource, HttpSource, StaticSource } from '@/data/source'
import { RunsPage } from '@/features/runs/RunsPage'
import { usePaletteHotkey } from '@/features/search/hotkey'
import { usePalette } from '@/features/search/store'
import { cn } from '@/lib/utils'
import { pickFolder, recall, remember, sourceFromDrop } from './open'
import { queryClient, showsKept, useExperiments } from './queries'
import { isDemo, replace, useRoute } from './route'
import { useApp } from './store'
import { useTheme } from './theme'

// The replay (canvas, layout, playback) loads only when an episode is opened.
// The docs (Markdown, highlighter) load only when a docs page is opened.
const DocsPage = lazy(() => import('@/features/docs/DocsPage').then((m) => ({ default: m.DocsPage })))
const ReplayPage = lazy(() => import('@/features/replay/ReplayPage').then((m) => ({ default: m.ReplayPage })))

/** The runs page before a folder is open: what to open, and how. */
function Welcome() {
  const { open, remembered } = useApp()
  const { isLoading: loading, error } = useExperiments()
  // Reading last visit's folder again needs a click: the browser asks only on a user gesture.
  const reopen = async () => {
    const state = await remembered?.requestPermission({ mode: 'read' }).catch(() => 'denied')
    if (remembered && state === 'granted') open(new DirectorySource(remembered))
  }
  useTitle('Runs')
  return (
    <Page active="runs" title={<PageTitle>Runs</PageTitle>} className="grid place-items-center overflow-auto p-8">
      <div className="flex w-full max-w-md flex-col items-center gap-4 rounded-xl border border-dashed border-edge bg-panel p-10 text-center">
        <Mark className="size-10 text-fg" />
        <h2 className="m-0 text-xl font-semibold">Open your NASMA runs</h2>
        <p className="m-0 text-dim">
          Drop a runs folder here, or an experiment or episode folder. Files stay on your computer.
        </p>
        {remembered && (
          <Button variant="primary" disabled={loading} onClick={reopen}>
            <FolderOpen size={16} />
            Reopen {remembered.name}
          </Button>
        )}
        <Button
          variant={remembered ? 'default' : 'primary'}
          disabled={loading}
          onClick={async () => {
            const s = await pickFolder()
            if (s) open(s)
          }}
        >
          <FolderOpen size={16} />
          {loading ? 'Reading…' : 'Open folder'}
        </Button>
        <p className="m-0 text-dim">No runs yet? Replay one the site ships with.</p>
        <Button onClick={() => (location.hash = DEMO)}>
          <Play size={16} />
          Watch the demo
        </Button>
        {error && <p className="m-0 text-bad">{error.message}</p>}
        <a href="#/docs" className="underline decoration-edge underline-offset-4 hover:decoration-fg">
          Read the docs
        </a>
      </div>
    </Page>
  )
}

/** The route that opens the demo the site ships (`StaticSource`) and replays its first episode. */
const DEMO = '#/demo'

/** Open the demo for a link into it (`#/demo/x/...`), or for `#/demo` replay its first episode. */
async function openDemo() {
  if (!isDemo()) return
  const open = useApp.getState().source
  const demo = open instanceof StaticSource ? open : new StaticSource('demo', 'demo')
  if (location.hash !== DEMO) {
    if (open !== demo) useApp.getState().open(demo, false)
    return
  }
  const { experiment, episode, t } = await demo.start()
  useApp.getState().open(demo, false)
  replace({ view: 'replay', exp: experiment, ep: episode, t })
}

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <Shell />
    </QueryClientProvider>
  )
}

function Shell() {
  const route = useRoute()
  useTheme()
  const { source, open } = useApp()
  const experiments = useExperiments()
  const [dragging, setDragging] = useState(false)
  // The palette loads when the browser is idle, or on the first open; Ctrl/⌘+K is always listened for.
  usePaletteHotkey()
  const Palette = usePalette((s) => s.Palette)
  // A refresh that failed keeps the list it read before, so it says why it did not change.
  const [seen, setSeen] = useState<Error | null>(null)
  const failed = experiments.data && !showsKept(experiments.data) ? experiments.error : null

  // `#/demo` or a link into it, on load or followed later, opens the demo in place of any folder.
  useEffect(() => {
    const follow = () => void openDemo()
    follow()
    window.addEventListener('hashchange', follow)
    return () => window.removeEventListener('hashchange', follow)
  }, [])

  // On load: in development, the repository's runs/; else the folder open last time, at once if
  // the browser still lets it be read, or a click away (Welcome) if it asks first.
  useEffect(() => {
    if (isDemo()) return
    void (async () => {
      const dev = import.meta.env.DEV && new HttpSource('/__runs', 'runs')
      if (dev && (await dev.list('')).length) return useApp.getState().open(dev, false)
      const h = await recall()
      const state = await h?.queryPermission({ mode: 'read' })
      if (state === 'denied') remember(null)
      if (!h || useApp.getState().source) return
      if (state === 'granted') useApp.getState().open(new DirectorySource(h), false)
      else if (state === 'prompt') useApp.setState({ remembered: h })
    })()
  }, [])

  return (
    <TooltipProvider delay={400}>
      <div
        className={cn('h-full', dragging && 'outline-2 -outline-offset-8 outline-fg/40 outline-dashed')}
        onDragOver={(e) => {
          e.preventDefault()
          setDragging(true)
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={async (e) => {
          e.preventDefault()
          setDragging(false)
          const s = await sourceFromDrop(e.dataTransfer)
          if (s) open(s)
        }}
      >
        <Suspense fallback={<div className="grid h-full place-items-center text-dim">Loading…</div>}>
          {route.view === 'docs' ? (
            <DocsPage route={route} />
          ) : !source || !experiments.data || (experiments.error && showsKept(experiments.data)) ? (
            // A walk that failed shows why, not the folder as it was last time.
            <Welcome />
          ) : route.view === 'replay' ? (
            <ReplayPage key={`${route.exp}/${route.ep}`} route={route} />
          ) : (
            <RunsPage expKey={route.exp} scenario={route.scenario} />
          )}
        </Suspense>
        <Notice
          title="Not refreshed"
          message={failed && failed !== seen ? failed.message : null}
          onClose={() => setSeen(failed)}
        />
        <ShortcutSheet />
        {/* createElement: the component comes from the store, the same one from its load on. */}
        {Palette && createElement(Palette)}
      </div>
    </TooltipProvider>
  )
}
