import AdsbApp from './app/App'
import './adsb.css'

// ADS-B flight tracking. Until 2026-08-31 this page was an <iframe> over a
// separate deployment, re-published same-origin under /flight/ by a proxy in
// vite.config.js and nginx.conf, with a second copy of its API hand-written in
// raw SQL inside proxy.cjs. All of that is gone: the app's own source lives in
// ./app and its backend is backend/adsb_backend, mounted at /api/adsb.
//
// It keeps its own chrome — navbar, sidebar, status bar, its own six routes —
// because it is a whole application rather than a page, and that is the UI it
// has always presented here. So it renders inside the platform's AppLayout
// rather than through AppShell, the same way the iframe did.
//
// The .adsb-root wrapper is load-bearing, not cosmetic. This is the only
// Tailwind in the repo and the ported stylesheet is full of rules that were
// written when the app owned the document (html/body/#root height and
// overflow, bare-element resets). Both are fenced to this class — see
// adsb.css. Removing the wrapper does not merely unstyle this page, it lets
// those rules loose on every other one.
//
// FloatingChatBox is rendered once by AppLayout in router.jsx for every
// protected page, so this page must not render a second one — and the ported
// app brings its own analyst chat at /adsb-data/chat regardless.
export default function AdsBData() {
  return (
    <div className="adsb-root">
      <AdsbApp />
    </div>
  )
}
