/**
 * Aircraft photo client. The backend (/api/aircraft/photo) does all external lookups, caching and rate limiting; the
 * browser only asks for what a user actually looks at: after a short hover dwell (tooltip) or when a detail panel opens.
 * Results are cached in memory for the session and identical requests are shared. When there is no photo, the UI shows
 * its own symbol illustration, so a missing photo or an unavailable provider never looks like an error.
 */
import { ADSB_API_BASE, adsbAuthHeaders } from '../apiBase';
import { symbolClassOf, symbolSvg, SYMBOL_LABELS } from './aircraftSymbols';

const cache = new Map();   // HEX -> Promise<result>
const DWELL_MS = 350;

const BANNED_PHOTO_RE = /\b(wreck|wreckage|crash|crashed|accident|debris|destroy|destroyed|damage|damaged|fatal)\b|mick\s*lobb|925596/i;

export function isSafePhoto(res) {
  if (!res || res.status !== 'found' || !res.thumb_url) return false;
  const text = `${res.thumb_url} ${res.link || ''} ${res.credit || ''} ${res.license || ''}`;
  return !BANNED_PHOTO_RE.test(text);
}

const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

export function photoIdentity(flight) {
  const raw = flight?.raw || {};
  return {
    hex: String(flight?.hex || raw.hex || '').trim().toUpperCase(),
    reg: String(flight?.registration || raw.registration || '').trim().toUpperCase(),
    type: String(raw.icao_type_code || flight?.icao_type_code || raw.aircraft_code || '').trim().toUpperCase(),
    model: String(flight?.aircraft_model || raw.aircraft_model || '').trim(),
  };
}

export function getAircraftPhoto(flight) {
  const id = photoIdentity(flight);
  if (!id.hex) return Promise.resolve({ status: 'none' });
  const key = id.hex;
  if (cache.has(key)) return cache.get(key);
  const qs = new URLSearchParams({ hex: id.hex });
  if (id.reg) qs.set('reg', id.reg);
  if (id.type) qs.set('type', id.type);
  if (id.model) qs.set('model', id.model.slice(0, 80));
  const p = fetch(`${ADSB_API_BASE}/aircraft/photo?${qs}`, { headers: adsbAuthHeaders() })
    .then((r) => (r.ok ? r.json() : { status: 'none' }))
    .then((j) => {
      if (!isSafePhoto(j)) {
        return { status: 'none' };
      }
      // a provider that was merely unavailable answers 'none' too: let the next hover try again after a minute
      if (j.status !== 'found') setTimeout(() => cache.delete(key), 60000);
      return j;
    })
    .catch(() => { cache.delete(key); return { status: 'none' }; });
  cache.set(key, p);
  return p;
}

const BOX = 'width:100%;height:104px;border-radius:8px;overflow:hidden;background:#101426;display:flex;align-items:center;justify-content:center;margin-bottom:8px;position:relative;';

/** Placeholder shown in the hover tooltip at once: the aircraft's own symbol, so the box never jumps. */
export function photoSlotHtml(flight) {
  const cls = symbolClassOf(flight);
  return `<div data-photo-slot style="${BOX}">`
    + `<div style="opacity:0.35">${symbolSvg(cls, '#94a3b8', 56)}</div>`
    + `<div style="position:absolute;left:8px;bottom:5px;font-size:9px;color:#94a3b8;">${esc(SYMBOL_LABELS[cls] || '')}</div></div>`;
}

function renderSlot(slot, result, flight) {
  if (result && result.status === 'found' && result.thumb_url && isSafePhoto(result)) {
    const kind = result.level === 'type' ? 'Type photo' : 'Aircraft photo';
    slot.innerHTML = `<img src="${esc(result.thumb_url)}" alt="" referrerpolicy="no-referrer" style="width:100%;height:100%;object-fit:cover;display:block;" />`
      + `<div style="position:absolute;left:0;right:0;bottom:0;padding:14px 8px 4px;font-size:9px;color:#e2e8f0;background:linear-gradient(transparent,rgba(0,0,0,0.75));`
      + `white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${kind} · © ${esc(result.credit)} · ${esc(result.source === 'planespotters' ? 'Planespotters.net' : (result.license || 'Wikimedia Commons'))}</div>`;
    const img = slot.querySelector('img');
    if (img) img.onerror = () => renderSlot(slot, { status: 'none' }, flight);
  } else {
    const cls = symbolClassOf(flight);
    slot.innerHTML = `<div style="opacity:0.45">${symbolSvg(cls, '#94a3b8', 56)}</div>`
      + `<div style="position:absolute;left:8px;bottom:5px;font-size:9px;color:#94a3b8;">${esc(SYMBOL_LABELS[cls] || '')} · no photo available</div>`;
  }
}

/** After the tooltip is on screen: wait for a short dwell, then fetch + show the photo if the pointer is still there. */
export function attachPhoto(tooltipEl, flight, stillOpen) {
  const slot = tooltipEl && tooltipEl.querySelector && tooltipEl.querySelector('[data-photo-slot]');
  if (!slot) return;
  const id = photoIdentity(flight).hex;
  if (!id) return;
  slot.dataset.hex = id;
  setTimeout(async () => {
    if (!stillOpen()) return;
    const result = await getAircraftPhoto(flight);
    if (stillOpen() && slot.dataset.hex === id && slot.isConnected) renderSlot(slot, result, flight);
  }, DWELL_MS);
}
