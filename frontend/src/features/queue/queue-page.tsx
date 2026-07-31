import { Page } from '@/components/layout/page'
import { Button } from '@/components/ui/button'

/** Placeholder until the queue is migrated. */
export function QueuePage() {
  return (
    <Page title="Queue">
      <p className="text-muted-foreground text-sm">
        Not migrated yet. The working queue is still the Jinja one.
      </p>
      <Button className="mt-4 w-full" asChild>
        <a href="/queue">Open the current queue</a>
      </Button>
    </Page>
  )
}
