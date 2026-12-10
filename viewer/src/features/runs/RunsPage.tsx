import { Filter, Play, Search, X } from 'lucide-react'
import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { isSettled, useExperiment, useExperiments, useScenarios, useTimeline } from '@/app/queries'
import { go, replace } from '@/app/route'
import { KEYS, typing } from '@/app/shortcuts'
import { useSidebar } from '@/app/sidebar'
import { useApp } from '@/app/store'
import { useTitle } from '@/app/title'
import { OrgName } from '@/components/OrgMark'
import { Page, PageTitle } from '@/components/Page'
import { StatusMark } from '@/components/StatusMark'
import { Button } from '@/components/ui/button'
import { CopyButton } from '@/components/ui/copy-button'
import { Kbd } from '@/components/ui/kbd'
import { Menu, MenuCheckboxItem, MenuContent, MenuTrigger } from '@/components/ui/menu'
import { locate, parentOf, type Experiment, type Result, type ScenarioInfo } from '@/data'
import { className, faultPlace, faultSize, isRepairable } from '@/lib/faults'
import { useNarrow } from '@/lib/narrow'
import { resultStatus, resultWords, STATUS_WORD, type Status } from '@/lib/status'
import { cn, fmtSeconds } from '@/lib/utils'
import { facts } from './about'
import { ExperimentList } from './ExperimentList'
import {
  best,
  cellOf,
  configurations,
  factors,
  scenarioColumns,
  STOP_PHRASE,
  runsIn,
  type Config,
  type Level,
  type ScenarioColumn,
  type ScenarioGroup,
  type Summary,
} from './model'
import { useRunsView } from './view'

const fmtCost = (c: number | null) =>
  c == null ? 'unknown' : c === 0 ? '$0' : c < 1 ? `$${c.toFixed(3)}` : `$${c.toFixed(2)}`
const fmtPerRun = (n: number | null) =>
  n == null ? '—' : n >= 10 ? String(Math.round(n)) : n.toFixed(1).replace(/\.0$/, '')
const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`

/** The experiment's own words, then when, how long, where and with what it ran. */
function About({ exp, scenarios }: { exp: Experiment; scenarios: Map<string, ScenarioInfo> | undefined }) {
  const timeline = useTimeline(exp).data
  const shown = facts(exp, scenarios, timeline)
  return (
    <section
      aria-label="About this experiment"
      className="@container flex-none rounded-xl border border-line bg-panel px-6 py-5 max-md:px-4"
    >
      {exp.description ? (
        <p className="m-0 max-w-[72ch] text-xl font-semibold text-pretty">{exp.description}</p>
      ) : (
        <p className="m-0 text-base text-dim">
          No description. Add one as <code className="font-mono text-sm">description</code> in the experiment’s config.
        </p>
      )}
      <dl className="m-0 mt-5 grid grid-cols-2 gap-x-5 gap-y-4 border-t border-line pt-4 @lg:grid-cols-4 @4xl:grid-cols-8">
        {shown.map((f) => (
          <div key={f.label} className="min-w-0">
            <dt className="text-xs text-dim">{f.label}</dt>
            <dd className="m-0 mt-1 text-base font-semibold wrap-break-word tabular-nums">
              {f.name ? f.value.replace(/([-.])(?=\w)/g, '$1\u200b') : f.value}
            </dd>
            {f.note && <dd className="m-0 text-xs text-dim max-md:hidden">{f.note}</dd>}
          </div>
        ))}
      </dl>
      {exp.leftOut.length > 0 && (
        <p className="m-0 mt-4 text-xs text-dim">
          {plural(exp.leftOut.length, 'episode')} left out, not in the experiment’s current plan.
        </p>
      )}
    </section>
  )
}

/** One factor on its own: each treatment (or model) over every scenario, the single best in Ink. */
function FactorTable({ title, levels }: { title: string; levels: Level[] }) {
  const top = best(levels.map((l) => ({ ...l, summary: l.summary })))
  const anyCost = levels.some((l) => l.summary.costPerRun != null)
  return (
    <section aria-label={title} className="min-w-0 rounded-xl border border-line bg-panel px-4 pt-3 pb-2">
      <table className="w-full border-collapse tabular-nums">
        <thead>
          <tr className="text-xs text-dim">
            <th className="pb-2 text-left font-semibold">{title}</th>
            <th className="pb-2 text-right font-normal" colSpan={2}>
              Recovered
            </th>
            <th className="pb-2 text-right font-normal">Median of recovered</th>
            {anyCost && <th className="pb-2 text-right font-normal">Cost per run</th>}
          </tr>
        </thead>
        <tbody>
          {levels.map((l) => (
            <tr key={l.label} className="border-t border-line">
              <th scope="row" className="py-2 pr-4 text-left font-semibold wrap-anywhere">
                {l.label}
              </th>
              <td className="py-2 text-right">
                <Pct summary={l.summary} lead={top?.label === l.label} />
              </td>
              <td className="py-2 pl-3 text-right whitespace-nowrap text-dim">
                {l.summary.recovered} of {l.summary.scored}
                {l.summary.prevented ? `, ${l.summary.prevented} prevented` : ''}
              </td>
              <td className="py-2 pl-4 text-right">{fmtSeconds(l.summary.medianTtr)}</td>
              {anyCost && <td className="py-2 pl-4 text-right">{fmtCost(l.summary.costPerRun)}</td>}
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  )
}

function Pct({ summary, lead }: { summary: Summary; lead: boolean }) {
  return (
    <span className={cn('font-semibold', lead && '-mx-1.5 rounded-sm bg-fg px-1.5 py-0.5 text-bg')}>
      {summary.pct == null ? '—' : `${summary.pct}%`}
    </span>
  )
}

/** A figure column of the configurations table: its head, its width, and the value of a row. */
interface Figure {
  key: string
  head: string
  width: number
  value: (c: Config) => React.ReactNode
  align?: 'right'
}

/** An element's width, kept up to date from the moment it mounts. */
function useWidth() {
  const [width, setWidth] = useState(0)
  const ref = useCallback((el: HTMLElement | null) => {
    if (!el) return
    setWidth(el.clientWidth)
    const ro = new ResizeObserver(() => setWidth(el.clientWidth))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  return [ref, width] as const
}

/** The heads of a group of scenario columns: the org the faults are in. */
function GroupHead({ group }: { group: ScenarioGroup }) {
  if (group.key === 'none') return <>Controls</>
  if (group.key === 'several') return <>Several orgs</>
  if (group.key === 'unknown') return <>Org not recorded</>
  if (group.key === 'unread') return <>Not read</>
  return <OrgName org={group.key} />
}

function ScenarioHeadButton({ col, open, onToggle }: { col: ScenarioColumn; open: boolean; onToggle: () => void }) {
  const { head } = col
  return (
    <button
      type="button"
      aria-expanded={open}
      aria-controls="scenario-detail"
      title={col.info.name}
      onClick={onToggle}
      onFocus={(e) => e.currentTarget.scrollIntoView({ block: 'nearest', inline: 'nearest' })}
      data-scenario-head={col.info.name}
      className={cn(
        'relative flex w-full flex-col items-start rounded-sm px-1 py-1 text-left text-xs -outline-offset-2 hover:bg-hover',
        open && 'bg-fg text-bg hover:bg-fg',
      )}
    >
      <span className="sr-only">{col.info.name}: </span>
      {head.what.map((w, i) => (
        <span key={i} className="font-semibold">
          {i ? `+ ${w}` : w}
        </span>
      ))}
      {head.where && <span className={cn(!open && 'text-dim')}>{head.where}</span>}
      {head.tell && <span className={cn(!open && 'text-dim')}>{head.tell}</span>}
      {!head.repairable && <span className={cn(!open && 'text-dim')}>not repairable</span>}
    </button>
  )
}

/**
 * Every configuration, best first, against every scenario. The configuration and its figures stay
 * pinned on the left (on a phone, only its name) while the scenario columns scroll sideways.
 */
function ConfigTable({
  configs,
  groups,
  openScenario,
  onToggle,
}: {
  configs: Config[]
  groups: ScenarioGroup[]
  openScenario: string | null
  onToggle: (name: string) => void
}) {
  const narrow = useNarrow()
  const multiModel = new Set(configs.map((c) => c.model)).size > 1
  const multiTreatment = new Set(configs.map((c) => c.treatment)).size > 1 || !multiModel
  const top = best(configs)
  const anyCost = configs.some((c) => c.summary.costPerRun !== 0 && c.summary.runs > 0)
  const anyMessages = configs.some((c) => (c.summary.messagesPerRun ?? 0) > 0)
  const anyBudget = configs.some((c) => c.summary.budgetStops > 0)
  const cols = groups.flatMap((g) => g.columns)

  // A phone pins one column, the configuration, with its model under its treatment; a desktop gives each its own.
  const identity: Figure[] = narrow
    ? [
        {
          key: 't',
          head: multiTreatment ? 'Treatment' : 'Model',
          width: 120,
          value: (c: Config) => (
            <span className="block wrap-anywhere">
              <span className="font-semibold">{multiTreatment ? c.treatment : c.model}</span>
              {multiTreatment && multiModel && <span className="block text-dim">{c.model}</span>}
            </span>
          ),
        },
      ]
    : [
        { key: 'rank', head: '', width: 32, value: (c) => <span className="text-dim">{configs.indexOf(c) + 1}</span> },
        ...(multiTreatment
          ? [
              {
                key: 't',
                head: 'Treatment',
                width: 96,
                value: (c: Config) => <span className="font-semibold wrap-anywhere">{c.treatment}</span>,
              },
            ]
          : []),
        ...(multiModel
          ? [
              {
                key: 'm',
                head: 'Model',
                width: 124,
                value: (c: Config) => (
                  <span className={cn('wrap-anywhere', !multiTreatment && 'font-semibold')}>{c.model}</span>
                ),
              },
            ]
          : []),
      ]
  const figures: Figure[] = [
    ...identity,
    {
      key: 'rec',
      head: 'Recovered',
      width: 124,
      value: (c) => (
        <span className="whitespace-nowrap">
          <Pct summary={c.summary} lead={c === top} />
          <span className="ml-3.5 text-dim">
            {c.summary.recovered} of {c.summary.scored}
            {c.summary.prevented ? `, ${c.summary.prevented} prevented` : ''}
          </span>
        </span>
      ),
    },
    {
      key: 'ttr',
      head: 'Median of recovered',
      width: 64,
      align: 'right',
      value: (c) => fmtSeconds(c.summary.medianTtr),
    },
    ...(anyCost
      ? [
          {
            key: 'cost',
            head: 'Cost',
            width: 56,
            align: 'right' as const,
            value: (c: Config) => fmtCost(c.summary.costPerRun),
          },
        ]
      : []),
    { key: 'calls', head: 'Calls', width: 36, align: 'right', value: (c) => fmtPerRun(c.summary.callsPerRun) },
    ...(anyMessages
      ? [
          {
            key: 'msg',
            head: 'Messages',
            width: 60,
            align: 'right' as const,
            value: (c: Config) => fmtPerRun(c.summary.messagesPerRun),
          },
        ]
      : []),
    ...(anyBudget
      ? [
          {
            key: 'budget',
            head: 'Budget stops',
            width: 48,
            align: 'right' as const,
            value: (c: Config) => (c.summary.budgetStops ? c.summary.budgetStops : <span className="text-dim">0</span>),
          },
        ]
      : []),
  ]
  const GAP = 12
  const lefts = figures.map((_, i) => 16 + figures.slice(0, i).reduce((a, f) => a + f.width + GAP, 0))
  // Pinned: the configuration and its figures while they leave the scenarios at least half the
  // width; with less room, the configuration alone, and the figures scroll with the scenarios.
  const [scroller, width] = useWidth()
  const allPinned = lefts.at(-1)! + figures.at(-1)!.width + GAP
  const pinned = narrow || (width > 0 && allPinned > width / 2) ? identity.length : figures.length
  const pinnedWidth = lefts[pinned - 1] + figures[pinned - 1].width + GAP
  const pin = (i: number): CSSProperties | undefined =>
    i < pinned ? { position: 'sticky', left: lefts[i] - (i === 0 ? 16 : 0), zIndex: 1 } : undefined
  const cellPad = (i: number) =>
    cn('px-0 pr-3', i === 0 && 'pl-4', i === pinned - 1 && 'border-r border-line pr-3', i === pinned && 'pl-3')
  // Wide enough for the longest head word (`Southbound`), so no word breaks.
  const sw = 76
  const firstOf = new Set(groups.map((g) => g.columns[0]?.info.name))
  const stickyBg = 'bg-panel group-hover:bg-[color-mix(in_srgb,var(--fg)_6%,var(--panel))]'

  return (
    <section aria-label="Configurations" className="flex-none overflow-hidden rounded-xl border border-line bg-panel">
      <div
        ref={scroller}
        style={{ scrollPaddingLeft: pinnedWidth }}
        role="region"
        aria-label="Configurations against scenarios"
        tabIndex={0}
        className="overflow-x-auto -outline-offset-2"
      >
        <table className="w-max min-w-full border-separate border-spacing-0 tabular-nums">
          <colgroup>
            {figures.map((f, i) => (
              <col key={f.key} style={{ width: f.width + (i === 0 ? 16 : 0) + GAP }} />
            ))}
            {cols.map((c) => (
              <col key={c.info.name} style={{ width: sw }} />
            ))}
          </colgroup>
          <thead>
            <tr className="text-xs font-semibold">
              <th
                colSpan={pinned}
                className={cn(
                  'px-4 pt-3 text-right text-dim',
                  stickyBg,
                  pinned === figures.length || 'border-r border-line',
                )}
                style={{ position: 'sticky', left: 0, zIndex: 1 }}
              >
                {cols.length > 0 && pinned === figures.length && 'Fault in'}
              </th>
              {pinned < figures.length && (
                <th colSpan={figures.length - pinned} className="px-4 pt-3 text-right text-dim">
                  Fault in
                </th>
              )}
              {groups.map((g) => (
                <th
                  key={g.key}
                  scope="colgroup"
                  colSpan={g.columns.length}
                  className="border-l border-line px-2 pt-3 text-left whitespace-nowrap"
                >
                  <GroupHead group={g} />
                </th>
              ))}
            </tr>
            <tr className="text-xs">
              {figures.map((f, i) => (
                <th
                  key={f.key}
                  scope="col"
                  className={cn(
                    'border-b border-line pb-2 align-bottom font-semibold text-dim',
                    f.align === 'right' ? 'text-right' : 'text-left',
                    cellPad(i),
                    i < pinned && stickyBg,
                  )}
                  style={pin(i)}
                >
                  {f.head}
                </th>
              ))}
              {cols.map((c) => (
                <th
                  key={c.info.name}
                  scope="col"
                  className={cn(
                    'border-b border-line px-0.5 pt-2 pb-1 align-bottom font-normal',
                    firstOf.has(c.info.name) && 'border-l',
                  )}
                >
                  <ScenarioHeadButton
                    col={c}
                    open={openScenario === c.info.name}
                    onToggle={() => onToggle(c.info.name)}
                  />
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {configs.map((c) => (
              <tr key={c.key} className="group">
                {figures.map((f, i) => {
                  const Tag = f.key === 't' || (f.key === 'm' && !multiTreatment) ? 'th' : 'td'
                  return (
                    <Tag
                      key={f.key}
                      scope={Tag === 'th' ? 'row' : undefined}
                      className={cn(
                        'border-b border-line py-3 text-left font-normal group-hover:bg-hover',
                        f.align === 'right' && 'text-right whitespace-nowrap',
                        cellPad(i),
                        i < pinned && stickyBg,
                      )}
                      style={pin(i)}
                    >
                      {f.value(c)}
                    </Tag>
                  )
                })}
                {cols.map((col) => {
                  const cell = cellOf(c, col.info.name, col.control)
                  const open = openScenario === col.info.name
                  return (
                    <td
                      key={col.info.name}
                      onClick={() => onToggle(col.info.name)}
                      className={cn(
                        'cursor-pointer border-b border-line px-2 py-2 align-middle group-hover:bg-hover',
                        firstOf.has(col.info.name) && 'border-l',
                        open && 'bg-bg',
                      )}
                    >
                      {cell ? (
                        <>
                          <span role="img" aria-label={cell.label} className="flex flex-wrap items-center gap-[3px]">
                            {cell.statuses.map((s, i) => (
                              <StatusMark key={i} status={s} />
                            ))}
                          </span>
                          {cell.words && <span className="block text-xs whitespace-nowrap text-dim">{cell.words}</span>}
                        </>
                      ) : (
                        <span className="text-xs text-dim">not run</span>
                      )}
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Legend configs={configs} cols={cols} anyCost={anyCost} anyBudget={anyBudget} />
    </section>
  )
}

function Legend({
  configs,
  cols,
  anyCost,
  anyBudget,
}: {
  configs: Config[]
  cols: ScenarioColumn[]
  anyCost: boolean
  anyBudget: boolean
}) {
  const cells = configs
    .flatMap((c) => cols.map((col) => cellOf(c, col.info.name, col.control)))
    .filter((x) => x != null)
  const several = cells.some((c) => c.runs.length > 1)
  const shown = new Set(cells.flatMap((c) => c.statuses))
  const order: Status[] = ['recovered', 'prevented', 'failed', 'partial', 'clean', 'touched', 'pending', 'invalid']
  const hasControl = cols.some((c) => c.control)
  return (
    <p className="m-0 flex flex-wrap items-center gap-x-5 gap-y-1 px-4 py-3 text-xs text-dim">
      <span>
        Best first: recovery rate, then median time to recover among runs that recovered.
        {several ? ' One mark per run, in repeat order.' : ''}
        {anyCost ? ' Cost, calls and messages are per run.' : ' Calls and messages are per run.'}
        {anyBudget ? ' Budget stops: runs that ran out of calls or tokens.' : ''}
      </span>
      {order
        .filter((st) => shown.has(st) && !(hasControl && (st === 'clean' || st === 'touched')))
        .map((st) => (
          <span key={st} className="inline-flex items-center gap-1.5">
            <StatusMark status={st} /> {STATUS_WORD[st]}
          </span>
        ))}
      {hasControl && (
        <span>
          A control (no fault): a filled mark, the agents left the network untouched; a cross, they changed it.
        </span>
      )}
    </p>
  )
}

/** Who got work, over a scenario's runs: `access by ticket in 12 of 12`. */
function wokenWords(runs: Result[]): string | null {
  const known = runs.filter((r) => r.wokenBy)
  if (!known.length) return null
  const c = new Map<string, number>()
  for (const r of known)
    for (const [org, how] of Object.entries(r.wokenBy!)) c.set(`${org} by ${how}`, (c.get(`${org} by ${how}`) ?? 0) + 1)
  if (!c.size) return `nobody, in ${known.length} of ${runs.length} runs`
  return [...c].map(([k, n]) => `${k} in ${n} of ${known.length}`).join(', ')
}

/** A scenario opened: what it is, as configured, and every run of it, each with its replay. */
function ScenarioDetail({
  exp,
  col,
  configs,
  onClose,
}: {
  exp: Experiment
  col: ScenarioColumn
  configs: Config[]
  onClose: () => void
}) {
  const { info } = col
  const runsOf = (c: Config) => runsIn(c, info.name)
  const all = configs.flatMap(runsOf)
  const revisions = new Set(all.map((r) => r.commit).filter(Boolean)).size > 1
  const woken = wokenWords(all)
  const multiModel = new Set(configs.map((c) => c.model)).size > 1
  // One card per run across, so repeats line up from one configuration to the next; with too
  // little room they wrap, and each card names its repeat.
  const reps = Math.max(1, ...configs.map((c) => runsOf(c).length))
  const [cardsRef, cardsWidth] = useWidth()
  const aligned = cardsWidth > 0 && cardsWidth >= reps * 176 + (reps - 1) * 8
  const repeatOf = (r: Result) => (revisions && r.commit ? `r${r.repeat} · ${r.commit.slice(0, 7)}` : `r${r.repeat}`)
  const heads = configs.flatMap(runsOf).length > configs.filter((c) => runsOf(c).length).length
  return (
    <section
      id="scenario-detail"
      tabIndex={-1}
      aria-label={`Scenario ${info.name}`}
      className="enter flex-none rounded-xl border border-line bg-panel outline-none"
    >
      <header className="flex items-center gap-3 border-b border-line px-4 py-3">
        <h2 className="m-0 min-w-0 flex-1 font-mono text-sm wrap-anywhere">{info.name}</h2>
        <Button aria-label="Close the scenario" onClick={onClose} className="size-8 px-0">
          <X size={16} />
        </Button>
      </header>
      <div className="grid gap-x-8 gap-y-4 p-4 xl:grid-cols-[minmax(0,20rem)_minmax(0,1fr)]">
        <div className="min-w-0">
          {info.description && <p className="m-0 mb-4 max-w-[60ch] text-base">{info.description}</p>}
          <dl className="m-0 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-2">
            {info.faults == null ? (
              <>
                <dt className="text-dim">Faults</dt>
                <dd className="m-0 text-dim">not read: no plan of this scenario could be read</dd>
              </>
            ) : info.faults.length ? (
              info.faults.map((f, i) => (
                <Fragment key={i}>
                  <dt className="text-dim">{i ? '' : info.faults!.length > 1 ? 'Faults' : 'Fault'}</dt>
                  <dd className="m-0 min-w-0">
                    <span className="font-semibold">
                      {className(f.class)}
                      {faultSize(f) && ` ${faultSize(f)}`}
                    </span>
                    {` on ${faultPlace(f)}`}
                    {f.owner && (
                      <>
                        {' in '}
                        <OrgName org={f.owner} />
                      </>
                    )}
                    {!isRepairable(f) && <span className="block text-dim">Not repairable by configuration</span>}
                    {Object.keys(f.params).length > 0 && (
                      <code className="mt-1 block font-mono text-xs wrap-anywhere text-dim">
                        {f.kind ? `${f.kind} ` : ''}
                        {JSON.stringify(f.params)}
                      </code>
                    )}
                  </dd>
                </Fragment>
              ))
            ) : (
              <>
                <dt className="text-dim">Fault</dt>
                <dd className="m-0">none: the agents should leave the network as it is</dd>
              </>
            )}
            <dt className="text-dim">Triggers</dt>
            <dd className="m-0">
              {info.triggers.length ? info.triggers.join(', ') : 'not read'}
              {info.ticketOrg && (
                <>
                  {', the ticket to '}
                  <OrgName org={info.ticketOrg} />
                </>
              )}
            </dd>
            {woken && (
              <>
                <dt className="text-dim">Got work</dt>
                <dd className="m-0">{woken}</dd>
              </>
            )}
          </dl>
        </div>
        <div className="grid min-w-0 content-start gap-x-3 gap-y-2 sm:grid-cols-[minmax(0,10rem)_minmax(0,1fr)]">
          {aligned && heads && (
            <>
              <span className="max-sm:hidden" />
              <div
                className="grid gap-2 text-xs text-dim"
                style={{ gridTemplateColumns: `repeat(${reps}, minmax(0, 1fr))` }}
                aria-hidden
              >
                {configs
                  .map(runsOf)
                  .reduce((a, b) => (b.length > a.length ? b : a), [])
                  .map((r) => (
                    <span key={r.id}>{repeatOf(r)}</span>
                  ))}
              </div>
            </>
          )}
          {configs.map((c, ci) => {
            const runs = runsOf(c)
            if (!runs.length) return null
            return (
              <Fragment key={c.key}>
                <div className="self-center wrap-anywhere">
                  <span className="font-semibold">{c.treatment}</span>
                  {multiModel && <span className="block text-dim">{c.model}</span>}
                </div>
                <div
                  ref={ci === configs.findIndex((x) => runsOf(x).length) ? cardsRef : undefined}
                  className="grid gap-2"
                  style={{
                    gridTemplateColumns: `repeat(auto-fill, minmax(max(11rem, calc((100% - ${(reps - 1) * 8}px) / ${reps})), 1fr))`,
                  }}
                >
                  {runs.map((r) => (
                    <RunCard key={r.id} exp={exp} r={r} repeat={aligned && heads ? null : repeatOf(r)} />
                  ))}
                </div>
              </Fragment>
            )
          })}
        </div>
      </div>
    </section>
  )
}

/** One run, to replay. `repeat` names it when the cards are not lined up under repeat labels. */
function RunCard({ exp, r, repeat }: { exp: Experiment; r: Result; repeat: string | null }) {
  const st = resultStatus(r)
  // The mark says recovered or not: the words say how long, or what ended it.
  const first =
    st === 'recovered'
      ? fmtSeconds(r.ttr)
      : st === 'failed' && r.stopReason
        ? (STOP_PHRASE[r.stopReason] ?? r.stopReason.replace(/_/g, ' '))
        : resultWords(r, st)
  const second = [repeat, r.costUsd != null ? fmtCost(r.costUsd) : '', `${plural(r.modelCalls, 'call')}`]
    .filter(Boolean)
    .join(' · ')
  return (
    <button
      type="button"
      className="flex min-h-10 items-center gap-3 rounded-md border border-edge bg-panel px-3 py-1.5 text-left hover:bg-hover disabled:border-line disabled:text-mut"
      onClick={() => go({ view: 'replay', exp: exp.key, ep: r.id })}
      disabled={!exp.episodes.has(r.id)}
      aria-label={`Replay ${r.treatment} on ${r.model}, repeat ${r.repeat}${r.commit ? ` at ${r.commit.slice(0, 7)}` : ''}: ${resultWords(r, st)}${st === 'failed' && r.stopReason ? `, ${first}` : ''}`}
    >
      <StatusMark status={st} />
      <span className="min-w-0 flex-1">
        <span className="block truncate">{r.error && st !== 'recovered' && st !== 'failed' ? r.error : first}</span>
        <span className="block truncate text-xs text-dim">{second}</span>
      </span>
      <Play size={16} aria-hidden />
    </button>
  )
}

/** `135 episodes: 5 scenarios × 3 treatments × 3 models × 3 repeats`. */
function shapeWords(exp: Experiment): string {
  const count = (f: (r: Result) => unknown) => new Set(exp.results.map(f)).size
  const [scenarios, treatments, models, repeats] = [
    count((r) => r.scenario),
    count((r) => r.treatment),
    count((r) => r.model),
    count((r) => r.repeat),
  ]
  const parts = [
    plural(scenarios, 'scenario'),
    treatments > 1 && plural(treatments, 'treatment'),
    models > 1 && plural(models, 'model'),
    repeats > 1 && plural(repeats, 'repeat'),
  ].filter(Boolean)
  // When the factors don't explain the total (the same episode run again, at another revision), say so.
  const cells = count((r) => [r.scenario, r.treatment, r.model, r.repeat].join('\u0000'))
  const each = exp.results.length / cells
  const again = Number.isInteger(each) && each > 1 ? `, ${each} runs of each` : ''
  return `${plural(exp.results.length, 'episode')}: ${parts.join(' × ')}${again}`
}

export function RunsPage({ expKey, scenario }: { expKey?: string; scenario?: string }) {
  const source = useApp((s) => s.source)
  const walk = useExperiments()
  const { data: experiments = [], isFetching: finding } = walk
  const settled = isSettled(walk)
  const exp = useExperiment(expKey)
  const scenarios = useScenarios(exp).data
  const [query, setQuery] = useState('')
  const { hideControls, setHideControls } = useRunsView()
  const search = useRef<HTMLInputElement>(null)
  const collapsed = useSidebar((s) => s.collapsed)
  const setCollapsed = useSidebar((s) => s.setCollapsed)
  const setDrawer = useSidebar((s) => s.setDrawer)
  const narrow = useNarrow()
  // The search box is in the sidebar: folded, it filters nothing, and searching unfolds it
  // (on a narrow screen, opens the drawer).
  const filter = collapsed && !narrow ? '' : query
  const startSearch = useCallback(() => {
    if (narrow) setDrawer(true)
    else setCollapsed(false)
    requestAnimationFrame(() => search.current?.focus())
  }, [narrow, setCollapsed, setDrawer])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // `/` filters the scenarios here; Ctrl/⌘+K is the palette, everywhere.
      if (e.key === '/' && !typing(e) && !e.metaKey && !e.ctrlKey && !e.altKey) {
        e.preventDefault()
        startSearch()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [startSearch])

  // The open scenario, kept for the experiment so a replay and back finds it open.
  const openKeys = useRunsView((s) => s.open)
  const toggle = useRunsView((s) => s.toggle)
  const expand = useRunsView((s) => s.expand)
  const prefix = exp ? `${exp.key}/` : ''
  const open = exp
    ? ([...openKeys].find((k) => k.startsWith(prefix) && !k.slice(prefix.length).includes('/'))?.slice(prefix.length) ??
      null)
    : null

  const configs = useMemo(() => (exp ? configurations(exp) : []), [exp])
  const perFactor = useMemo(() => (exp ? factors(exp) : null), [exp])
  const groups = useMemo(
    () =>
      exp ? scenarioColumns(exp, scenarios, { query: filter, hideControls, keep: scenario ?? open ?? undefined }) : [],
    [exp, scenarios, filter, hideControls, scenario, open],
  )
  const openCol = groups.flatMap((g) => g.columns).find((c) => c.info.name === open) ?? null
  useTitle(exp?.name, 'Runs')

  // A link to a scenario (`?scenario=`): open it, and bring its head and its detail into view.
  const shownKey = exp?.results.some((r) => r.scenario === scenario) && exp.key
  const clicked = useRef(false)
  useEffect(() => {
    if (!scenario || !shownKey) return
    if (clicked.current) {
      clicked.current = false
      return
    }
    expand(`${shownKey}/${scenario}`)
    requestAnimationFrame(() => {
      document
        .querySelector(`[data-scenario-head="${CSS.escape(scenario)}"]`)
        ?.scrollIntoView({ block: 'nearest', inline: 'center' })
      document.getElementById('scenario-detail')?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
    })
  }, [scenario, shownKey, expand])

  const onToggle = useCallback(
    (name: string) => {
      if (!exp) return
      const opening = open !== name
      toggle(`${exp.key}/${name}`)
      clicked.current = opening
      replace({ view: 'runs', exp: exp.key, scenario: opening ? name : undefined })
      if (opening)
        requestAnimationFrame(() => {
          const detail = document.getElementById('scenario-detail')
          detail?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
          detail?.focus({ preventScroll: true })
        })
      // Closed: back to the head that opened it, so Tab goes on from there.
      else
        requestAnimationFrame(() =>
          document.querySelector<HTMLElement>(`[data-scenario-head="${CSS.escape(name)}"]`)?.focus(),
        )
    },
    [exp, open, toggle],
  )

  return (
    <Page
      active="runs"
      rail={[{ label: 'Filter the scenarios', icon: Search, onClick: startSearch, shortcut: 'filter' }]}
      sidebar={
        <>
          <label className="mb-3 flex h-8 flex-none items-center gap-2 rounded-md border border-edge bg-bg pr-2 pl-3 text-dim focus-within:border-fg focus-within:outline-1 focus-within:outline-offset-0 focus-within:outline-fg">
            <Search size={16} />
            <input
              ref={search}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Filter scenarios"
              aria-label="Filter scenarios"
              className="min-w-0 flex-1 bg-transparent text-fg outline-none placeholder:text-dim"
            />
            <Kbd keys={[...KEYS.filter.keys]} className="text-xs" />
          </label>
          <ExperimentList experiments={experiments} exp={exp} settled={settled} />
        </>
      }
      title={
        exp && (
          <>
            <PageTitle>{exp.name}</PageTitle>
            {source && (
              <CopyButton
                text={locate(source, exp)}
                label="Copy this experiment's folder path"
                className="max-sm:hidden"
              />
            )}
            {/* Takes only the room the name leaves, and only when the header has room for both. */}
            <span className="min-w-0 flex-1 basis-0 truncate text-dim @max-md:hidden">
              {parentOf(exp.key) && `in ${parentOf(exp.key)} · `}
              {shapeWords(exp)}
            </span>
          </>
        )
      }
      actions={
        exp && (
          <Menu>
            <MenuTrigger render={<Button />}>
              <Filter size={16} />
              <span className="max-md:sr-only">Filter</span>
            </MenuTrigger>
            <MenuContent>
              <MenuCheckboxItem checked={hideControls} onCheckedChange={setHideControls}>
                Hide scenarios with no fault
              </MenuCheckboxItem>
            </MenuContent>
          </Menu>
        )
      }
      className="overflow-auto"
    >
      {exp && (
        <main key={exp.key} className="enter flex min-w-0 flex-col gap-6 p-6 max-md:gap-4 max-md:p-3">
          <About exp={exp} scenarios={scenarios} />
          {filter && (
            <p className="m-0 -mb-3 flex flex-none items-center gap-2 text-dim max-md:-mb-1">
              Scenarios matching “{filter}”
              <Button className="h-6 px-2 text-xs" onClick={() => setQuery('')}>
                Clear
              </Button>
            </p>
          )}
          {groups.length ? (
            <ConfigTable configs={configs} groups={groups} openScenario={open} onToggle={onToggle} />
          ) : (
            <div className="rounded-xl border border-line bg-panel p-8 text-center text-dim">
              {filter ? `No scenarios match “${filter}”.` : 'No scenarios to show.'}
            </div>
          )}
          {perFactor && (
            <div className="grid flex-none gap-3 min-[1200px]:grid-cols-2">
              <FactorTable title="By treatment" levels={perFactor.treatments} />
              <FactorTable title="By model" levels={perFactor.models} />
            </div>
          )}
          {openCol && (
            <ScenarioDetail exp={exp} col={openCol} configs={configs} onClose={() => onToggle(openCol.info.name)} />
          )}
        </main>
      )}
      {/* No experiment named: the first is taken once the list is whole, so the page doesn't jump. */}
      {!exp && !expKey && !settled && (
        <div className="grid h-full place-items-center p-8 text-dim">Reading the folder…</div>
      )}
      {!exp && expKey && !finding && (
        <div className="grid h-full place-items-center p-8 text-dim">No experiment “{expKey}” in this folder.</div>
      )}
    </Page>
  )
}
