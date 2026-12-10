import { Filter, PanelRightClose } from 'lucide-react'
import { useRef, useState, type KeyboardEvent, type PointerEvent } from 'react'
import { KEYS } from '@/app/shortcuts'
import { Tooltip } from '@/components/ui/tooltip'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import {
  Menu,
  MenuCheckboxItem,
  MenuContent,
  MenuItem,
  MenuLabel,
  MenuSeparator,
  MenuTrigger,
} from '@/components/ui/menu'
import type { Episode, Item, ItemKind } from '@/data/types'
import { EventDetail } from './EventDetail'
import { EventList } from './EventList'
import { usePlayback } from './playback'
import { EVENTS_MIN, usePanes, useShownPanes } from './panes'
import { DEFAULT_KINDS } from './scene'

const FILTERS: { kind: ItemKind; label: string }[] = [
  { kind: 'action', label: 'Agent actions' },
  { kind: 'message', label: 'Messages' },
  { kind: 'turn', label: 'Model calls' },
  { kind: 'monitor', label: 'Monitor probes' },
  { kind: 'fault', label: 'Faults and checks' },
  { kind: 'ticket', label: 'Tickets and alerts' },
]

/** The events column, docked right of the canvas: the event list, or one event's details. It resizes from its left edge and folds. */
export function EventsPanel({
  ep,
  items,
  current,
  kinds,
  setKinds,
}: {
  ep: Episode
  items: Item[]
  current: number
  kinds: Set<string>
  setKinds(k: Set<string>): void
}) {
  const { now, selected, seekTo } = usePlayback()
  const { eventsWidth, setEventsWidth } = usePanes()
  const { toggleEvents, narrow } = useShownPanes()
  const right = useRef(0)
  const drag = (e: PointerEvent<HTMLDivElement>) => {
    if (e.currentTarget.hasPointerCapture(e.pointerId)) setEventsWidth(right.current - e.clientX, false)
  }
  const keyResize = (e: KeyboardEvent) => {
    if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      e.preventDefault()
      setEventsWidth(eventsWidth + (e.key === 'ArrowLeft' ? 16 : -16))
    }
  }
  const [detail, setDetail] = useState<string | null>(null)
  const goTo = (it: Item, open = false) => {
    seekTo(it.t, it.key)
    if (open) setDetail(it.key)
  }
  const at = detail ? items.findIndex((i) => i.key === detail) : -1
  const item = at >= 0 ? items[at] : detail ? ep.items.find((i) => i.key === detail) : undefined

  return (
    <aside
      aria-label="Events"
      className={cn(
        'flex flex-none flex-col border-l border-line bg-panel',
        // On a phone it slides over the canvas from the right instead of taking its width.
        narrow ? 'fade absolute inset-y-0 right-0 z-20 w-[min(100%,384px)] shadow-float' : 'relative',
      )}
      style={narrow ? undefined : { width: eventsWidth }}
    >
      <div
        hidden={narrow}
        role="separator"
        tabIndex={0}
        aria-orientation="vertical"
        aria-label="Resize the events column: arrows resize"
        aria-valuenow={eventsWidth}
        onKeyDown={keyResize}
        onPointerDown={(e) => {
          e.preventDefault()
          e.currentTarget.setPointerCapture(e.pointerId)
          right.current = e.currentTarget.parentElement!.getBoundingClientRect().right
          document.body.style.cursor = 'col-resize'
        }}
        onPointerMove={drag}
        onPointerUp={() => {
          setEventsWidth(usePanes.getState().eventsWidth)
          document.body.style.cursor = ''
        }}
        onDoubleClick={() => setEventsWidth(EVENTS_MIN + 64)}
        className="absolute inset-y-0 -left-1 z-10 w-2 cursor-col-resize touch-none after:absolute after:inset-y-0 after:left-[3px] after:w-0.5 hover:after:bg-edge focus-visible:outline-offset-0"
      />
      {item ? (
        <div className="flex min-h-0 flex-1 flex-col pt-3">
          <EventDetail
            ep={ep}
            item={item}
            onBack={() => setDetail(null)}
            onPrev={at > 0 ? () => goTo(items[at - 1], true) : undefined}
            onNext={at >= 0 && at < items.length - 1 ? () => goTo(items[at + 1], true) : undefined}
          />
        </div>
      ) : (
        <>
          <div className="flex h-12 flex-none items-center gap-1 pr-2 pl-4">
            <h2 className="m-0 flex-1 text-sm font-semibold">
              Events <span className="font-normal text-dim">{items.length}</span>
            </h2>
            <Menu>
              <MenuTrigger render={<Button variant="ghost" size="icon" aria-label="Filter events" />}>
                <Filter size={16} />
              </MenuTrigger>
              <MenuContent className="w-56">
                <MenuLabel>Show</MenuLabel>
                {FILTERS.map((f) => (
                  <MenuCheckboxItem
                    key={f.kind}
                    checked={kinds.has(f.kind)}
                    onCheckedChange={(on) => {
                      const next = new Set(kinds)
                      if (on) next.add(f.kind)
                      else next.delete(f.kind)
                      setKinds(next)
                    }}
                  >
                    {f.label}
                  </MenuCheckboxItem>
                ))}
                <MenuSeparator />
                <MenuItem onClick={() => setKinds(new Set(DEFAULT_KINDS))}>Reset</MenuItem>
              </MenuContent>
            </Menu>
            <Tooltip label="Fold events" keys={[...KEYS.events.keys]}>
              <Button variant="ghost" size="icon" aria-label="Fold events" onClick={toggleEvents}>
                <PanelRightClose size={16} />
              </Button>
            </Tooltip>
          </div>
          <EventList
            ep={ep}
            items={items}
            current={current}
            now={now}
            selected={selected}
            onPick={(it) => goTo(it)}
            onOpen={(it) => goTo(it, true)}
          />
        </>
      )}
    </aside>
  )
}
