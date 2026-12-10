import { useEffect, useMemo, useState } from 'react';
import { GeoJSON } from 'react-leaflet';
import { useNavigate } from 'react-router-dom';
import { zonesApi, setZonePrefill } from '../../lib/zonesApi';
import { adsbPath } from '../../routes';
import { wrapFeatureCollection, useWrapRef } from '../../lib/mapWrap';

// Layer colours are for zones only; the flight colour code is unchanged.
const LAYER_STYLE = {
  ADIZ: { color: '#a855f7', label: 'Air Defence Identification Zones' },
  EEZ: { color: '#06b6d4', label: 'Exclusive Economic Zones' },
  ASR: { color: '#f97316', label: 'Air safety routes' },
};

export const EMPTY_ZONE_SEL = { ADIZ: { on: false, iso: [] }, EEZ: { on: false, iso: [] }, ASR: { on: false, iso: [] } };

// Zone GeoJSON per `${layer}:${iso}`, kept for the page's lifetime (static data). One request and one Leaflet layer
// per country: ticking a country fetches only that country, unticking removes only its layer, and a selection change
// never re-downloads or redraws the countries already shown (the old per-selection key refetched them all each time).
const zoneCache = new Map();

/** Draws the selected zone layers inside the map. Data is fetched and drawn per country. */
export function ZoneOverlay({ selection, isDark }) {
  const navigate = useNavigate();
  const [loaded, setLoaded] = useState(0);
  const keys = Object.keys(LAYER_STYLE).filter((l) => selection[l]?.on)
    .flatMap((l) => [...new Set(selection[l].iso)].sort().map((iso) => `${l}:${iso}`));
  const keyStr = keys.join('|');

  useEffect(() => {
    let cancelled = false;
    keys.forEach((k) => {
      if (zoneCache.has(k)) return;
      const [layer, iso] = k.split(':');
      const pending = zonesApi.geojson(layer, [iso]);
      zoneCache.set(k, pending);
      pending.then((fc) => { zoneCache.set(k, fc); if (!cancelled) setLoaded((n) => n + 1); })
        .catch(() => zoneCache.delete(k));
    });
    return () => { cancelled = true; };
  }, [keyStr]);

  // Each zone on the copy of the world nearest the view. A zone that needs no move keeps its own object (and its
  // Leaflet layer); one that moved is rebuilt, which only happens when looking across the antimeridian from it.
  const wrapRef = useWrapRef();
  const wrapped = useMemo(() => {
    const out = new Map();
    keys.forEach((k) => {
      const fc = zoneCache.get(k);
      if (fc && typeof fc.then !== 'function') out.set(k, wrapFeatureCollection(fc, wrapRef));
    });
    return out;
  }, [keyStr, loaded, wrapRef]); // eslint-disable-line react-hooks/exhaustive-deps

  return keys.map((k) => {
    const fc = wrapped.get(k);
    if (!fc) return null;
    const layer = k.split(':')[0];
    const color = LAYER_STYLE[layer].color;
    return (
      <GeoJSON
        key={`${k}_${isDark}_${fc === zoneCache.get(k) ? 'home' : wrapRef}`}
        data={fc}
        smoothFactor={layer === 'EEZ' ? 2 : 1}   // EEZ coastlines are dense: let Leaflet drop sub-pixel vertices per zoom
        style={() => (layer === 'ASR'
          ? { color, weight: 1.3, opacity: 0.8, fill: false }
          : { color, weight: layer === 'ADIZ' ? 1.6 : 1.1, opacity: 0.85, dashArray: layer === 'ADIZ' ? '6 4' : '2 4', fillColor: color, fillOpacity: layer === 'ADIZ' ? 0.07 : 0.04 })}
        onEachFeature={(feature, lyr) => {
          const p = feature.properties || {};
          const box = document.createElement('div');
          box.style.cssText = 'font:12px/1.4 system-ui,sans-serif;min-width:200px;max-width:260px';
          const row = (label, value) => {
            if (!value) return;
            const d = document.createElement('div');
            const b = document.createElement('b');
            b.textContent = `${label}: `;
            d.appendChild(b);
            d.appendChild(document.createTextNode(String(value)));
            box.appendChild(d);
          };
          const title = document.createElement('div');
          title.style.cssText = 'font-weight:700;margin-bottom:4px';
          title.textContent = `${p.layer} · ${p.name || p.zone || p.id}`;
          box.appendChild(title);
          row('Country', p.country);
          if (p.width_nm) row('Route width', `${p.width_nm} NM`);
          row('Source', p.source);
          row('Basis', p.basis);
          if (p.derived) row('Note', 'Shape derived (no published coordinates)');
          if (p.layer === 'ASR') { lyr.bindPopup(box); return; }   // routes: display only for now
          const btn = document.createElement('button');
          btn.textContent = 'Create alert for this zone';
          btn.style.cssText = 'margin-top:8px;padding:5px 8px;border-radius:6px;border:0;background:#a855f7;color:#fff;font-weight:700;cursor:pointer;font-size:11px';
          btn.onclick = () => {
            setZonePrefill({ id: p.id, layer: p.layer, name: p.name || p.zone, iso: p.iso, country: p.country });
            navigate(adsbPath('/user-preferences'));
          };
          box.appendChild(btn);
          lyr.bindPopup(box);
        }}
      />
    );
  });
}

/** Small button (closed by default) that opens the layer picker. */
export function ZoneLayerButton({ isDark, selection, setSelection, bottom = 56, right = 16 }) {
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [meta, setMeta] = useState(null);
  const [err, setErr] = useState('');
  const [query, setQuery] = useState('');

  useEffect(() => {
    if (!open || meta) return;
    zonesApi.layers().then((r) => setMeta(r.layers)).catch((e) => setErr(e.message || 'Could not load zone layers'));
  }, [open, meta]);

  const surface = {
    backgroundColor: isDark ? 'rgba(10, 17, 43, 0.95)' : 'rgba(255, 255, 255, 0.95)',
    borderColor: isDark ? '#16223A' : '#e4e4e7',
    backdropFilter: 'blur(12px)',
    color: isDark ? '#EEEEF5' : '#0f172a',
  };
  const anyOn = Object.values(selection).some((s) => s.on);
  const place = { bottom, right };

  if (!open) {
    return (
      <button type="button" onClick={() => setOpen(true)} title="Map layers: ADIZ, EEZ, air safety routes" aria-label="Show zone layers"
        className="absolute z-[1000] w-8 h-8 rounded-lg border flex items-center justify-center shadow-2xl cursor-pointer hover:brightness-125 transition"
        style={{ ...place, ...surface, color: anyOn ? '#a855f7' : (isDark ? '#8492D3' : '#64748b') }}>
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round">
          <path d="M12 3 3 8l9 5 9-5-9-5z" /><path d="m3 12 9 5 9-5" /><path d="m3 16 9 5 9-5" />
        </svg>
      </button>
    );
  }

  const setLayer = (layer, patch) => setSelection((s) => ({ ...s, [layer]: { ...s[layer], ...patch } }));
  const toggleLayer = (m) => {
    const cur = selection[m.layer];
    if (cur.on) return setLayer(m.layer, { on: false });
    // ADIZ is small: show all of it at once. EEZ and ASR are large: start empty and let the user pick countries.
    setLayer(m.layer, { on: true, iso: m.layer === 'ADIZ' && !cur.iso.length ? m.countries.map((c) => c.iso) : cur.iso });
  };
  const toggleCountry = (layer, iso) => {
    const cur = selection[layer].iso;
    setLayer(layer, { iso: cur.includes(iso) ? cur.filter((x) => x !== iso) : [...cur, iso] });
  };
  const q = query.trim().toLowerCase();

  return (
    <div className="absolute z-[1000] rounded-xl border shadow-2xl text-[11px] w-[260px] max-h-[60vh] overflow-y-auto" style={{ ...place, ...surface }}>
      <div className="flex items-center justify-between px-3 pt-2.5 pb-1.5 sticky top-0" style={{ background: surface.backgroundColor }}>
        <div className="font-bold tracking-wider uppercase text-[9px] text-[#8492D3]">MAP LAYERS</div>
        <button type="button" onClick={() => setOpen(false)} title="Hide layers" aria-label="Hide layers" className="w-5 h-5 rounded text-[13px] leading-none cursor-pointer hover:brightness-150" style={{ color: isDark ? '#8492D3' : '#64748b' }}>×</button>
      </div>
      <div className="px-3 pb-3 flex flex-col gap-2">
        {err && <div className="text-red-400">{err}</div>}
        {!meta && !err && <div className="opacity-70">Loading…</div>}
        {meta && meta.map((m) => {
          const sel = selection[m.layer];
          const list = m.countries.filter((c) => !q || c.country.toLowerCase().includes(q) || c.iso.toLowerCase().includes(q));
          return (
            <div key={m.layer} className="border rounded-lg p-2" style={{ borderColor: surface.borderColor, opacity: m.available ? 1 : 0.6 }}>
              <label className="flex items-center gap-2 font-semibold cursor-pointer">
                <input type="checkbox" disabled={!m.available} checked={Boolean(sel?.on)} onChange={() => toggleLayer(m)} />
                <span className="w-2.5 h-2.5 rounded-sm" style={{ background: LAYER_STYLE[m.layer].color }} />
                {LAYER_STYLE[m.layer].label}
              </label>
              {!m.available && <div className="mt-1 opacity-70">Data unavailable.</div>}
              {m.available && sel?.on && (
                <div className="mt-2">
                  <div className="flex items-center gap-1 mb-1">
                    <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search country" className="flex-1 min-w-0 rounded border px-1.5 py-0.5 bg-transparent" style={{ borderColor: surface.borderColor }} />
                    <button type="button" className="px-1.5 py-0.5 rounded border cursor-pointer" style={{ borderColor: surface.borderColor }}
                      onClick={() => setLayer(m.layer, { iso: m.countries.map((c) => c.iso) })}>All</button>
                    <button type="button" className="px-1.5 py-0.5 rounded border cursor-pointer" style={{ borderColor: surface.borderColor }}
                      onClick={() => setLayer(m.layer, { iso: [] })}>None</button>
                  </div>
                  <div className="max-h-40 overflow-y-auto">
                    {list.map((c) => (
                      <label key={c.iso} className="flex items-center gap-1.5 py-0.5 cursor-pointer">
                        <input type="checkbox" checked={sel.iso.includes(c.iso)} onChange={() => toggleCountry(m.layer, c.iso)} />
                        <span className="truncate">{c.country}</span>
                        <span className="ml-auto opacity-60">{c.zones}</span>
                      </label>
                    ))}
                  </div>
                  {!sel.iso.length && <div className="mt-1 opacity-70">Pick a country to draw its zones.</div>}
                </div>
              )}
            </div>
          );
        })}
        <button type="button" className="w-full rounded-lg py-1.5 font-bold cursor-pointer bg-purple-600 text-white hover:bg-purple-500"
          onClick={() => { try { sessionStorage.setItem('adsb_prefs_tab', 'zone_alerts'); } catch { /* storage blocked */ } navigate(adsbPath('/user-preferences')); }}>
          Set up zone alerts →
        </button>
        <div className="opacity-60 text-[10px]">Click a zone on the map for its source and to set an alert for it.</div>
      </div>
    </div>
  );
}
