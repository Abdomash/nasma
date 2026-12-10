import { describe, expect, it } from 'vitest'
import { FRAME_PAD, frames, HEADER_IN, OWNER_LINE, TEAM_HEADER, within } from './frame'
import { chipWidth, shortName } from './pick'
import { agent, at, episode } from './test-utils'
import { hasTeams, operator, plainLayout } from './team'

describe('operator', () => {
  it("is the team agent listed on a device, else the org's own, else the one over every org", () => {
    const ep = episode([agent('ran', null, []), agent('ran/c1', 'ran', ['g1'])], ['g1', 'g2', 'x'])
    ep.topology.devices[2].org = null
    expect(operator(ep, 'g1')?.id).toBe('ran/c1')
    expect(operator(ep, 'g2')?.id).toBe('ran')
    expect(operator(ep, 'x')).toBeUndefined()
    const over = episode([{ ...agent('boss', null, []), org: null }], ['g1'])
    expect(operator(over, 'g1')?.id).toBe('boss')
  })
})

describe('plainLayout', () => {
  it("makes an org's frame at least as wide as its agent's chip", () => {
    const ps = at({ g1: [0, 0] })
    const ep = episode([agent('a-rather-long-org-name', null, ['g1'])], ['g1'])
    ;(ep.topology as { orgs: string[] }).orgs = ['a-rather-long-org-name']
    for (const d of ep.topology.devices) d.org = 'a-rather-long-org-name'
    const t = plainLayout(ep, ps)
    const f = t.F.get('a-rather-long-org-name')!
    expect(f.w).toBe(chipWidth('a-rather-long-org-name') + 2 * HEADER_IN)
    expect(f.cx).toBe(0) // grown evenly
    expect(within(t.chips.get('a-rather-long-org-name')!, f)).toBe(true)
    expect(frames(ep, ps).get('a-rather-long-org-name')).toEqual(f)
  })

  it('leaves an org with no team as it was: no tags, no room on top for one', () => {
    const ep = episode([agent('ran', null, ['g1'])], ['g1'])
    const t = plainLayout(ep, at({ g1: [0, 0] }))
    expect(hasTeams(ep)).toBe(false)
    expect(t.tags.size).toBe(0)
    expect(t.F.get('ran')!.y).toBe(-FRAME_PAD.t)
  })

  it('gives an org with a team room on top for it, and at the bottom for the names under its devices', () => {
    const ps = at({ g1: [0, 0] })
    const ep = episode([agent('ran', null, []), agent('ran/c1', 'ran', ['g1'])], ['g1'])
    const [plain, team] = [frames(ep, ps).get('ran')!, frames(ep, ps, true).get('ran')!]
    expect(team.y).toBe(plain.y - TEAM_HEADER)
    expect(team.y + team.h).toBe(plain.y + plain.h + OWNER_LINE)
    expect(plain.y + plain.h).toBe(FRAME_PAD.b)
  })

  it('shortens a team agent to its own name', () => {
    expect(shortName('ran/west/cluster-1')).toBe('cluster-1')
    expect(shortName('ran')).toBe('ran')
  })
})
