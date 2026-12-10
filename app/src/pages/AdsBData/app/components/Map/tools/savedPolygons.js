import { useCallback, useState } from 'react';

export const SAVED_POLYGONS_KEY = 'adsb_saved_polygons';
export const MAX_SAVED_POLYGONS = 50;

function valid(p) {
  return p && typeof p.id === 'string' && Array.isArray(p.points) && p.points.length >= 3
    && p.points.every(pt => Array.isArray(pt) && Number.isFinite(pt[0]) && Number.isFinite(pt[1]));
}

export function loadSavedPolygons() {
  try {
    const raw = window.localStorage.getItem(SAVED_POLYGONS_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed.filter(valid).slice(0, MAX_SAVED_POLYGONS) : [];
  } catch { return []; }
}

function persist(items) {
  try { window.localStorage.setItem(SAVED_POLYGONS_KEY, JSON.stringify(items)); } catch { /* storage unavailable */ }
}

/** Saved polygons: [{id, name, points:[[lat,lon]], area_km2, perimeter_km, created_at, shown, pinned}] */
export function useSavedPolygons() {
  const [items, setItems] = useState(loadSavedPolygons);
  const commit = useCallback((fn) => {
    setItems(prev => { const next = fn(prev); persist(next); return next; });
  }, []);
  const add = useCallback((poly) => commit(prev => (
    prev.length >= MAX_SAVED_POLYGONS ? prev : [...prev, poly])), [commit]);
  const update = useCallback((id, patch) => commit(prev => prev.map(p => (p.id === id ? { ...p, ...patch } : p))), [commit]);
  const remove = useCallback((id) => commit(prev => prev.filter(p => p.id !== id)), [commit]);
  return { items, add, update, remove, full: items.length >= MAX_SAVED_POLYGONS };
}
