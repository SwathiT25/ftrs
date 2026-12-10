import { useCallback, useState } from 'react';

export const PINS_KEY = 'adsb_pins';
export const PINS_ALWAYS_KEY = 'adsb_pins_always';
export const MAX_PINS = 200;

const valid = (p) => p && typeof p.id === 'string' && Number.isFinite(p.lat) && Number.isFinite(p.lon)
  && Math.abs(p.lat) <= 90 && Math.abs(p.lon) <= 180;

function loadPins() {
  try {
    const parsed = JSON.parse(window.localStorage.getItem(PINS_KEY) || '[]');
    return Array.isArray(parsed) ? parsed.filter(valid).slice(0, MAX_PINS) : [];
  } catch { return []; }
}
function loadAlways() {
  try { return window.localStorage.getItem(PINS_ALWAYS_KEY) === '1'; } catch { return false; }
}

/** Pins: [{id, name, lat, lon, created_at}], persisted in localStorage `adsb_pins` (cap 200). */
export function usePins() {
  const [items, setItems] = useState(loadPins);
  const [alwaysShow, setAlways] = useState(loadAlways);
  const commit = useCallback((fn) => setItems(prev => {
    const next = fn(prev);
    try { window.localStorage.setItem(PINS_KEY, JSON.stringify(next)); } catch { /* storage unavailable */ }
    return next;
  }), []);
  const add = useCallback((lat, lon, name) => {
    const id = `pin_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`;
    commit(prev => (prev.length >= MAX_PINS ? prev : [...prev, { id, name, lat, lon, created_at: new Date().toISOString() }]));
    return id;
  }, [commit]);
  const update = useCallback((id, patch) => commit(prev => prev.map(p => (p.id === id ? { ...p, ...patch } : p))), [commit]);
  const remove = useCallback((id) => commit(prev => prev.filter(p => p.id !== id)), [commit]);
  const clear = useCallback(() => commit(() => []), [commit]);
  const setAlwaysShow = useCallback((v) => {
    setAlways(v);
    try { window.localStorage.setItem(PINS_ALWAYS_KEY, v ? '1' : '0'); } catch { /* storage unavailable */ }
  }, []);
  return { items, add, update, remove, clear, alwaysShow, setAlwaysShow, full: items.length >= MAX_PINS };
}
