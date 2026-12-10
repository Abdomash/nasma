import { QueryClient, queryOptions, skipToken, useQuery } from '@tanstack/react-query'
import { byKey, findExperiment, indexSource, loadEpisode, loadScenarios, loadTimeline, type Experiment } from '@/data'
import { keepWalk, lastWalk } from '@/data/kept'
import type { Source } from '@/data/source'
import type { Episode, Topology } from '@/data/types'
import { autoLayout } from '@/features/replay/autolayout'
import { layoutId, noAgents, savedLayout, type Layout } from '@/features/replay/layout'
import { registerOrgs } from '@/lib/orgs'
import { parse } from './route'
import { useApp } from './store'

/** Runs are local files: read once and keep, until the user reloads or opens another folder. */
export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: Infinity,
      gcTime: 30 * 60_000,
      retry: false,
      refetchOnWindowFocus: false,
      refetchOnReconnect: false,
    },
  },
})

/**
 * The experiments in the open folder. They are shown as they are found: the first walk puts each
 * batch in the cache while the query is still fetching (`isFetching` says the list may still grow);
 * a refresh keeps the list until its walk is done.
 */
export const experimentsKey = (sourceId: number) => ['experiments', sourceId]

/** The walk of the open folder, as `useExperiments` asks for it. */
export const experimentsQuery = (source: Source | null, sourceId: number) => {
  const queryKey = experimentsKey(sourceId)
  return queryOptions({
    queryKey,
    enabled: !!source,
    queryFn: async ({ signal }) => {
      const found = (xs: Experiment[]) => void queryClient.setQueryData(queryKey, xs)
      // A refresh keeps the list it shows until the walk is done.
      const shown = queryClient.getQueryData(queryKey)
      // A reload shows what the folder held last time, and each experiment the walk finds takes
      // the place of its kept copy as it comes.
      const last = shown ? undefined : await lastWalk(source!)
      if (last) found(last)
      const onFound = last
        ? (xs: Experiment[]) => {
            const fresh = new Set(xs.map((x) => x.key))
            found([...xs, ...last.filter((x) => !fresh.has(x.key))].sort((a, b) => byKey(a.key, b.key)))
          }
        : shown
          ? undefined
          : found
      // The experiment the page opened on is read first.
      const route = parse(globalThis.location?.hash ?? '')
      const first = 'exp' in route ? route.exp : undefined
      const kept = last && new Map(last.map((x) => [x.key, x]))
      const experiments = await indexSource(source!, { onFound, signal, first, kept }).catch((e: unknown) => {
        // The browser's own words for a folder that is gone do not name it.
        if ((e as Error)?.name !== 'NotFoundError') throw e
        throw new Error(`Could not read “${source!.label}”. It may have moved or been deleted.`)
      })
      if (!experiments.length)
        throw new Error(
          `No NASMA runs found in “${source!.label}”. Open a runs/ folder, an experiment folder, or an episode folder.`,
        )
      // Kept when the page is idle (see `keepWalk`).
      void keepWalk(source!, experiments)
      return experiments
    },
  })
}

export function useExperiments() {
  const { source, sourceId } = useApp()
  return useQuery(experimentsQuery(source, sourceId))
}

/**
 * Read the open folder again: the experiments now, the scenario titles in view now and the rest
 * when next shown, episodes when next opened (one open now stays as it is).
 */
export async function refresh(sourceId: number) {
  void queryClient.invalidateQueries({ queryKey: ['episode', sourceId], refetchType: 'none' })
  // Titles after the walk, so they are read from the experiments as they now are.
  await queryClient.invalidateQueries({ queryKey: experimentsKey(sourceId) })
  await queryClient.invalidateQueries({ queryKey: ['scenarios', sourceId] })
  await queryClient.invalidateQueries({ queryKey: ['timeline', sourceId] })
}

/** Whether the list shown is the folder's last walk (or part of it), being checked. */
export const showsKept = (xs: Experiment[] | undefined) => !!xs?.some((x) => x.kept)

/**
 * Whether the list is whole, so the first experiment can be taken and the open one scrolled to: the
 * walk is done, or the folder's last walk (whole, as it was last time) shows while it runs.
 */
export const isSettled = (q: { isFetching: boolean; data?: Experiment[] }) =>
  !q.isFetching || showsKept(q.data)

/** The experiment a route names by its key (or, from an older link, its name); with none, the first. */
export function useExperiment(key: string | undefined): Experiment | undefined {
  const q = useExperiments()
  return q.data && findExperiment(q.data, key, isSettled(q))
}

/**
 * What an experiment's scenarios and timeline are read from: they are read again when it changes
 * (the walk found it different from the kept walk), not when it is only read again unchanged. Its
 * index files change with any new row or launch, and the counts catch a new folder and an episode
 * whose summary came before its row.
 */
const shape = (exp: Experiment | undefined) =>
  exp &&
  `${exp.stamps}/${exp.episodes.size}/${exp.results.filter((r) => r.seconds != null).length}`

/** What an experiment showed before it changed, until it is read again: never another experiment's. */
const sameExperiment =
  (exp: Experiment | undefined) =>
  <T,>(previous: T | undefined, query?: { queryKey: readonly unknown[] }): T | undefined =>
    query?.queryKey[2] === exp?.key ? previous : undefined

/** Scenario titles, read from each scenario's first episode header. */
export const scenariosQuery = (source: Source | null, sourceId: number, exp: Experiment | undefined) =>
  queryOptions({
    queryKey: ['scenarios', sourceId, exp?.key, shape(exp)],
    placeholderData: sameExperiment(exp),
    enabled: !!source && !!exp,
    // The experiment as the latest walk found it, not as it was when this query was set up.
    queryFn: () =>
      loadScenarios(
        source!,
        queryClient.getQueryData<Experiment[]>(experimentsKey(sourceId))?.find((x) => x.key === exp!.key) ?? exp!,
      ),
  })

export function useScenarios(exp: Experiment | undefined) {
  const { source, sourceId } = useApp()
  return useQuery(scenariosQuery(source, sourceId, exp))
}

/** When each episode of one experiment started, for its header: read only for the experiment on screen. */
export function useTimeline(exp: Experiment | undefined) {
  const { source, sourceId } = useApp()
  return useQuery({
    queryKey: ['timeline', sourceId, exp?.key, shape(exp)],
    placeholderData: sameExperiment(exp),
    enabled: !!source && !!exp,
    queryFn: ({ signal }) =>
      loadTimeline(
        source!,
        queryClient.getQueryData<Experiment[]>(experimentsKey(sourceId))?.find((x) => x.key === exp!.key) ?? exp!,
        signal,
      ),
  })
}

const episodeKey = (sourceId: number, exp: Experiment | undefined, id: string | undefined) => [
  'episode',
  sourceId,
  exp?.key,
  id,
]

export function useEpisode(exp: Experiment | undefined, id: string) {
  const { source, sourceId } = useApp()
  return useQuery({
    queryKey: episodeKey(sourceId, exp, id),
    // Read once the walk has read its experiment, not from the kept walk: the replay draws its
    // recovery from the row, and the episode may be newer than the kept walk.
    enabled: !!source && !!exp && !exp.kept,
    queryFn: async () => {
      const ep = await loadEpisode(source!, exp!, id)
      registerOrgs(ep.topology.orgs)
      return ep
    },
  })
}

/** An episode already loaded (by the replay), never read for this: undefined until it is. */
export function useLoadedEpisode(exp: Experiment | undefined, id: string | undefined): Episode | undefined {
  const { sourceId } = useApp()
  return useQuery<Episode>({ queryKey: episodeKey(sourceId, exp, id), queryFn: skipToken }).data
}

export const layoutKey = (topo: Topology) => ['layout', layoutId(topo)]

/** The user's saved layout for this topology, else an automatic one. */
export function useLayout(topo: Topology | undefined) {
  return useQuery({
    queryKey: topo ? layoutKey(topo) : ['layout'],
    enabled: !!topo,
    queryFn: async (): Promise<Layout> =>
      savedLayout(topo!) ?? { devices: autoLayout(topo!), agents: noAgents(), frames: {} },
  })
}
