import { fmtSeconds } from './utils'

export type Status = 'recovered' | 'prevented' | 'failed' | 'partial' | 'pending' | 'invalid' | 'clean' | 'touched'

/** What each mark says, in words: the mark never stands alone. */
export const STATUS_WORD: Record<Status, string> = {
  recovered: 'recovered',
  prevented: 'prevented',
  failed: 'not recovered',
  partial: 'partly recovered',
  pending: 'no result yet',
  invalid: 'invalid',
  clean: 'left untouched',
  touched: 'changed the network',
}

interface ResultLike {
  completed: boolean
  recovered: boolean | null
  faults: unknown[]
  valid?: boolean
  validity?: string[]
  ttr?: number | null
  raw?: { changed_nodes?: unknown[]; control_passed?: boolean | null; prevented?: boolean | null }
}

/** The status of one episode's result. An invalid run (the run went wrong, not the agents) is not scored. */
export function resultStatus(r: ResultLike): Status {
  // Before `completed`: a run that failed at setup never completed, but is invalid, not pending.
  if (r.valid === false) return 'invalid'
  if (!r.completed) return 'pending'
  // A control, as `nasma report` judges it: `control_passed` (no agent wrote and the service stayed up);
  // rows from before it say only whether anything was left changed.
  if (!r.faults.length) return (r.raw?.control_passed ?? !(r.raw?.changed_nodes ?? []).length) ? 'clean' : 'touched'
  // Fixed before any customer saw a failure: nothing to recover from, so not scored (as `nasma report`).
  if (r.raw?.prevented) return 'prevented'
  return r.recovered ? 'recovered' : 'failed'
}

/** One result in words, beside its mark: `recovered in 31 s`, `invalid: hard stop`, `not recovered`. */
export function resultWords(r: ResultLike, st = resultStatus(r)): string {
  if (st === 'recovered') return `recovered in ${fmtSeconds(r.ttr)}`
  if (st === 'invalid' && r.validity?.length) return `invalid: ${r.validity.join(', ').replace(/_/g, ' ')}`
  return STATUS_WORD[st]
}
