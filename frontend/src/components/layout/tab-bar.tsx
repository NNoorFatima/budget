import { History, ListChecks, Tags } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import { NavLink } from 'react-router'

import { usePendingCount } from '@/hooks/use-pending-count'
import { cn } from '@/lib/utils'

interface Tab {
  to: string
  label: string
  icon: LucideIcon
  /** Only the queue carries the pending badge. */
  badge?: boolean
}

// Data, not markup. Adding a tab is one line here rather than a copy-pasted
// block, and the list can later be filtered by a feature flag or a role.
const TABS: Tab[] = [
  { to: '/queue', label: 'Queue', icon: ListChecks, badge: true },
  { to: '/history', label: 'History', icon: History },
  { to: '/categories', label: 'Categories', icon: Tags },
]

export function TabBar() {
  const pending = usePendingCount()

  return (
    <nav
      aria-label="Main"
      className={cn(
        'bg-card fixed inset-x-0 bottom-0 flex border-t',
        // Lifts the row above the iPhone home indicator. Zero everywhere else,
        // so there is no need to branch on the device.
        'pb-[env(safe-area-inset-bottom)]',
      )}
    >
      {TABS.map(({ to, label, icon: Icon, badge }) => (
        <NavLink
          key={to}
          to={to}
          className={({ isActive }) =>
            cn(
              'relative flex min-h-15 flex-1 flex-col items-center justify-center gap-0.5 text-[0.6875rem]',
              isActive ? 'text-primary' : 'text-muted-foreground',
            )
          }
        >
          {/* aria-hidden: the visible label already names the tab, so an icon
              announced separately would just repeat it. */}
          <Icon className="size-[1.125rem]" aria-hidden />
          <span>{label}</span>
          {badge && pending > 0 && (
            <span
              className="bg-primary text-primary-foreground absolute top-2 left-1/2 ml-1.5 min-w-4.5 rounded-full px-1.5 py-px text-center text-[0.625rem] font-bold"
              aria-label={`${pending} to classify`}
            >
              {pending}
            </span>
          )}
        </NavLink>
      ))}
    </nav>
  )
}
