import { Fragment, memo, useEffect } from 'react';
import { Circle, Polygon, Marker, useMap } from 'react-leaflet';
import { divAt, centredPill } from '../tools/toolIcons';
import { AREA_COLOR, PREVIEW_COLOR, geometryPositions, settingsSummary } from './areaUtils';

// Fills do not take clicks, so aircraft underneath stay selectable.
function Shape({ a, color, dashed, isDark, label }) {
  const opts = { color, weight: 2.5, fillColor: color, fillOpacity: dashed ? 0.1 : 0.14, dashArray: dashed ? '7 6' : undefined };
  const center = [a.center_lat, a.center_lon];
  return (
    <>
      {a.shape === 'circle'
        ? <Circle center={center} radius={Number(a.radius_km) * 1000} interactive={false} pathOptions={opts} />
        : <Polygon positions={geometryPositions(a.geometry)} interactive={false} pathOptions={opts} />}
      {label && (
        <Marker position={center} interactive={false} keyboard={false}
          icon={divAt(centredPill(label, 0, 0, { isDark, tone: 'total', accent: color === PREVIEW_COLOR ? '#b45309' : '#7c3aed' }))} />
      )}
    </>
  );
}

/** Saved areas (violet), an unsaved circle being edited, and the import preview (amber, dashed). */
const UserAreasLayer = memo(function UserAreasLayer({ areas, show, draftCircle, preview, isDark }) {
  return (
    <>
      {show && areas.map(a => <Shape key={a.id} a={a} color={AREA_COLOR} isDark={isDark}
        label={`${a.name} · ${settingsSummary(a.settings)}`} />)}
      {draftCircle && Number.isFinite(draftCircle.lat) && Number.isFinite(draftCircle.lon) && Number.isFinite(draftCircle.radius_km) && draftCircle.radius_km > 0 && (
        <Circle center={[draftCircle.lat, draftCircle.lon]} radius={draftCircle.radius_km * 1000} interactive={false}
          pathOptions={{ color: AREA_COLOR, weight: 2.5, dashArray: '6 6', fillColor: AREA_COLOR, fillOpacity: 0.2 }} />
      )}
      {(preview || []).map(a => <Fragment key={`p${a.index}`}><Shape a={a} color={PREVIEW_COLOR} dashed isDark={isDark} label={a.name} /></Fragment>)}
    </>
  );
});
export default UserAreasLayer;

/** Fit the map to an area's bounding box ({bbox:[minLon,minLat,maxLon,maxLat], t}) whenever `target` changes. */
export function AreaFlyTo({ target }) {
  const map = useMap();
  useEffect(() => {
    if (!target?.bbox) return;
    const [w, s, e, n] = target.bbox;
    map.fitBounds([[s, w], [n, e]], { padding: [60, 60], maxZoom: 12 });
  }, [target, map]);
  return null;
}
