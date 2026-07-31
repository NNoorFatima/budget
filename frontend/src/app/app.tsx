import { BrowserRouter, Navigate, Route, Routes } from 'react-router'

import { AppShell } from '@/components/layout/app-shell'
import { CategoriesPage } from '@/features/categories/categories-page'
import { HistoryPage } from '@/features/history/history-page'
import { QueuePage } from '@/features/queue/queue-page'

export function App() {
  return (
    // basename must match `base` in vite.config.ts. Without it every <NavLink>
    // would point at /queue instead of /app/queue and land on the Jinja app.
    <BrowserRouter basename="/app">
      <Routes>
        {/* A route with no `path` is a layout route: it renders the shell and
            the matched child, without adding a segment to the URL. */}
        <Route element={<AppShell />}>
          <Route index element={<Navigate to="/queue" replace />} />
          <Route path="queue" element={<QueuePage />} />
          <Route path="history" element={<HistoryPage />} />
          <Route path="categories" element={<CategoriesPage />} />
          {/* `replace` on the redirect above and this catch-all keep the back
              button honest - neither leaves a dead entry in history. */}
          <Route path="*" element={<Navigate to="/queue" replace />} />
        </Route>
      </Routes>
    </BrowserRouter>
  )
}
