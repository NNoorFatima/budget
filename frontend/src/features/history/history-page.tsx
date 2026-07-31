import { Page } from '@/components/layout/page'
import { Button } from '@/components/ui/button'

/** Placeholder until history is migrated. */
export function HistoryPage() {
  return (
    <Page title="History">
      <p className="text-muted-foreground text-sm">
        Not migrated yet. The working history is still the Jinja one.
      </p>
      <Button className="mt-4 w-full" asChild>
        <a href="/history">Open the current history</a>
      </Button>
    </Page>
  )
}
