import { Page } from '@/components/layout/page'
import { Button } from '@/components/ui/button'

/** Placeholder until categories are migrated. */
export function CategoriesPage() {
  return (
    <Page title="Categories">
      <p className="text-muted-foreground text-sm">
        Not migrated yet. The working list is still the Jinja one.
      </p>
      <Button className="mt-4 w-full" asChild>
        <a href="/categories">Open the current categories</a>
      </Button>
    </Page>
  )
}
