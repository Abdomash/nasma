import { orgShape, orgVar, shapePath, useOrgOrder } from '@/lib/orgs'
import { cn } from '@/lib/utils'

/** An org's marker: its shape, in its hue. Always placed next to the org's name. */
export function OrgMark({
  org,
  size = 12,
  className,
}: {
  org: string | null | undefined
  size?: number
  className?: string
}) {
  useOrgOrder()
  const shape = orgShape(org)
  return (
    <svg width={size} height={size} viewBox="0 0 12 12" className={cn('flex-none', className)} aria-hidden>
      <path
        d={shapePath(shape)}
        fill={shape === 'ring' ? 'none' : orgVar(org)}
        stroke={shape === 'ring' ? orgVar(org) : 'none'}
        strokeWidth={1.5}
      />
    </svg>
  )
}

/** An org's name with its marker before it. */
export function OrgName({ org, className }: { org: string; className?: string }) {
  return (
    <span className={cn('inline-flex items-center gap-1 whitespace-nowrap', className)}>
      <OrgMark org={org} />
      {org}
    </span>
  )
}
