import { ADSB_API_BASE, adsbAuthHeaders } from '../apiBase';

async function call(path, options = {}) {
  const res = await fetch(`${ADSB_API_BASE}${path}`, {
    credentials: 'same-origin',
    ...options,
    headers: { ...adsbAuthHeaders(), ...(options.body ? { 'Content-Type': 'application/json' } : {}), ...options.headers },
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const j = await res.json();
      if (j && j.detail) detail = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail);
    } catch { /* not JSON */ }
    throw new Error(detail);
  }
  return res.json();
}

export const zonesApi = {
  layers: () => call('/zones/layers'),
  zones: (layer, countries) => call(`/zones/list?layer=${encodeURIComponent(layer)}${countries?.length ? `&countries=${countries.join(',')}` : ''}`),
  geojson: (layer, countries) => call(`/zones/geojson?layer=${encodeURIComponent(layer)}${countries?.length ? `&countries=${countries.join(',')}` : ''}`),
  rules: () => call('/zone-alerts'),
  create: (body) => call('/zone-alerts', { method: 'POST', body: JSON.stringify(body) }),
  update: (id, body) => call(`/zone-alerts/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),
  remove: (id) => call(`/zone-alerts/${id}`, { method: 'DELETE' }),
  history: (id, hours = 72) => call(`/zone-alerts/${id}/history?hours=${hours}`),
};

// "Create alert for this zone" on the map hands the zone to the Zone alerts tab through sessionStorage.
const PREFILL_KEY = 'adsb_zone_alert_prefill';
export function setZonePrefill(zone) {
  try { sessionStorage.setItem(PREFILL_KEY, JSON.stringify(zone)); } catch { /* storage blocked */ }
}
export function takeZonePrefill() {
  try {
    const v = sessionStorage.getItem(PREFILL_KEY);
    sessionStorage.removeItem(PREFILL_KEY);
    return v ? JSON.parse(v) : null;
  } catch { return null; }
}
