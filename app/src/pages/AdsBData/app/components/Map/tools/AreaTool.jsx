import { Fragment, useEffect, useMemo, useState } from 'react';
import { Polyline, Polygon, Marker, useMap } from 'react-leaflet';
import { polygonAreaKm2, centroid, fmtArea, pxClose } from '../../../lib/geo';
import { useMapToolInput, useZoomTick, EMPTY_AREA } from './toolUtils';
import { HALO, divAt, squareIcon, centredPill } from './toolIcons';

const CORE = '#22d3ee';
const SAVED = '#fbbf24';
const CLOSE_PX = 10;
const DUP_PX = 4;
const base = { lineCap: 'round', lineJoin: 'round' };

// Dark halo under a bright outline, for any ring.
function Outline({ positions, color, dashed, fill, closed = true }) {
  const Shape = closed ? Polygon : Polyline;
  return (
    <>
      <Shape positions={positions} interactive={false} pathOptions={{ ...base, color: HALO, weight: 6, fill: false, opacity: dashed ? 0.5 : 0.65 }} />
      <Shape positions={positions} interactive={false}
        pathOptions={{ ...base, color, weight: 2.5, dashArray: dashed ? '7 6' : undefined, fillColor: color, fillOpacity: fill, fill: closed }} />
    </>
  );
}

// Rendered inside the MapContainer, always mounted so pinned saved polygons stay drawn after the
// tool closes. `saved` is the already-filtered list of saved polygons to draw.
export default function AreaTool({ active, area, setArea, saved, isDark, onExit }) {
  const map = useMap();
  useZoomTick();
  const { points, closed } = area;
  const [cursor, setCursor] = useState(null);

  useMapToolInput(active, {
    onPoint: (latlng) => setArea(a => {
      if (a.closed) return a;
      const click = map.latLngToContainerPoint(latlng);
      if (a.points.length >= 3 && pxClose(map.latLngToContainerPoint(a.points[0]), click, CLOSE_PX)) return { ...a, closed: true };
      const prev = a.points[a.points.length - 1];
      if (prev && pxClose(map.latLngToContainerPoint(prev), click, DUP_PX)) return a; // duplicate / double-click clicks
      return { ...a, points: [...a.points, [latlng.lat, latlng.lng]] };
    }),
    onDouble: () => setArea(a => (!a.closed && a.points.length >= 3 ? { ...a, closed: true } : a)),
    onFinish: () => setArea(a => (!a.closed && a.points.length >= 3 ? { ...a, closed: true } : a)),
    onMove: (latlng) => setCursor([latlng.lat, latlng.lng]),
    onKey: (key) => {
      if (key === 'Escape') {
        if (points.length) setArea(EMPTY_AREA); else onExit();
      } else if (key === 'Enter') {
        setArea(a => (!a.closed && a.points.length >= 3 ? { ...a, closed: true } : a));
      } else if (key === 'Backspace') {
        setArea(a => ({ closed: false, points: a.points.slice(0, -1) }));
      }
    },
  });

  useEffect(() => { if (!active) setCursor(null); }, [active]);

  const activeArea = useMemo(() => (closed && points.length >= 3 ? polygonAreaKm2(points) : 0), [closed, points]);
  const activeCenter = useMemo(() => (closed && points.length >= 3 ? centroid(points) : null), [closed, points]);
  const savedMeta = useMemo(() => saved.map(p => ({ p, center: centroid(p.points) })), [saved]);

  const drawing = active && !closed && points.length > 0;
  const preview = drawing && cursor ? [...points, cursor] : points;
  const nearFirst = drawing && cursor && points.length >= 3
    && pxClose(map.latLngToContainerPoint(points[0]), map.latLngToContainerPoint(cursor), CLOSE_PX);

  return (
    <>
      {savedMeta.map(({ p, center }) => (
        <Fragment key={p.id}>
          <Outline positions={p.points} color={SAVED} fill={0.1} />
          {center && (
            <Marker position={center} interactive={false} keyboard={false}
              icon={divAt(centredPill(`${p.name} · ${fmtArea(p.area_km2)}`, 0, 0, { isDark, tone: 'total', accent: '#b45309' }))} />
          )}
        </Fragment>
      ))}

      {active && closed && points.length >= 3 && (
        <>
          <Outline positions={points} color={CORE} fill={0.14} />
          {activeCenter && (
            <Marker position={activeCenter} interactive={false} keyboard={false}
              icon={divAt(centredPill(fmtArea(activeArea), 0, 0, { isDark, tone: 'total', accent: '#0e7490' }))} />
          )}
        </>
      )}

      {drawing && preview.length >= 2 && (
        <Outline positions={preview} color={CORE} dashed fill={0.08} closed={preview.length >= 3} />
      )}

      {active && points.map((pt, i) => (
        <Marker key={`v${i}`} position={pt} interactive={false} keyboard={false} zIndexOffset={400}
          icon={squareIcon({ color: CORE, highlight: i === 0 && nearFirst, size: closed ? 8 : 10 })} />
      ))}
      {nearFirst && (
        <Marker position={points[0]} interactive={false} keyboard={false} zIndexOffset={450}
          icon={divAt(`<div style="position:absolute;left:14px;top:-26px;pointer-events:none">${
            `<div style="white-space:nowrap;padding:1px 6px;border-radius:999px;font:700 9px/14px ui-monospace,monospace;background:#16a34a;color:#fff;border:1px solid #fff">Close here</div>`}</div>`)} />
      )}
    </>
  );
}
