import { useMemo, useRef } from 'react';
import { Marker, Popup, useMap } from 'react-leaflet';
import { fmtLatLon, fmtLatLonDms, pxClose } from '../../../lib/geo';
import { useMapToolInput } from './toolUtils';
import { pinIcon } from './toolIcons';

// Inside the MapContainer. Always mounted: pins are drawn while the tool is active, or when
// "always show" is on. Clicking the map (tool active) drops a pin; markers are draggable then.
export default function PinTool({ active, pins, isDark, onExit }) {
  const map = useMap();
  const lastRef = useRef(null);

  useMapToolInput(active, {
    onPoint: (latlng) => {
      if (pins.full) return;
      const click = map.latLngToContainerPoint(latlng);
      const prev = lastRef.current;
      if (prev && Date.now() - prev.t < 600 && pxClose(prev.p, click, 4)) return; // double-click's extra click
      lastRef.current = { t: Date.now(), p: click };
      const lat = Number(latlng.lat.toFixed(6)); const lon = Number(latlng.wrap().lng.toFixed(6));
      pins.add(lat, lon, fmtLatLon(lat, lon, 4));
    },
    onKey: (key) => { if (key === 'Escape') onExit(); },
  });

  const show = active || pins.alwaysShow;
  const icons = useMemo(() => pins.items.map((p, i) => pinIcon({ n: i + 1, name: p.name, isDark })), [pins.items, isDark]);
  if (!show) return null;

  return (
    <>
      {pins.items.map((p, i) => (
        <Marker key={p.id} position={[p.lat, p.lon]} icon={icons[i]} draggable={active} keyboard={false}
          zIndexOffset={800}
          eventHandlers={{
            dragend: (e) => {
              const ll = e.target.getLatLng();
              const lat = Number(ll.lat.toFixed(6)); const lon = Number(ll.wrap().lng.toFixed(6));
              pins.update(p.id, { lat, lon });
            },
          }}>
          <Popup>
            <div style={{ font: '600 11px ui-monospace,monospace', minWidth: 150 }}>
              <div style={{ fontWeight: 800, marginBottom: 2 }}>{p.name}</div>
              <div>{fmtLatLon(p.lat, p.lon)}</div>
              <div style={{ opacity: 0.7 }}>{fmtLatLonDms(p.lat, p.lon)}</div>
              <button type="button" onClick={() => { map.closePopup(); pins.remove(p.id); }}
                style={{ marginTop: 6, padding: '2px 8px', border: '1px solid #e11d48', color: '#e11d48', borderRadius: 6, cursor: 'pointer', background: 'transparent', font: '700 10px ui-monospace,monospace' }}>
                REMOVE
              </button>
            </div>
          </Popup>
        </Marker>
      ))}
    </>
  );
}
