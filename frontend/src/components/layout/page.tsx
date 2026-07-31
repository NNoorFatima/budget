import { useEffect } from 'react'
import type { ReactNode } from 'react'

interface PageProps {
  /** Shown in the appbar and in the browser tab. */
  title: string
  /** Optional control on the right of the appbar - the old `appbar_extra`. */
  action?: ReactNode
  children: ReactNode
}

/**
 * The appbar and content column every screen shares.
 *
 * A component with a `title` prop rather than something the router configures,
 * because the queue's title is a month label it works out at render time. A
 * route-level `handle: { title }` cannot express that without a second lookup.
 */
export function Page({ title, action, children }: PageProps) {
  useEffect(() => {
    // Keeps the browser tab and the phone's app switcher in step with the
    // screen, which the Jinja `{% block title %}` did for free.
    document.title = `${title} - Budget`
  }, [title])

  return (
    <>
      <header
        className="bg-card sticky top-0 z-10 flex items-center justify-between gap-3
                   border-b px-4 pb-3 pt-[calc(0.75rem+env(safe-area-inset-top))]"
      >
        <h1 className="text-lg font-semibold tracking-tight">{title}</h1>
        {action}
      </header>

      {/* 45rem caps the line length on a tablet without affecting a phone. */}
      <main className="mx-auto max-w-[45rem] p-4">{children}</main>
    </>
  )
}
