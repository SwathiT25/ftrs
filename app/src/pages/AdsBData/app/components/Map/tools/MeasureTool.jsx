import { Fragment, useCallback, useEffect, useMemo, useState } from 'react';
import { Polyline, CircleMarker, Marker, useMap } from 'react-leaflet';
import { greatCirclePoints, haversineKm, initialBearingDeg, fmtDist, fmtBearing, pxClose } from '../../../lib/geo';
import {
  useMapToolInput, useZoomTick, snapToFlight, flightLabel, measureLegs, EMPTY_MEASURE,
} from './toolUtils';
import { HALO, divAt, arrowIcon, vertexIcon, centredPill, stackHtml, pill } from './toolIcons';

const CORE = '#38bdf8';
const DUP_PX = 4;
const evenSegments = (a, b) => 2 * Math.min(32, Math.max(1, Math.ceil(haversineKm(a, b) / 200)));
const pathBase = { lineCap: 'round', lineJoin: 'round' };

// Rendered inside the MapContainer. State lives in WorldMap so the panel can share it.
export default function MeasureTool({ active, state, setState, flights, isDark, onExit }) {
  const map = useMap();
  useZoomTick();
  const { points, finished, speedKts } = state;
  const [cursor, setCursor] = useState(null); // { lat, lon, snap }

  const pointAt = useCallback((latlng) => {
    const snap = snapToFlight(map, flights, latlng);
    return snap
      ? { lat: snap.latLon[0], lon: snap.latLon[1], label: flightLabel(snap) }
      : { lat: latlng.lat, lon: latlng.lng, label: '' };
  }, [map, flights]);

  useMapToolInput(active, {
    onPoint: (latlng) => {
      const p = pointAt(latlng);
      setState(s => {
        if (s.finished) return { points: [p], finished: false, speedKts: null };
        const last = s.points[s.points.length - 1];
        // A click (or the two clicks of a double-click) landing on the previous point adds nothing.
        if (last && pxClose(map.latLngToContainerPoint([last.lat, last.lon]), map.latLngToContainerPoint([p.lat, p.lon]), DUP_PX)) return s;
        return { ...s, points: [...s.points, p] };
      });
    },
    onDouble: () => setState(s => (!s.finished && s.points.length >= 2 ? { ...s, finished: true } : s)),
    onFinish: () => setState(s => (!s.finished && s.points.length >= 2 ? { ...s, finished: true } : s)),
    onMove: (latlng) => setCursor(prev => {
      const snap = snapToFlight(map, flights, latlng);
      const next = snap ? { lat: snap.latLon[0], lon: snap.latLon[1], snap: true } : { lat: latlng.lat, lon: latlng.lng, snap: false };
      return prev && prev.lat === next.lat && prev.lon === next.lon ? prev : next;
    }),
    onKey: (key) => {
      if (key === 'Escape') {
        if (points.length) setState(EMPTY_MEASURE); else onExit();
      } else if (key === 'Enter') {
        setState(s => (!s.finished && s.points.length >= 2 ? { ...s, finished: true } : s));
      } else if (key === 'Backspace') {
        setState(s => ({ ...s, finished: false, points: s.points.slice(0, -1) }));
      }
    },
  });

  useEffect(() => { if (!active) setCursor(null); }, [active]);

  const legPaths = useMemo(() => {
    const out = [];
    for (let i = 1; i < points.length; i += 1) {
      const a = [points[i - 1].lat, points[i - 1].lon]; const b = [points[i].lat, points[i].lon];
      const seg = evenSegments(a, b);
      const line = greatCirclePoints(a, b, seg);
      const h = seg / 2;
      out.push({ line, mid: line[h], brg: initialBearingDeg(line[h - 1], line[h + 1]), km: haversineKm(a, b) });
    }
    return out;
  }, [points]);
  const { legs, totalKm } = useMemo(() => measureLegs(points, speedKts), [points, speedKts]);

  if (!active && !points.length) return null;

  const px = (ll) => map.latLngToContainerPoint(ll);
  const last = points[points.length - 1];
  const live = active && !finished && last && cursor;
  let rubber = null;
  if (live) {
    const a = [last.lat, last.lon]; const b = [cursor.lat, cursor.lon];
    rubber = { line: greatCirclePoints(a, b, evenSegments(a, b)), km: haversineKm(a, b), brg: initialBearingDeg(a, b) };
  }

  return (
    <>
      {/* lines: dark halo under a bright core */}
      {legPaths.map((l, i) => (
        <Fragment key={`l${i}`}>
          <Polyline positions={l.line} interactive={false} pathOptions={{ ...pathBase, color: HALO, weight: 6 }} />
          <Polyline positions={l.line} interactive={false} pathOptions={{ ...pathBase, color: CORE, weight: 2.5, opacity: 1 }} />
        </Fragment>
      ))}
      {rubber && (
        <>
          <Polyline positions={rubber.line} interactive={false} pathOptions={{ ...pathBase, color: HALO, weight: 5, opacity: 0.6 }} />
          <Polyline positions={rubber.line} interactive={false} pathOptions={{ ...pathBase, color: CORE, weight: 2.2, dashArray: '7 6' }} />
        </>
      )}

      {/* direction arrows and leg labels (labels sit beside the line, not on it) */}
      {legPaths.map((l, i) => {
        const a = px(points[i]); const b = px(points[i + 1] ? points[i + 1] : points[i]);
        const pxLen = Math.hypot(a.x - b.x, a.y - b.y);
        const text = `${fmtDist(l.km)} · ${fmtBearing(l.brg)}`;
        const th = (l.brg * Math.PI) / 180;
        let nx = -Math.cos(th); let ny = -Math.sin(th);
        if (ny > 1e-6 || (Math.abs(ny) <= 1e-6 && nx < 0)) { nx = -nx; ny = -ny; }
        const w = text.length * 5.6 + 14;
        const off = (w / 2) * Math.abs(nx) + 8 * Math.abs(ny) + 9;
        return (
          <Fragment key={`a${i}`}>
            {pxLen > 44 && <Marker position={l.mid} interactive={false} keyboard={false} icon={arrowIcon(l.brg, CORE)} />}
            {pxLen > text.length * 5.6 + 40 && (
              <Marker position={l.mid} interactive={false} keyboard={false}
                icon={divAt(centredPill(text, nx * off, ny * off, { isDark }))} />
            )}
          </Fragment>
        );
      })}

      {/* vertices, callsign / ETA chips, total pill */}
      {points.map((p, i) => {
        const isLast = i === points.length - 1;
        const kind = i === 0 ? 'start' : (isLast && finished ? 'end' : 'mid');
        const items = [];
        if (p.label) items.push(pill(p.label, { isDark }));
        const eta = i > 0 ? legs[i - 1]?.eta : '';
        if (eta) items.push(pill(`≈ ${eta} at ${Math.round(speedKts)} kts`, { isDark }));
        if (isLast && finished && points.length > 1) items.push(pill(`Total ${fmtDist(totalKm)}`, { isDark, tone: 'total', accent: '#0284c7' }));
        let side = 'right';
        if (i > 0) side = px(p).x - px(points[i - 1]).x >= 0 ? 'right' : 'left';
        else if (points[1]) side = px(points[1]).x - px(p).x > 0 ? 'left' : 'right';
        return (
          <Fragment key={`p${i}`}>
            <Marker position={[p.lat, p.lon]} interactive={false} keyboard={false} zIndexOffset={500}
              icon={vertexIcon({ kind, n: i === 0 ? 'A' : i + 1, color: CORE, snapped: Boolean(p.label) })} />
            {items.length > 0 && (
              <Marker position={[p.lat, p.lon]} interactive={false} keyboard={false} zIndexOffset={400}
                icon={divAt(stackHtml(items, side))} />
            )}
          </Fragment>
        );
      })}

      {/* hover state: snap ring on an aircraft, small ring otherwise */}
      {live && (
        <CircleMarker center={[cursor.lat, cursor.lon]} radius={cursor.snap ? 12 : 4} interactive={false}
          pathOptions={{ color: cursor.snap ? '#22c55e' : '#ffffff', weight: cursor.snap ? 2.5 : 1.5, fillColor: CORE, fillOpacity: cursor.snap ? 0.15 : 0.9 }} />
      )}
      {rubber && (() => {
        const a = px([last.lat, last.lon]); const c = px([cursor.lat, cursor.lon]);
        const side = c.x - a.x >= 0 ? 'right' : 'left';
        const items = [
          pill(`${fmtDist(rubber.km)} · ${fmtBearing(rubber.brg)}`, { isDark }),
          pill(`Total ${fmtDist(totalKm + rubber.km)}`, { isDark, tone: 'total', accent: '#0284c7' }),
        ];
        if (cursor.snap) {
          const f = snapToFlight(map, flights, { lat: cursor.lat, lng: cursor.lon });
          if (f) items.unshift(pill(flightLabel(f), { isDark }));
        }
        return (
          <Marker position={[cursor.lat, cursor.lon]} interactive={false} keyboard={false} zIndexOffset={600}
            icon={divAt(stackHtml(items, side).replace('top:-9px', 'top:12px'))} />
        );
      })()}
    </>
  );
}
