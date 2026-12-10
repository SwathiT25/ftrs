import { useState, useEffect, useRef } from 'react';
import { pinAlert } from '../lib/alertPins';
import Sidebar from '../components/Sidebar';
import MapArea from '../components/Map';
import DetailPanel from '../components/DetailPanel';
import TimeBar from '../components/TimeBar';
import { motion, AnimatePresence } from 'framer-motion';
import { useFlight } from '../context/FlightContext';

export default function Dashboard() {
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [timeBarOpen, setTimeBarOpen] = useState(true);
  const { toasts, removeToast, flights, selectFlight, selectedId, selectedFlight, panelsCollapseToken } = useFlight();
  const seenCollapseToken = useRef(panelsCollapseToken);

  // focusOnMap bumps the token: close the flight list (the flight detail panel stays open).
  useEffect(() => {
    if (seenCollapseToken.current === panelsCollapseToken) return;
    seenCollapseToken.current = panelsCollapseToken;
    setSidebarOpen(false);
  }, [panelsCollapseToken]);
  const deepLinkConsumed = useRef(false);

  useEffect(() => {
    if (deepLinkConsumed.current) return;
    const params = new URLSearchParams(window.location.search);
    const hex = params.get('hex');
    if (!hex) { deepLinkConsumed.current = true; return; }
    // Wait for the first flights load: selectFlight resolves a hex to its live row only then,
    // and the detail panel looks the selection up by that row id.
    if (!flights?.length) return;
    deepLinkConsumed.current = true;
    if (params.get('alert') === '1') {
      // opened from an alert (log row): same as a click in the notification bell, aircraft turns red and the map goes to the alert position
      const lat = Number(params.get('lat')), lon = Number(params.get('lon'));
      const hasPos = params.get('lat') && params.get('lon') && Number.isFinite(lat) && Number.isFinite(lon);
      const sev = params.get('sev') || 'critical';
      const alertRow = { hex, callsign: params.get('cs') || hex, anomaly_type: params.get('type') || undefined, severity_level: sev,
        description: params.get('desc') || undefined, detected_at: params.get('at') || undefined, is_anomaly: true, anomaly_severity: sev };
      pinAlert(hex, { severity: sev, type: alertRow.anomaly_type, alertAt: alertRow.detected_at });
      selectFlight(hex, {
        id: hex, hex, status: 'anomaly', callsign: alertRow.callsign,
        lat: hasPos ? lat : null, lon: hasPos ? lon : null, latLon: hasPos ? [lat, lon] : null,
        anomaly_type: alertRow.anomaly_type, severity_level: sev, description: alertRow.description, detected_at: alertRow.detected_at,
        last_seen: alertRow.detected_at, raw: alertRow,
      });
      ['alert', 'sev', 'type', 'at', 'cs', 'lat', 'lon', 'desc'].forEach(k => params.delete(k));
      window.history.replaceState(window.history.state, '', `${window.location.pathname}?${params.toString()}${window.location.hash}`);
      return;
    }
    selectFlight(hex);
  }, [selectFlight, flights]);

  // Mirror the selection into ?hex= (replaceState: no remount, no history entry).
  const syncReady = useRef(false);
  useEffect(() => {
    // Skip the mount run: it sees selectedId=null before the deep-link selection has committed.
    if (!syncReady.current) { syncReady.current = true; return; }
    const params = new URLSearchParams(window.location.search);
    const current = params.get('hex');
    if (selectedId) {
      // selectedId can be a DB row id; the URL wants the aircraft hex.
      const hexParam = selectedFlight?.hex || selectedId;
      if (current && current.toLowerCase() === String(hexParam).toLowerCase()) return;
      params.set('hex', hexParam);
    } else {
      if (!current) return;
      params.delete('hex');
    }
    const query = params.toString();
    window.history.replaceState(window.history.state, '', `${window.location.pathname}${query ? `?${query}` : ''}${window.location.hash}`);
  }, [selectedId, selectedFlight?.hex]);

  // Escape: deselect the flight, or close the flight list when nothing is selected.
  useEffect(() => {
    const onKey = (e) => {
      if (e.key !== 'Escape' || e.defaultPrevented) return;
      const el = document.activeElement;
      const tag = el?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el?.isContentEditable) return;
      if (document.querySelector('[role="dialog"]')) return;
      if (selectedId) selectFlight(null);
      else if (sidebarOpen) setSidebarOpen(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [selectedId, sidebarOpen, selectFlight]);

  return (
    <div className="flex-1 flex flex-col overflow-hidden min-h-0 relative">
      {/* ── Main content row ── */}
      <div className="flex-1 flex overflow-hidden min-h-0 relative">
        {/* Sidebar */}
        <AnimatePresence initial={false}>
          {sidebarOpen && (
            <motion.div
              initial={{ width: 0, opacity: 0 }}
              animate={{ width: 400, opacity: 1 }}
              exit={{ width: 0, opacity: 0 }}
              transition={{ duration: 0.3, ease: [0.23, 1, 0.32, 1] }}
              className="overflow-hidden flex-shrink-0 z-[1002]"
            >
              <Sidebar onClose={() => setSidebarOpen(false)} />
            </motion.div>
          )}
        </AnimatePresence>

        {/* Map + sidebar toggle */}
        <div className="flex-1 flex overflow-hidden relative">
          {/* Floating Filter Options button tab when minimized (Matching Image 3 >>, placed directly below WATCHLIST ONLY) */}
          {!sidebarOpen && (
            <button
              onClick={() => setSidebarOpen(true)}
              className="adsb-filter-toggle absolute left-[14px] top-[60px] z-[1001] flex items-center gap-2.5 p-1 pr-3.5 rounded-xl backdrop-blur-md transition-all duration-300 group cursor-pointer hover:scale-[1.02] active:scale-95"
              title="Expand Filter Options"
            >
              {/* Filter funnel icon (distinct from the rail's >> collapse) */}
              <div className="adsb-filter-toggle-icon w-8 h-8 rounded-lg flex items-center justify-center transition-colors shadow-inner">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                  <polygon points="22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3" />
                </svg>
              </div>
              <div className="flex flex-col items-start">
                <span className="adsb-filter-toggle-label text-[10px] font-mono font-bold tracking-widest uppercase">
                  FILTER OPTIONS
                </span>
                <span className="adsb-filter-toggle-sublabel text-[8px] font-mono font-medium tracking-wide">
                  Click to Expand
                </span>
              </div>
            </button>
          )}

          {/* Vertical edge minimize button when expanded (Matching Image 2 <<) */}
          {sidebarOpen && (
            <button
              onClick={() => setSidebarOpen(false)}
              className="adsb-filter-collapse absolute left-2 top-[14px] z-[1001] w-8 h-8 rounded-xl flex items-center justify-center shadow-lg backdrop-blur-md transition-all cursor-pointer hover:scale-105 active:scale-95"
              title="Minimize Filter Options"
            >
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                <polyline points="11 17 6 12 11 7" />
                <polyline points="18 17 13 12 18 7" />
              </svg>
            </button>
          )}
          <MapArea />
        </div>
      </div>

      {/* ── Time scrubber ── */}
      <TimeBar open={timeBarOpen} onToggle={() => setTimeBarOpen(v => !v)} />

      {/* ── Detail panel — fixed so overflow:hidden on map never clips it ── */}
      <div className="fixed right-0 top-14 bottom-0 z-[2000] pointer-events-none">
        <DetailPanel />
      </div>
    </div>
  );
}
