// A link that opens the ADS-B map on the aircraft of a stored alert and marks it red (the same thing a click in the notification bell does).
export function adsbAlertLink(alert, base = '/adsb-data') {
  const hex = alert?.hex || alert?.callsign
  if (!hex) return null
  const q = new URLSearchParams({ hex: String(hex), alert: '1' })
  const put = (k, v) => { if (v !== undefined && v !== null && v !== '') q.set(k, String(v)) }
  put('sev', alert.severity_level)
  put('type', alert.anomaly_type)
  put('at', alert.detected_at)
  put('cs', alert.callsign)
  put('lat', alert.detected_lat ?? alert.lat)
  put('lon', alert.detected_lon ?? alert.lon)
  put('desc', String(alert.description || '').slice(0, 300))
  return `${base}?${q.toString()}`
}
