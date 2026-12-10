import { safeFrameUrl } from '../../lib/safeFrameUrl'

/** Night Light module: the separately hosted Nightlight app in an iframe, inside AppLayout so the nav rail stays visible.
 * The address comes from VITE_NIGHTLIGHT_URL (root .env, baked in at build time; http(s) only, no credentials in the URL)
 * and falls back to the shared deployment on 10.10.180.241. */
const DEFAULT_URL = 'http://10.10.180.241:8099/#layers'
const frameUrl = safeFrameUrl(import.meta.env.VITE_NIGHTLIGHT_URL || DEFAULT_URL)

export default function Nightlight() {
  if (!frameUrl) {
    return <section role="status" style={{ padding: 24 }}>
      <h1>Night Light unavailable</h1>
      <p>Set VITE_NIGHTLIGHT_URL to the Nightlight service's http(s) address and rebuild.</p>
    </section>
  }
  return (
    <section style={{ height: '100%', minHeight: '70vh', display: 'flex', flexDirection: 'column' }}>
      <iframe
        src={frameUrl}
        title="Night Light"
        // allow-same-origin keeps the remote app's own origin (its storage and API calls);
        // it is a different host, so this grants no access to the platform.
        sandbox="allow-scripts allow-same-origin allow-forms allow-downloads allow-popups"
        referrerPolicy="no-referrer"
        style={{ width: '100%', flex: 1, minHeight: '65vh', display: 'block', border: 'none' }}
      />
    </section>
  )
}
