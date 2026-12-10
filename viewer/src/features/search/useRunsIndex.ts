import { hashKey, queryOptions, useQueries, useQuery, type QueryState } from '@tanstack/react-query'
import { queryClient, scenariosQuery, useExperiments } from '@/app/queries'
import { useApp } from '@/app/store'
import type { Experiment } from '@/data'
import { createRunsIndex, type RunsIndex } from './runs'

/**
 * The runs index over a folder's walk (`walk`, the experiments query's state), with the scenario
 * titles read so far (`titles`, when each was read): built a chunk at a time once the walk is done,
 * again when the folder is refreshed or a scenario's titles are read. One is kept, the latest.
 */
export const runsIndexQuery = (
  sourceId: number,
  walk: Pick<QueryState<Experiment[]>, 'data' | 'dataUpdatedAt' | 'fetchStatus'>,
  titles: number[],
) =>
  queryOptions({
    queryKey: ['runs-index', sourceId, walk.dataUpdatedAt, titles],
    enabled: !!walk.data && walk.fetchStatus !== 'fetching',
    gcTime: Infinity,
    // While a new one builds, the last one for this folder serves.
    placeholderData: (last: RunsIndex | undefined, lastQuery) =>
      lastQuery?.queryKey[1] === sourceId ? last : undefined,
    queryFn: async ({ queryKey }) => {
      const xs = walk.data!
      const read = xs.flatMap((x) => {
        const t = queryClient.getQueryData(scenariosQuery(null, sourceId, x).queryKey)
        return t ? [[x.key, t] as const] : []
      })
      const index = await createRunsIndex(xs, new Map(read))
      const now = hashKey(queryKey)
      // Only unwatched ones: one still building or shown has an observer and stays.
      queryClient.removeQueries({ queryKey: ['runs-index'], type: 'inactive', predicate: (q) => q.queryHash !== now })
      return index
    },
  })

/** The open folder's runs index, kept between opens of the palette. Never reads scenario titles itself. */
export function useRunsIndex(): RunsIndex | undefined {
  const { source, sourceId } = useApp()
  const walk = useExperiments()
  // Watched, never fetched from here; the real queryFn, as a refresh refetches with whichever
  // options it finds on the query (a skipToken there would fail).
  const titles = useQueries({
    queries: (walk.data ?? []).map((x) => ({ ...scenariosQuery(source, sourceId, x), enabled: false })),
    combine: (rs) => rs.map((r) => r.dataUpdatedAt),
  })
  return useQuery(runsIndexQuery(sourceId, walk, titles)).data
}
