/**
 * mapWrap.js -- the ADS-B map's side of lib/worldWrap.js: the shared helpers plus a react-leaflet hook.
 */
import { useEffect, useState } from 'react';
import { useMap } from 'react-leaflet';

export { wrapLonNear, unwrapLons, wrapFeatureCollection } from '../../../../lib/worldWrap';

/**
 * The map centre's longitude, snapped to `step` degrees and updated after each move. Layers that rebuild their shapes
 * (GeoJSON, polygons) key on it, so they rebuild only when the view has moved by a step, not on every pan.
 */
export function useWrapRef(step = 30) {
  const map = useMap();
  const snap = () => Math.round(map.getCenter().lng / step) * step;
  const [ref, setRef] = useState(snap);
  useEffect(() => {
    const onMove = () => setRef(snap());
    map.on('moveend', onMove);
    return () => { map.off('moveend', onMove); };
  }, [map, step]); // eslint-disable-line react-hooks/exhaustive-deps
  return ref;
}
