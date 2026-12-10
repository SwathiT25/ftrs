// Pure helpers for the validation drawer's "correct place" search. Tested in placeSearch.test.js.

/** What a gazetteer place fills into the form: the place text, its country, and its coordinates (5 decimals). */
export function placeFill(p) {
  if (!p) return null
  const isCountry = p.kind === 'country'
  const text = isCountry ? p.name : [p.name, p.admin1 && p.admin1 !== p.name ? p.admin1 : ''].filter(Boolean).join(', ')
  return {
    place: text,
    country: p.country || (isCountry ? p.name : ''),
    iso2: p.iso2 || '',
    lat: String(Number(p.lat).toFixed(5)),
    lon: String(Number(p.lon).toFixed(5)),
    placeId: p.id || '',
  }
}

/** The small grey label next to a suggestion: what kind of place it is ("city", "airport", "island" ...). */
export function kindLabel(p) {
  if (!p) return ''
  if (p.kind === 'site' || p.kind === 'feature') {
    const d = String(p.detail || '').replace(/_/g, ' ')
    return d || p.kind
  }
  if (p.kind === 'place') return p.detail === 'PPLX' ? 'neighbourhood' : p.detail === 'PPLL' ? 'locality' : 'town / village'
  if (p.kind === 'area') return p.detail === 'LCTY' ? 'locality' : 'area'
  return p.kind
}

/** The second line of a suggestion: where it is ("Bihar, India"). */
export function placeContext(p) {
  return [p?.admin1, p?.country].filter((s, i, a) => s && s !== p.name && a.indexOf(s) === i).join(', ')
}

/** A coordinate typed by hand -> number or null. Accepts "25.6", "-85,117" (decimal comma) and trailing N/S/E/W or degree signs. */
export function parseCoordinate(raw, axis) {
  let s = String(raw ?? '').trim().replace(/[°º]/g, '').replace(/\s+/g, '')
  if (!s) return null
  const hemi = /[NSEW]$/i.exec(s)
  let sign = 1
  if (hemi) {
    const h = hemi[0].toUpperCase()
    if ((axis === 'lat' && (h === 'E' || h === 'W')) || (axis === 'lon' && (h === 'N' || h === 'S'))) return null
    if (h === 'S' || h === 'W') sign = -1
    s = s.slice(0, -1)
  }
  if (/^-?\d+,\d+$/.test(s)) s = s.replace(',', '.')
  if (!/^[-+]?\d+(\.\d+)?$/.test(s)) return null
  const n = Number(s) * sign
  return Number.isFinite(n) ? n : null
}

/** Two numbers pasted into one box ("25.600, 85.117" or "25.6 85.1" or "25.6;85.1") -> [lat, lon], else null. */
export function splitPastedPair(text) {
  const m = /^\s*([-+]?\d+(?:\.\d+)?)\s*(?:,|;|\s)\s*([-+]?\d+(?:\.\d+)?)\s*$/.exec(String(text ?? ''))
  return m ? [m[1], m[2]] : null
}

export function distanceKm(lat1, lon1, lat2, lon2) {
  const rad = d => (d * Math.PI) / 180
  const a = Math.sin(rad(lat2 - lat1) / 2) ** 2 + Math.cos(rad(lat1)) * Math.cos(rad(lat2)) * Math.sin(rad(lon2 - lon1) / 2) ** 2
  return 6371.0088 * 2 * Math.asin(Math.sqrt(a))
}

export const FAR_FROM_PICKED_KM = 25

/**
 * What to tell the analyst about the coordinates they have: a warning when they are far from the place they picked, else
 * the nearest known place as a sanity check. `picked` = { display, lat, lon } of a chosen suggestion, `nearest` = the API's
 * nearest place or null. Returns null when there is nothing useful to say.
 */
export function coordinateNote({ lat, lon, picked, nearest }) {
  if (lat == null || lon == null) return null
  if (picked && Number.isFinite(picked.lat) && Number.isFinite(picked.lon)) {
    const d = distanceKm(lat, lon, picked.lat, picked.lon)
    if (d > FAR_FROM_PICKED_KM) return { level: 'warn', text: `These coordinates are ${Math.round(d).toLocaleString('en-GB')} km from ${picked.display}. Check them, or pick another place.` }
  }
  if (nearest) {
    const near = nearest.distance_km < 1 ? 'less than 1 km' : `${nearest.distance_km} km`
    return { level: 'info', text: `Nearest known place: ${nearest.display} (${near} away).` }
  }
  return { level: 'info', text: 'No known place within about 200 km of these coordinates (open sea or remote area).' }
}

/** How the analyst gave the place, for the saved correction: from the search, typed by hand, or only coordinates. */
export function chosenHow({ placeId, place, country }) {
  if (placeId) return 'search'
  return String(place || '').trim() || String(country || '').trim() ? 'manual' : ''
}
