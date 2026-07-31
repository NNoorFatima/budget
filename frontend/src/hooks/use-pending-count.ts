import { useEffect, useState } from 'react'

import { getJson } from '@/lib/api'

/**
 * How many transactions still need classifying this month - the number on the
 * Queue tab badge.
 *
 * ponytail: fetched once per mount and never again, so classifying something
 * leaves the badge stale until a full page load. Deliberate: it makes the case
 * for TanStack Query concrete rather than theoretical. Replace when the queue
 * screen gains its first mutation.
 */
export function usePendingCount(): number {
  const [count, setCount] = useState(0)

  useEffect(() => {
    let cancelled = false
    getJson<{ pending: number }>('/api/health')
      .then((data) => {
        // The component can unmount while the request is in flight; setting
        // state then is a wasted render at best.
        if (!cancelled) setCount(data.pending)
      })
      .catch(() => {
        if (!cancelled) setCount(0) // a badge is not worth an error screen
      })
    return () => {
      cancelled = true
    }
  }, [])

  return count
}
