import { STATUS_WORD, type Status } from '@/lib/status'
import { cn } from '@/lib/utils'

/**
 * A status as a shape, so it reads in greyscale: filled for recovered, a cross for not
 * recovered, half-filled for partial, hollow for pending, a dash for invalid and prevented (not scored). Controls
 * (no fault) use the same filled and cross shapes for clean and touched.
 */
export function StatusMark({
  status,
  size = 12,
  label,
  className,
}: {
  status: Status
  size?: number
  /** What it says, when not the status's own word. */
  label?: string
  className?: string
}) {
  const color =
    status === 'recovered' || status === 'clean' || status === 'prevented'
      ? 'var(--ok)'
      : status === 'failed' || status === 'touched'
        ? 'var(--bad)'
        : status === 'partial'
          ? 'var(--warn)'
          : 'var(--dim)'
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 12 12"
      className={cn('flex-none', className)}
      role="img"
      aria-label={label ?? STATUS_WORD[status]}
    >
      {status === 'recovered' || status === 'clean' ? (
        <circle cx={6} cy={6} r={5.5} fill={color} />
      ) : status === 'failed' || status === 'touched' ? (
        <path d="M2 2l8 8M10 2l-8 8" stroke={color} strokeWidth={2.5} strokeLinecap="round" />
      ) : status === 'partial' ? (
        <>
          <circle cx={6} cy={6} r={4.75} fill="none" stroke={color} strokeWidth={1.5} />
          <path d="M6 1.25a4.75 4.75 0 0 1 0 9.5z" fill={color} />
        </>
      ) : status === 'invalid' || status === 'prevented' ? (
        <path d="M2 6h8" stroke={color} strokeWidth={2.5} strokeLinecap="round" />
      ) : (
        <circle cx={6} cy={6} r={4.75} fill="none" stroke={color} strokeWidth={1.5} />
      )}
    </svg>
  )
}
