import { Dialog } from '@base-ui/react/dialog'
import { X } from 'lucide-react'
import { useEffect, useRef } from 'react'
import { useHelp } from '@/app/help'
import { KEYS, SHEET, typing } from '@/app/shortcuts'
import { Keycaps } from './ui/kbd'

/** One line of the sheet: what it does on the left, how on the right. */
function Line({ what, children }: { what: string; children: React.ReactNode }) {
  return (
    <li className="flex min-h-10 items-center justify-between gap-4 border-b border-line py-2 last:border-b-0">
      <span>{what}</span>
      {children}
    </li>
  )
}

/** Every shortcut and gesture on one sheet, opened with `?`. */
export function ShortcutSheet() {
  const { open, set } = useHelp()
  const body = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === '?' && !typing(e)) {
        e.preventDefault()
        set(!useHelp.getState().open)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [set])

  return (
    <Dialog.Root open={open} onOpenChange={set}>
      <Dialog.Portal>
        <Dialog.Backdrop className="fixed inset-0 z-40 bg-black/40 transition-opacity duration-200 data-ending-style:opacity-0 data-starting-style:opacity-0" />
        <Dialog.Popup
          initialFocus={body}
          className="float fixed top-1/2 left-1/2 z-50 flex max-h-[calc(100dvh-32px)] w-[min(800px,calc(100vw-32px))] -translate-1/2 flex-col overflow-hidden outline-none transition-opacity duration-200 data-ending-style:opacity-0 data-starting-style:opacity-0"
        >
          <div className="flex h-14 flex-none items-center border-b border-line pr-3 pl-6">
            <Dialog.Title className="m-0 flex-1 text-xl font-semibold">Shortcuts and gestures</Dialog.Title>
            <Dialog.Close aria-label="Close" className="grid size-8 place-items-center rounded-md hover:bg-hover">
              <X size={16} />
            </Dialog.Close>
          </div>
          {/* Focusable so the arrow keys scroll it; it takes the focus on open instead of the close button. */}
          <div ref={body} tabIndex={-1} className="scroll overflow-auto px-6 pt-4 outline-none">
            {/* The last section is the right column; the others stack on the left. */}
            <div className="grid gap-x-10 sm:grid-cols-2">
              {[SHEET.slice(0, -1), SHEET.slice(-1)].map((column, i) => (
                <div key={i}>
                  {column.map((s) => (
                    <section key={s.title} className="mb-6">
                      <h3 className="m-0 mb-1 text-sm font-semibold text-dim">{s.title}</h3>
                      <ul className="m-0 list-none p-0">
                        {s.keys.map((k) => (
                          <Line key={k} what={KEYS[k].label}>
                            <Keycaps keys={[...KEYS[k].keys]} />
                          </Line>
                        ))}
                        {s.gestures?.map(([how, what]) => (
                          <Line key={how} what={what}>
                            <span className="max-w-[55%] text-right text-dim">{how}</span>
                          </Line>
                        ))}
                      </ul>
                    </section>
                  ))}
                </div>
              ))}
            </div>
          </div>
        </Dialog.Popup>
      </Dialog.Portal>
    </Dialog.Root>
  )
}
