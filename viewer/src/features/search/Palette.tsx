import { Dialog } from '@base-ui/react/dialog'
import { useQuery } from '@tanstack/react-query'
import { ChevronRight, CornerDownLeft, Search, X } from 'lucide-react'
import { useEffect, useMemo, useRef, useState, type RefObject } from 'react'
import { useExperiment, useLoadedEpisode } from '@/app/queries'
import { go, parse, useRoute } from '@/app/route'
import { useApp } from '@/app/store'
import { StatusMark } from '@/components/StatusMark'
import { Kbd } from '@/components/ui/kbd'
import { copyText } from '@/lib/useCopy'
import { cn } from '@/lib/utils'
import { MOD_KEY } from '@/app/sidebar'
import { episodeProvider } from './episode'
import { highlight } from './highlight'
import { docsIndex, isK } from './hotkey'
import { fmtFilter, joinQuery, resolve, type Filter } from './query'
import { snippet } from './snippet'
import { usePalette } from './store'
import { useRunsIndex } from './useRunsIndex'
import {
  collect,
  docsProvider,
  modesOf,
  nextMode,
  pushRecent,
  readRecent,
  rows as layout,
  runsProvider,
  scope,
  type Row,
} from './model'

const PLACEHOLDER = {
  all: 'Search docs and runs',
  docs: 'Search the docs',
  runs: 'Search the runs, or filter: status: model: fault: …',
  episode: 'Search this episode’s events, or go to a time: 90, 1:30',
}

const absolute = (href: string) => location.href.split('#')[0] + href

/**
 * The ⌘K palette: the docs and the runs (on a replay, its events too), one list grouped by kind,
 * the group the current view is about first. A first `#`, `@` or (on a replay) `:` scopes the query (a
 * chip; Backspace removes it), and `key:value` tokens filter the runs (chips too). Its body is there only while it is open.
 */
export function Palette() {
  const { open, mode, q, set, close } = usePalette()
  const input = useRef<HTMLInputElement>(null)
  return (
    <Dialog.Root
      open={open}
      onOpenChange={(o, details) => {
        if (o) return
        // Esc clears the query (and the scope) first, then closes.
        if (details.reason === 'escape-key' && (q || mode !== 'all')) set('all', '')
        else close()
      }}
    >
      <Dialog.Portal>
        <Dialog.Backdrop className="fixed inset-0 z-40 bg-black/40 backdrop-blur-[2px] transition-opacity duration-200 data-ending-style:opacity-0 data-starting-style:opacity-0" />
        <Dialog.Popup
          initialFocus={input}
          className={cn(
            'float fixed top-[12vh] left-1/2 z-50 flex max-h-[70vh] w-[min(680px,calc(100vw-32px))] -translate-x-1/2 flex-col overflow-hidden outline-none',
            'transition-[opacity,scale,translate] duration-200 ease-out data-ending-style:-translate-y-1 data-ending-style:scale-[0.98] data-ending-style:opacity-0 data-starting-style:-translate-y-1 data-starting-style:scale-[0.98] data-starting-style:opacity-0',
            // A phone: the whole screen, the keyboard below.
            'max-sm:inset-0 max-sm:top-0 max-sm:h-dvh max-sm:max-h-none max-sm:w-full max-sm:translate-x-0 max-sm:rounded-none max-sm:border-0',
          )}
        >
          <Dialog.Title className="sr-only">Search</Dialog.Title>
          <PaletteBody input={input} />
        </Dialog.Popup>
      </Dialog.Portal>
    </Dialog.Root>
  )
}

function PaletteBody({ input }: { input: RefObject<HTMLInputElement | null> }) {
  const { mode: asked, q, set, close } = usePalette()
  const route = useRoute()
  const folder = !!useApp((s) => s.source)
  const runs = useRunsIndex()
  const replay = route.view === 'replay' ? route : undefined
  const exp = useExperiment(replay?.exp)
  const ep = useLoadedEpisode(exp, replay?.ep)
  const docs = useQuery(docsIndex).data
  const [recent] = useState(readRecent)
  const list = useRef<HTMLDivElement>(null)

  const view = route.view
  // `:` left behind by leaving the replay with the palette open searches everything instead.
  const mode = asked === 'episode' && view !== 'replay' ? 'all' : asked
  // What was picked and opened under this query (the selected row by its id, not its place: the
  // runs index fills in as the folder is read and moves the rows); typing starts afresh.
  const key = `${mode}\n${q}`
  const [ui, setUi] = useState<{ key: string; sel?: string; expanded?: string; unfolded?: string; said?: string }>({
    key,
  })
  const cur = ui.key === key ? ui : { key }
  const patch = (next: Omit<typeof ui, 'key'>) => setUi({ ...cur, ...next })

  const providers = useMemo(
    () => [
      docsProvider(docs),
      ...(folder ? [runsProvider(runs)] : []),
      // Its links name the experiment by its key, whatever the URL called it.
      ...(ep && exp && replay ? [episodeProvider(ep, { ...replay, exp: exp.key })] : []),
    ],
    [docs, folder, runs, ep, exp, replay],
  )
  const { groups, partial, suggestion, parsed } = useMemo(
    () => collect(providers, view, mode, q, recent),
    [providers, view, mode, q, recent],
  )
  const sections = layout(groups, cur.expanded, cur.unfolded)
  const shown = sections.flatMap((s) => s.rows)
  const at = Math.max(
    0,
    shown.findIndex((r) => r.id === cur.sel),
  )
  const sel = shown.at(at)
  const move = (dir: 1 | -1) => shown.length && patch({ sel: shown[(at + dir + shown.length) % shown.length].id })
  const count = groups.reduce((n, g) => n + (g.aux ? 0 : g.items.length), 0)
  // Tab takes the selected completion, else the first one; with none it switches the scope.
  const completion =
    sel?.type === 'item' && sel.item.complete != null
      ? sel
      : shown.find((r) => r.type === 'item' && r.item.complete != null)
  // The box (`parsed.rest`) holds the words; the facet filters before them are chips.
  // A chip says the value it stands for when there is one (`model:haik` is `model:haiku-5.5`).
  const shownAs = (f: Filter) => {
    const vs = runs ? [...resolve(runs.values(f.key).keys(), f.value)] : []
    return vs.length === 1 ? { ...f, value: vs[0] } : f
  }
  /** A click on a button here leaves the typing where it was. */
  const refocus = (f: () => void) => {
    f()
    input.current?.focus()
  }

  useEffect(() => {
    list.current?.querySelector('[data-sel]')?.scrollIntoView({ block: 'nearest' })
  }, [at, q, mode])

  const activate = (r: Row | undefined, how: 'open' | 'tab' | 'copy' = 'open') => {
    if (!r) return
    if (r.type === 'more') return patch({ expanded: r.group })
    const it = r.item
    if (it.complete != null) return set(mode, it.complete)
    if (how === 'copy') {
      if (it.href) void copyText(absolute(it.href)).then((ok) => patch({ said: ok ? 'Link copied' : 'Copy failed' }))
      return
    }
    if (how === 'tab') {
      if (it.href) window.open(absolute(it.href), '_blank', 'noopener')
      return
    }
    if (providers.find((p) => p.id === it.group)?.get) pushRecent(it.id)
    close()
    // An action first: an event's link is for elsewhere; here, picking it seeks.
    if (it.run) it.run()
    else if (it.href) go(parse(it.href))
  }

  const onKey = (e: React.KeyboardEvent<HTMLInputElement>) => {
    const ctrl = e.ctrlKey && !e.metaKey && !e.altKey
    const box = parsed.rest
    const atEnd = e.currentTarget.selectionStart === box.length
    if (e.key === 'ArrowDown' || (ctrl && e.key === 'n')) move(1)
    else if (e.key === 'ArrowUp' || (ctrl && e.key === 'p')) move(-1)
    else if (e.key === 'Enter') activate(sel, e.metaKey || e.ctrlKey ? 'tab' : e.shiftKey ? 'copy' : 'open')
    else if (e.key === 'Backspace' && !box && atEnd && parsed.filters.length)
      set(mode, joinQuery(parsed.filters.slice(0, -1), ''))
    else if (e.key === 'Backspace' && !q && mode !== 'all' && atEnd) set('all', '')
    else if (e.key === 'Tab' && !e.shiftKey && completion) activate(completion)
    else if (e.key === 'Tab') set(nextMode(mode, e.shiftKey ? -1 : 1, view), q)
    else if (e.key === 'ArrowRight' && atEnd && sel?.type === 'item' && sel.more) patch({ unfolded: sel.item.id })
    else if (e.key === 'ArrowLeft' && atEnd && cur.unfolded) {
      const parent = shown.find((r) => r.type === 'item' && !r.child && r.item.id === cur.unfolded)
      patch({ sel: parent?.id, unfolded: undefined })
    } else if (isK(e) && (e.metaKey || e.ctrlKey)) e.currentTarget.select()
    else return
    e.preventDefault()
    e.stopPropagation()
  }

  const modes = modesOf(view)
  const chip = modes.find((m) => m.id === mode)
  // The runs index builds on the first open after the folder is read (or read again); the docs don't wait.
  const indexing = folder && !runs && (mode === 'runs' || mode === 'all')
  const notice =
    !folder && mode === 'runs'
      ? 'Open a runs folder to search its runs'
      : mode === 'episode' && !ep
        ? 'Loading this episode…'
        : indexing && mode === 'runs'
          ? 'Indexing runs…'
          : undefined
  // "No results" only once what was asked for is there to search (the docs load on the first open).
  const ready = !notice && (!!docs || mode === 'episode')
  const listId = 'palette-list'
  const optId = (r: Row) => `palette-opt-${shown.indexOf(r)}`

  return (
    <>
      <label className="flex h-13 flex-none items-center gap-2 border-b border-line px-4 text-dim">
        <Search size={18} className="flex-none" />
        {chip && (
          <Chip
            label={chip.label}
            remove={`Search everything, not only ${chip.label.toLowerCase()}`}
            onRemove={() => refocus(() => set('all', q))}
          />
        )}
        <span id="palette-filters" className="sr-only">
          {parsed.filters.length ? `Filters: ${parsed.filters.map((f) => fmtFilter(shownAs(f))).join(', ')}` : ''}
        </span>
        {parsed.filters.map((f, i) => (
          <Chip
            key={i}
            mono
            label={fmtFilter(shownAs(f)).replace(/^-/, '−')}
            remove={`Remove the filter ${fmtFilter(f)}`}
            onRemove={() => refocus(() => set(mode, joinQuery(parsed.filters.toSpliced(i, 1), parsed.rest)))}
          />
        ))}
        <input
          ref={input}
          value={parsed.rest}
          role="combobox"
          aria-label="Search"
          aria-expanded={shown.length > 0}
          aria-controls={listId}
          // The chips, read with the box (its label is only "Search").
          aria-describedby={parsed.filters.length ? 'palette-filters' : undefined}
          aria-activedescendant={sel ? optId(sel) : undefined}
          aria-autocomplete="list"
          autoComplete="off"
          spellCheck={false}
          onChange={(e) => {
            const s = scope(mode, e.target.value, view)
            set(s.mode, joinQuery(parsed.filters, s.q))
          }}
          onKeyDown={onKey}
          placeholder={parsed.filters.length ? '' : mode === 'all' && !folder ? 'Search the docs' : PLACEHOLDER[mode]}
          className="min-w-0 flex-1 bg-transparent text-sm text-fg outline-none placeholder:text-dim"
        />
        <Dialog.Close className="rounded-md bg-hover px-1.5 py-0.5 text-xs text-dim hover:text-fg">Esc</Dialog.Close>
      </label>

      <div ref={list} className="scroll min-h-0 flex-1 overflow-auto p-2">
        {notice && <div className="px-3 py-8 text-center text-dim">{notice}</div>}
        {q.trim() && !shown.length && ready && (
          <div className="px-3 py-8 text-center text-dim">
            No results for “{q}”
            {suggestion && (
              <>
                {' '}
                · Did you mean{' '}
                <button className="text-fg underline underline-offset-2" onClick={() => set(mode, suggestion)}>
                  {suggestion}
                </button>
                ?
              </>
            )}
          </div>
        )}
        {indexing && mode === 'all' && <div className="px-3 pt-1 pb-2 text-xs text-dim">Indexing runs…</div>}
        {partial && (
          <div className="px-3 pt-1 pb-2 text-xs text-dim">Nothing has every word: showing what has some</div>
        )}
        {/* The messages above sit outside the listbox: it holds options and their groups only. */}
        <div id={listId} role="listbox" aria-label="Results">
          {sections.map(({ group, rows }) => (
            <div key={group.id} role="group" aria-labelledby={`palette-h-${group.id}`} className="mb-1">
              <div id={`palette-h-${group.id}`} className="px-3 pt-2 pb-1 text-xs font-semibold text-dim">
                {group.label}
              </div>
              {rows.map((row) => (
                <RowView
                  key={row.id}
                  row={row}
                  id={optId(row)}
                  selected={row === sel}
                  unfolded={row.type === 'item' && cur.unfolded === row.item.id}
                  onHover={() => patch({ sel: row.id })}
                  onPick={(how) => activate(row, how)}
                  onUnfold={(id) => patch({ unfolded: cur.unfolded === id ? undefined : id })}
                />
              ))}
            </div>
          ))}
        </div>
      </div>

      <div className="flex flex-none items-center gap-4 border-t border-line px-4 py-2 text-xs whitespace-nowrap text-dim max-sm:hidden">
        <span>
          <Kbd keys={['↑', '↓']} /> move
        </span>
        <span>
          <Kbd keys={['↵']} /> open
        </span>
        <span>
          <Kbd keys={[MOD_KEY, '↵']} /> new tab
        </span>
        <span>
          <Kbd keys={['⇧', '↵']} /> copy link
        </span>
        {completion && (
          <span>
            <Kbd keys={['Tab']} /> complete
          </span>
        )}
        <span className="flex-1" />
        {modes.map((m) => (
          <button
            key={m.id}
            type="button"
            tabIndex={-1}
            onClick={() => refocus(() => set(mode === m.id ? 'all' : m.id, q))}
            className={cn('rounded-sm px-1 hover:text-fg', mode === m.id && 'text-fg')}
          >
            <kbd className="font-semibold">{m.prefix}</kbd> {m.label.toLowerCase()}
          </button>
        ))}
      </div>
      <div role="status" aria-live="polite" className="sr-only">
        {cur.said ||
          (!q.trim() ? '' : count ? `${count} results` : shown.length ? `${shown.length} completions` : 'No results')}
      </div>
    </>
  )
}

/** The scope, or a filter, before the box: a click on its × takes it away. */
function Chip({ label, remove, onRemove, mono }: { label: string; remove: string; onRemove(): void; mono?: boolean }) {
  return (
    <span
      className={cn(
        'flex h-6 flex-none items-center gap-1 rounded-sm bg-hover pr-1 pl-2 text-xs text-fg',
        mono ? 'font-mono' : 'font-semibold',
      )}
    >
      {label}
      <button
        type="button"
        tabIndex={-1}
        aria-label={remove}
        onClick={onRemove}
        className="grid size-4 place-items-center rounded-sm hover:bg-press"
      >
        <X size={12} />
      </button>
    </span>
  )
}

function RowView({
  row,
  id,
  selected,
  unfolded,
  onHover,
  onPick,
  onUnfold,
}: {
  row: Row
  id: string
  selected: boolean
  unfolded: boolean
  onHover(): void
  onPick(how: 'open' | 'tab'): void
  onUnfold(id: string): void
}) {
  const base = 'flex w-full cursor-pointer items-start gap-3 rounded-lg px-3 py-2 text-left'
  if (row.type === 'more')
    return (
      <div
        id={id}
        role="option"
        aria-selected={selected}
        data-sel={selected ? '' : undefined}
        onMouseMove={onHover}
        onClick={() => onPick('open')}
        className={cn(base, 'pl-10 text-dim', selected && 'bg-hover text-fg')}
      >
        Show all {row.n}
      </div>
    )
  const { item: it, child, more = 0 } = row
  const Icon = it.icon
  return (
    <div
      id={id}
      role="option"
      aria-selected={selected}
      data-sel={selected ? '' : undefined}
      onMouseMove={onHover}
      onClick={(e) => onPick(e.metaKey || e.ctrlKey ? 'tab' : 'open')}
      className={cn(base, child && 'pl-9', selected && 'bg-hover')}
    >
      <span className="mt-0.5 grid h-5 w-4 flex-none place-items-center text-dim">
        {it.status ? <StatusMark status={it.status} /> : Icon && <Icon size={16} />}
      </span>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm text-fg">
          <span className={cn(it.mono && 'font-mono')}>{highlight(it.title, it.terms)}</span>
          {it.crumb && <span className="text-dim"> · {it.crumb}</span>}
        </span>
        {it.body && it.terms.length > 0 && (
          <span className="mt-0.5 line-clamp-2 block text-sm text-dim">
            {highlight(snippet(it.body, it.terms), it.terms)}
          </span>
        )}
      </span>
      {more > 0 && (
        // Out of the Tab order: inside an option, → is the keyboard's way to unfold.
        <button
          tabIndex={-1}
          aria-label={`Show ${more} more matches on this page`}
          onClick={(e) => {
            e.stopPropagation()
            onUnfold(it.id)
          }}
          className="mt-0.5 flex flex-none items-center gap-0.5 rounded-sm px-1.5 text-xs text-dim hover:bg-hover hover:text-fg"
        >
          {more + 1} matches
          <ChevronRight size={14} className={cn('transition-transform duration-150', unfolded && 'rotate-90')} />
        </button>
      )}
      {it.meta && <span className="mt-0.5 flex-none text-xs text-dim tabular-nums">{it.meta}</span>}
      {selected && !more && <CornerDownLeft size={14} className="mt-1 flex-none text-dim" />}
    </div>
  )
}
