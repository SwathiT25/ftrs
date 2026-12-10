import NewsApp from './app/App'
import './newsmon.css'

// News Monitoring: pipeline health for SATP, GDELT and Trusted Source. Ported in-tree from the standalone monitoring-ui project; its API is
// backend/newsmon_backend, mounted at /api/newsmon (see unified_api.py).
//
// Like the ADS-B port it brings its own sub-navigation (the sources and their workspaces), so it renders inside the Monitoring page's body
// rather than through AppShell. The .newsmon-root wrapper is load-bearing: this is the second Tailwind app in the repo, and everything
// Tailwind-shaped (the token bridge, the scoped reset, the page frame) is fenced to that class -- see newsmon.css. Removing the wrapper
// does not just unstyle this page, it lets those rules loose on the others.
export default function NewsMonitor() {
  return (
    <div className="newsmon-root">
      <NewsApp />
    </div>
  )
}
