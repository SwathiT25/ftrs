// Aircraft the user opened from an alert (notification bell or the alerts log) stay red on the map, whatever time is being viewed, until the
// mark expires (30 days) or the browser data is cleared. Stored per signed-in user in this browser.
const TTL_MS = 30 * 24 * 3600 * 1000
const MAX = 300
let owner = 'anon'

const key = () => `adsb_alert_pins_v1:${owner}`
function load() {
  try { return JSON.parse(localStorage.getItem(key()) || '{}') || {} } catch { return {} }
}
function save(m) {
  try { localStorage.setItem(key(), JSON.stringify(m)) } catch { /* storage blocked */ }
}

export function setAlertPinOwner(id) { owner = String(id ?? 'anon') }

export function pinAlert(hex, info = {}) {
  const h = String(hex || '').trim().toLowerCase()
  if (!h) return
  const m = load()
  m[h] = { severity: String(info.severity || 'critical').toLowerCase(), type: info.type || null, at: Date.now(), alertAt: info.alertAt || null }
  const entries = Object.entries(m).filter(([, v]) => Date.now() - v.at < TTL_MS).sort((a, b) => b[1].at - a[1].at).slice(0, MAX)
  save(Object.fromEntries(entries))
  try { window.dispatchEvent(new Event('alertPinsChanged')) } catch { /* no window */ }
}

export function getPin(hex) {
  const h = String(hex || '').trim().toLowerCase()
  if (!h) return null
  const p = load()[h]
  return p && Date.now() - p.at < TTL_MS ? p : null
}

/** Row from the API with the pin applied (a new object only when the aircraft is pinned). */
export function applyAlertPin(row) {
  if (!row) return row
  const p = getPin(row.hex || row.icao_hex)
  return p ? { ...row, is_anomaly: true, anomaly_severity: row.anomaly_severity || p.severity, anomaly_type: row.anomaly_type || p.type || 'alert' } : row
}
