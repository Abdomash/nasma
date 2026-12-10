import { AlertDialog } from '@base-ui/react/alert-dialog'
import { useState } from 'react'
import { Button } from './button'

/** A message that needs reading before going on (a file that could not be used), in place of `alert`. */
export function Notice({ title, message, onClose }: { title: string; message: string | null; onClose: () => void }) {
  // The last message stays while the dialog fades out, so it does not empty and shrink on the way.
  const [shown, setShown] = useState(message)
  if (message != null && message !== shown) setShown(message)
  return (
    <AlertDialog.Root open={message != null} onOpenChange={(open) => !open && onClose()}>
      <AlertDialog.Portal>
        <AlertDialog.Backdrop className="fixed inset-0 z-40 bg-black/40 transition-opacity duration-200 data-ending-style:opacity-0 data-starting-style:opacity-0" />
        <AlertDialog.Popup className="float fixed top-1/2 left-1/2 z-50 flex w-[min(440px,calc(100vw-32px))] -translate-1/2 flex-col gap-3 p-6 outline-none transition-opacity duration-200 data-ending-style:opacity-0 data-starting-style:opacity-0">
          <AlertDialog.Title className="m-0 text-xl font-semibold">{title}</AlertDialog.Title>
          <AlertDialog.Description className="m-0">{shown}</AlertDialog.Description>
          <div className="flex justify-end pt-2">
            <AlertDialog.Close render={<Button variant="primary" />}>OK</AlertDialog.Close>
          </div>
        </AlertDialog.Popup>
      </AlertDialog.Portal>
    </AlertDialog.Root>
  )
}
