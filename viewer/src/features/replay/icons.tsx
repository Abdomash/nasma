import { PATHS } from './icon-paths'

export function SvgIcon({
  name,
  x,
  y,
  size,
  color,
  width = 1.8,
}: {
  name: string
  x: number
  y: number
  size: number
  color: string
  width?: number
}) {
  return (
    <svg
      x={x}
      y={y}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke={color}
      strokeWidth={width}
      strokeLinecap="round"
      strokeLinejoin="round"
      pointerEvents="none"
      dangerouslySetInnerHTML={{ __html: PATHS[name] ?? PATHS.host }}
    />
  )
}
