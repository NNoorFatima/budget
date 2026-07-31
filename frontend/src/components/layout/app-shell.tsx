import { Outlet } from 'react-router'

import { TabBar } from './tab-bar'

/**
 * The frame every screen renders inside. It owns exactly two things: the space
 * the fixed tab bar occupies, and the tab bar itself. Everything else is the
 * screen's business.
 *
 * `<Outlet />` is where react-router renders whichever child route matched.
 * Because the shell sits *above* the routes rather than inside each one, the
 * tab bar never unmounts on navigation - so it keeps its state and does not
 * flicker.
 */
export function AppShell() {
  return (
    // Room for the tab bar plus the home indicator, mirroring the body
    // padding-bottom in app.css.
    <div className="min-h-svh pb-[calc(4.5rem+env(safe-area-inset-bottom))]">
      <Outlet />
      <TabBar />
    </div>
  )
}
