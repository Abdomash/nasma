import { readFileSync } from 'node:fs'
import path from 'node:path'
import { FilesSource } from '../source'

// A runs folder for the walk and the search tests: three experiments named `oracle-sim` in
// different folders, one nested in a study, and things that are not experiments.

/** A real results row (client-prefix-acl, oracle, recovered, on small-tree in the sim). */
export const row = JSON.parse(readFileSync(path.join(import.meta.dirname, 'client-prefix-acl-a2a.result.json'), 'utf8'))

/** A file as a folder input gives it, under `runs/`. */
export const file = (p: string, text = '') => {
  const f = new File([text], p.split('/').pop()!)
  Object.defineProperty(f, 'webkitRelativePath', { value: `runs/${p}` })
  return f
}

const line = (over: object = {}) => JSON.stringify({ ...row, ...over }) + '\n'

export const blackhole = {
  id: 'mobile-transport-blackhole--native--haiku-5.5--r1--aa',
  experiment: 'nov-mobile-ticket',
  scenario: 'mobile-transport-blackhole',
  treatment: 'native',
  model: 'haiku-5.5',
  repeat: 1,
  topology: 'mobile',
  control: 'onos',
  recovered: false,
  recovery: {},
  stop_reason: 'token_budget_exhausted',
  cost_usd: 0.42,
  ticket_org: 'ran',
  involved_orgs: ['ran', 'transport'],
  faults: [{ fault: 'flow_rule@t1,t2,t3', class: 'blackhole_rule', owner: 'transport', targets: ['t1'] }],
}

export const runsFiles = () => [
  file('oracle-sim/experiment.json', JSON.stringify({ experiment: { name: 'oracle-sim' } })),
  // The runner appends a row on every attempt: the last one counts.
  file('oracle-sim/results.jsonl', line({ error: 'invalid' }) + line()),
  file(`oracle-sim/${row.id}/events.jsonl`),
  file('oracle-sim/admission/check-r0.jsonl'),
  // The same name, and the same episode id, in another folder; no events, so nothing to replay.
  file('archive/oracle-sim/results.jsonl', line({ recovered: false, recovery: {} })),
  // An episode folder with no results row; inside an experiment no experiment is looked for.
  file('archive/2026/deep/oracle-sim/experiment.json', JSON.stringify({ experiment: { name: 'oracle-sim' } })),
  file('archive/2026/deep/oracle-sim/s3--a2a--m/nested/results.jsonl', line()),
  file('nov-study/nov-mobile-ticket/results.jsonl', line(blackhole)),
  file(`nov-study/nov-mobile-ticket/${blackhole.id}/events.jsonl`),
  file('stray-episode/events.jsonl'),
  file('_configs/a.yaml'),
]

export const runs = () => new FilesSource(runsFiles())
