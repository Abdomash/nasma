import { Collapsible } from '@base-ui/react/collapsible'
import { ArrowDownWideNarrow, ChevronRight, FlaskConical, Folder, ListFilter } from 'lucide-react'
import { useEffect, useMemo, useRef, useState, type Ref } from 'react'
import { format } from '@/app/route'
import {
  Menu,
  MenuContent,
  MenuItem,
  MenuRadioGroup,
  MenuRadioItem,
  MenuSeparator,
  MenuSubmenu,
  MenuSubmenuTrigger,
  MenuTrigger,
} from '@/components/ui/menu'
import { Tooltip } from '@/components/ui/tooltip'
import { parentOf, type Experiment } from '@/data'
import { FADE, scrollFade } from '@/lib/scrollFade'
import { cn } from '@/lib/utils'
import {
  ORACLE,
  REAL,
  buildUnits,
  dayWords,
  facetsOf,
  matches,
  metaWords,
  newestRun,
  validFilters,
  valueWords,
  type FacetValues,
  type Filters,
  type Sort,
} from './list'
import { useRunsView } from './view'

const SORT_LABEL: Record<Sort, string> = { run: 'Last run', name: 'Name' }

/** How long a folder takes to open (`duration-200` on its panel). */
const OPEN_MS = 200

const trigger =
  'flex h-6 flex-none items-center gap-1 rounded-sm px-1.5 text-xs text-fg transition-colors hover:bg-hover data-popup-open:bg-hover'

/**
 * The Runs page's list of experiments: a heading with the filter and sort menus, a line naming the
 * filters on, then a row per experiment and a folding row per folder of several.
 * `settled` is false while the folder is still being read.
 */
export function ExperimentList({
  experiments,
  exp,
  settled,
}: {
  experiments: Experiment[]
  exp?: Experiment
  settled: boolean
}) {
  const { sort, filters, openFolders, setSort, setFilters, setFolder } = useRunsView()
  const facets = useMemo(() => facetsOf(experiments), [experiments])
  // A filter means nothing once its value is gone or its facet has one value left (then its menu
  // row is gone too); judged once the whole folder is read, as the first experiments can mislead.
  const active = useMemo(() => (settled ? validFilters(filters, facets) : filters), [settled, filters, facets])
  useEffect(() => {
    if (JSON.stringify(active) !== JSON.stringify(filters)) setFilters(active)
  }, [active, filters, setFilters])

  const on = Object.keys(active).length > 0
  // The open experiment stays listed when the filters would hide it, but is not counted.
  const units = useMemo(
    () => buildUnits(experiments, sort, (e) => e === exp || matches(e, active)),
    [experiments, sort, exp, active],
  )
  const matched = useMemo(() => experiments.filter((e) => matches(e, active)).length, [experiments, active])

  // The folder holding the open experiment opens when the experiment changes and when the folder
  // first forms (once the walk finds its second experiment), and can be closed after.
  const key = exp?.key ?? ''
  const folder = parentOf(key)
  const grouped = !!folder && experiments.filter((e) => parentOf(e.key) === folder).length > 1
  useEffect(() => {
    if (grouped) setFolder(folder, true)
  }, [key, folder, grouped, setFolder])

  // The open experiment's row is brought into view once the folder is read (newer experiments found
  // later go above it) and its folder has opened: once per experiment, so a refresh leaves the list
  // where it is. Centred, clear of the faded edges, and only when it is out of view.
  const list = useRef<HTMLElement>(null)
  const shown = useRef('')
  useEffect(() => {
    if (!settled || shown.current === key) return
    const t = setTimeout(() => {
      shown.current = key
      const row = list.current?.querySelector('[aria-current="page"]')
      if (!row || !list.current) return
      const r = row.getBoundingClientRect()
      const l = list.current.getBoundingClientRect()
      if (r.top < l.top + FADE || r.bottom > l.bottom - FADE) row.scrollIntoView({ block: 'center' })
    }, OPEN_MS)
    return () => clearTimeout(t)
  }, [key, settled])

  // While a filter is on, every folder shows open, so no match hides in a closed one. That is not
  // remembered: a folder closed then stays closed only until the filters change.
  const filterKey = JSON.stringify(active)
  const [shut, setShut] = useState({ filterKey, closed: new Set<string>() })
  const closed = shut.filterKey === filterKey ? shut.closed : new Set<string>()
  const isOpen = (f: string) => openFolders.has(f) || (on && !closed.has(f))
  const toggleFolder = (f: string, open: boolean) => {
    if (on && !open) setShut({ filterKey, closed: new Set(closed).add(f) })
    setFolder(f, open)
  }

  const filterButton = useRef<HTMLButtonElement>(null)
  return (
    <>
      <div className="@container mb-1 flex h-6 flex-none items-center gap-0.5 pr-0.5 pl-2">
        <span className="min-w-0 flex-1 truncate text-xs font-semibold text-dim">Experiments</span>
        {facets.length > 0 && (
          <FilterMenu
            experiments={experiments}
            facets={facets}
            active={active}
            setFilters={setFilters}
            triggerRef={filterButton}
          />
        )}
        {experiments.length > 1 && (
          <Menu>
            <Tooltip label="Order experiments">
              <MenuTrigger className={trigger} aria-label={`Order: ${SORT_LABEL[sort]}`}>
                <ArrowDownWideNarrow size={14} />
                {/* At the narrowest sidebar only the icon, so the heading keeps its word. */}
                <span className="@max-[13rem]:hidden">{SORT_LABEL[sort]}</span>
              </MenuTrigger>
            </Tooltip>
            <MenuContent>
              <MenuRadioGroup value={sort} onValueChange={(v) => setSort(v as Sort)}>
                {(['run', 'name'] as const).map((s) => (
                  <MenuRadioItem key={s} value={s}>
                    {SORT_LABEL[s]}
                  </MenuRadioItem>
                ))}
              </MenuRadioGroup>
            </MenuContent>
          </Menu>
        )}
      </div>
      {on && (
        <div className="mb-1 flex flex-none items-baseline gap-2 px-2 text-xs text-dim">
          <span className="min-w-0 flex-1" aria-live="polite">
            {filterWords(active)} · {matched} of {experiments.length}
          </span>
          <button
            className="flex-none text-fg underline underline-offset-2"
            onClick={() => {
              setFilters({})
              filterButton.current?.focus() // the button goes with the line it is on
            }}
          >
            Clear
          </button>
        </div>
      )}
      <nav
        ref={(el) => {
          list.current = el
          return scrollFade(el)
        }}
        aria-label="Experiments"
        className="scroll-fade flex flex-col gap-1 overflow-auto pb-3"
      >
        {units.map((u) =>
          u.kind === 'experiment' ? (
            <ExperimentRow key={u.exp.key} e={u.exp} label={u.label} current={u.exp === exp} />
          ) : (
            <Collapsible.Root
              key={u.folder}
              open={isOpen(u.folder)}
              onOpenChange={(o) => toggleFolder(u.folder, o)}
              className="flex flex-none flex-col"
            >
              <Collapsible.Trigger
                title={u.folder}
                className="group flex items-start gap-2 rounded-md px-2 py-1 text-left text-fg transition-colors -outline-offset-2 hover:bg-hover"
              >
                <Folder size={16} className="mt-0.5 flex-none" />
                <span className="min-w-0 flex-1">
                  {/* Closed, it still shows it holds the open experiment. */}
                  <span
                    className={cn(
                      'block truncate',
                      exp && !isOpen(u.folder) && u.exps.includes(exp) && 'font-semibold',
                    )}
                  >
                    {u.folder}
                  </span>
                  <span className="block truncate text-xs text-dim">{folderWords(u.exps, active)}</span>
                </span>
                <ChevronRight
                  size={16}
                  className="mt-0.5 flex-none text-dim transition-transform duration-200 group-data-[panel-open]:rotate-90"
                />
              </Collapsible.Trigger>
              <Collapsible.Panel className="h-(--collapsible-panel-height) overflow-hidden transition-[height,opacity] duration-200 ease-out data-ending-style:h-0 data-ending-style:opacity-0 data-starting-style:h-0 data-starting-style:opacity-0">
                <div className="mt-1 ml-3 flex flex-col gap-1">
                  {u.exps.map((e) => (
                    <ExperimentRow key={e.key} e={e} current={e === exp} />
                  ))}
                </div>
              </Collapsible.Panel>
            </Collapsible.Root>
          ),
        )}
        {!settled && <div className="px-2 py-1 text-xs text-dim">Looking for more experiments…</div>}
      </nav>
    </>
  )
}

/** The filters on, in words: `Real models · control: onos`. */
function filterWords(active: Filters): string {
  return Object.entries(active)
    .map(([f, v]) => (v === REAL || v === ORACLE ? valueWords(v) : `${f}: ${v}`))
    .join(' · ')
}

/** A folder's second line: its newest run and how many of its experiments the filters keep. */
function folderWords(exps: Experiment[], active: Filters): string {
  const n = exps.filter((e) => matches(e, active)).length
  return `${dayWords(newestRun(exps))} · ${n} experiment${n === 1 ? '' : 's'}`
}

/** Episodes finished and valid, of all: `21 of 24`, or just `24` when all are; and in words. */
function episodeCount(e: Experiment): [string, string] {
  const done = e.results.filter((r) => r.completed && r.valid).length
  const all = e.results.length
  return done < all
    ? [`${done} of ${all}`, `${done} of ${all} episodes finished and valid`]
    : [`${all}`, `${all} episodes`]
}

/** An experiment. Alone in a folder, it is listed by the folder's name, and says its own first below. */
function ExperimentRow({ e, label, current }: { e: Experiment; label?: string; current: boolean }) {
  const [n, nWords] = episodeCount(e)
  return (
    <a
      href={format({ view: 'runs', exp: e.key })}
      title={e.description ? `${e.key}\n${e.description}` : e.key}
      aria-current={current ? 'page' : undefined}
      className={cn(
        'flex flex-none items-start gap-2 rounded-md px-2 py-1 text-fg transition-colors -outline-offset-2 hover:bg-hover',
        current && 'bg-fg text-bg outline-bg hover:bg-fg',
      )}
    >
      <FlaskConical size={16} className="mt-0.5 flex-none" />
      <span className="min-w-0 flex-1">
        <span className="flex gap-2">
          <span className={cn('min-w-0 flex-1 truncate', current && 'font-semibold')}>{label ?? e.name}</span>
          <span className="mt-0.5 flex-none text-xs" title={nWords}>
            {n}
          </span>
        </span>
        <span className={cn('block truncate text-xs', !current && 'text-dim')}>
          {label && label !== e.name ? `${e.name} · ${metaWords(e)}` : metaWords(e)}
        </span>
      </span>
    </a>
  )
}

function FilterMenu({
  experiments,
  facets,
  active,
  setFilters,
  triggerRef,
}: {
  experiments: Experiment[]
  facets: FacetValues[]
  active: Filters
  setFilters: (f: Filters) => void
  triggerRef: Ref<HTMLButtonElement>
}) {
  const n = Object.keys(active).length
  return (
    <Menu>
      <Tooltip label="Filter experiments">
        <MenuTrigger
          ref={triggerRef}
          // One width whether or not a count shows, so neither the button nor the menus it anchors move.
          className={cn(trigger, 'w-9.5')}
          aria-label={n ? `Filter experiments: ${n} on` : 'Filter experiments'}
        >
          <ListFilter size={14} />
          <span className="w-2 font-semibold">{n || ''}</span>
        </MenuTrigger>
      </Tooltip>
      <MenuContent className="w-56">
        {facets.map((f) => (
          <MenuSubmenu key={f.facet}>
            <MenuSubmenuTrigger value={active[f.facet] ? valueWords(active[f.facet]!) : 'Any'}>
              {f.facet[0].toUpperCase() + f.facet.slice(1)}
            </MenuSubmenuTrigger>
            <MenuContent sub className="w-max max-w-72">
              <Choices experiments={experiments} f={f} active={active} setFilters={setFilters} />
            </MenuContent>
          </MenuSubmenu>
        ))}
        <MenuSeparator />
        <MenuItem disabled={!n} onClick={() => setFilters({})}>
          Clear filters
        </MenuItem>
      </MenuContent>
    </Menu>
  )
}

/**
 * One filter's values. Each count is what picking it would leave, with the other filters as they
 * are, and a value that would leave nothing can't be picked. Rows keep the folder-wide order, so
 * they don't move as other filters change.
 */
function Choices({
  experiments,
  f,
  active,
  setFilters,
}: {
  experiments: Experiment[]
  f: FacetValues
  active: Filters
  setFilters: (f: Filters) => void
}) {
  const count = (v: string) => experiments.filter((e) => matches(e, { ...active, [f.facet]: v })).length
  const item = (v: string) => {
    const n = count(v)
    return (
      <MenuRadioItem key={v} value={v} count={n} disabled={!n && active[f.facet] !== v}>
        {valueWords(v)}
      </MenuRadioItem>
    )
  }
  return (
    <MenuRadioGroup value={active[f.facet] ?? ''} onValueChange={(v) => setFilters({ ...active, [f.facet]: v })}>
      <MenuRadioItem value="" count={count('')}>
        Any
      </MenuRadioItem>
      {f.kinds.map(item)}
      {f.kinds.length > 0 && <MenuSeparator />}
      {f.values.map(item)}
    </MenuRadioGroup>
  )
}
