import { useMemo, useState } from 'react';
import { polygonAreaKm2, polygonPerimeterKm, isSelfIntersecting, fmtArea, fmtDist } from '../../../lib/geo';
import { useFlight } from '../../../context/FlightContext';
import ToolPanelShell, { PanelButton } from './ToolPanelShell';
import { toolTheme } from './toolUtils';
import { MAX_SAVED_POLYGONS } from './savedPolygons';
import { api } from '../../../lib/api';

const LIST_CAP = 300;

const typeOf = (f) => String(f?.type || f?.aircraft_category || 'unknown').toLowerCase();

export default function AreaPanel({
  area, onClearArea, onClose, isDark,
  statsSource, setStatsSource, insideFlights, onlyInside, setOnlyInside, saved,
}) {
  const t = toolTheme(isDark);
  const { selectFlight } = useFlight();
  const [name, setName] = useState('');
  const [editId, setEditId] = useState(null);
  const [editName, setEditName] = useState('');
  const [note, setNote] = useState('');

  const savedSubject = statsSource !== 'active' ? saved.items.find(p => p.id === statsSource) : null;
  const subject = useMemo(() => {
    if (savedSubject) return { name: savedSubject.name, points: savedSubject.points, areaKm2: savedSubject.area_km2, perimeterKm: savedSubject.perimeter_km, saved: true };
    if (area.closed && area.points.length >= 3) {
      return { name: 'Drawn polygon', points: area.points, areaKm2: polygonAreaKm2(area.points), perimeterKm: polygonPerimeterKm(area.points), saved: false };
    }
    return null;
  }, [savedSubject, area]);
  const selfX = useMemo(() => (subject ? isSelfIntersecting(subject.points) : false), [subject]);

  const breakdown = useMemo(() => {
    const m = new Map();
    for (const f of insideFlights) m.set(typeOf(f), (m.get(typeOf(f)) || 0) + 1);
    return [...m.entries()].sort((a, b) => b[1] - a[1]);
  }, [insideFlights]);
  const listed = useMemo(() => [...insideFlights]
    .sort((a, b) => String(a.callsign || a.hex || '').localeCompare(String(b.callsign || b.hex || '')))
    .slice(0, LIST_CAP), [insideFlights]);

  const [exporting, setExporting] = useState(false);
  // ZIP: the polygon as GeoJSON plus every aircraft counted inside, with all the metadata the platform holds for it (CSV, Excel, GeoJSON)
  const exportZip = async () => {
    if (!subject || exporting) return;
    setExporting(true); setNote('Preparing the ZIP (reading today’s observations)…');
    try {
      const { blob, name: fname } = await api.areaExport.zip({
        name: subject.saved ? subject.name : (name.trim() || 'Polygon'),
        points: subject.points, area_km2: subject.areaKm2, perimeter_km: subject.perimeterKm,
        flights: insideFlights.map(f => ({ ...(f.raw || {}), hex: f.raw?.hex || f.hex, callsign: f.raw?.callsign ?? f.callsign })),
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url; a.download = fname;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      setNote(`Downloaded ${insideFlights.length.toLocaleString('en-US')} aircraft.`);
    } catch (e) {
      setNote(`Export failed: ${e.message}`);
    } finally {
      setExporting(false);
    }
  };

  const savePoly = () => {
    if (!subject || subject.saved) return;
    if (saved.full) { setNote(`Limit of ${MAX_SAVED_POLYGONS} saved polygons reached.`); return; }
    const id = `poly_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`;
    saved.add({
      id, name: name.trim() || `Polygon ${saved.items.length + 1}`, points: subject.points,
      area_km2: subject.areaKm2, perimeter_km: subject.perimeterKm,
      created_at: new Date().toISOString(), shown: true, pinned: false,
    });
    setName(''); setNote('Saved.'); setStatsSource(id); onClearArea();
  };

  const input = 'w-full rounded-md border px-2 py-1 text-[10px] focus:outline-none focus:border-[#3B82F6]';
  const inputStyle = { backgroundColor: t.rowBg, borderColor: t.border, color: t.text };

  return (
    <ToolPanelShell title="AREA" isDark={isDark} onClose={onClose} width={320}>
      <div style={{ color: t.muted }} className="leading-snug">
        {area.closed
          ? 'Polygon closed. Backspace reopens it, Esc clears.'
          : area.points.length
            ? `${area.points.length} vertices. Click the first vertex, double-click or Enter to close. Backspace undoes, Esc clears.`
            : 'Click the map to add vertices.'}
      </div>

      {subject && (
        <div className="rounded-lg px-2 py-1.5 flex flex-col gap-0.5" style={{ backgroundColor: t.rowBg }}>
          <div className="font-bold truncate" style={{ color: t.accent }}>{subject.name}</div>
          <div><span style={{ color: t.muted }}>Area </span><b>{fmtArea(subject.areaKm2)}</b></div>
          <div><span style={{ color: t.muted }}>Perimeter </span><b>{fmtDist(subject.perimeterKm)}</b></div>
          <div><span style={{ color: t.muted }}>Vertices </span><b>{subject.points.length.toLocaleString('en-US')}</b></div>
          {selfX && <div className="font-bold text-amber-500">Warning: edges cross each other, area and containment may be unreliable.</div>}
        </div>
      )}

      {subject && (
        <div className="flex flex-col gap-1.5">
          <div className="flex items-center justify-between">
            <span className="font-bold tracking-wider" style={{ color: t.muted }}>AIRCRAFT INSIDE</span>
            <span className="text-[13px] font-bold">{insideFlights.length.toLocaleString('en-US')}</span>
          </div>
          <label className="flex items-center gap-2 cursor-pointer" style={{ color: t.text }}>
            <input type="checkbox" checked={onlyInside} onChange={e => setOnlyInside(e.target.checked)} style={{ accentColor: t.accent }} />
            <span>Show only aircraft inside</span>
          </label>
          {breakdown.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {breakdown.map(([k, n]) => (
                <span key={k} className="px-1.5 py-0.5 rounded-md border uppercase" style={{ borderColor: t.border, color: t.muted }}>
                  {k} <b style={{ color: t.text }}>{n.toLocaleString('en-US')}</b>
                </span>
              ))}
            </div>
          )}
          {listed.length > 0 && (
            <div className="rounded-lg border overflow-y-auto" style={{ borderColor: t.border, maxHeight: 140 }}>
              {listed.map(f => (
                <button key={f.id || f.hex} type="button" onClick={() => selectFlight(f.id, f)}
                  className="w-full grid grid-cols-[1fr_auto_auto] gap-2 px-2 py-1 text-left cursor-pointer hover:bg-[#3B82F6]/15"
                  style={{ color: t.text }}>
                  <span className="truncate font-bold">{String(f.callsign || f.hex || f.id).toUpperCase()}</span>
                  <span className="uppercase" style={{ color: t.muted }}>{typeOf(f)}</span>
                  <span className="text-right" style={{ color: t.muted }}>
                    {Number.isFinite(Number(f.altitude)) ? `${Number(f.altitude).toLocaleString('en-US')} ft` : '-'}
                  </span>
                </button>
              ))}
              {insideFlights.length > listed.length && (
                <div className="px-2 py-1" style={{ color: t.muted }}>+{(insideFlights.length - listed.length).toLocaleString('en-US')} more</div>
              )}
            </div>
          )}
        </div>
      )}

      {subject && (
        <div className="flex flex-col gap-1.5">
          {!subject.saved && (
            <input className={input} style={inputStyle} placeholder="Name to save" value={name} maxLength={60}
              onChange={e => { setName(e.target.value); setNote(''); }}
              onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); savePoly(); } }} />
          )}
          <div className="flex items-center gap-1.5 flex-wrap">
            {!subject.saved && <PanelButton isDark={isDark} primary onClick={savePoly}>SAVE</PanelButton>}
            <PanelButton isDark={isDark} primary disabled={exporting} onClick={exportZip}
              title="ZIP: the polygon (GeoJSON), an Excel workbook (current position of every listed aircraft with all metadata, and all of today's observations of those aircraft) and the aircraft as GeoJSON points">
              {exporting ? 'EXPORTING…' : 'EXPORT ZIP'}
            </PanelButton>
            <PanelButton isDark={isDark} onClick={onClearArea} disabled={!area.points.length}>CLEAR</PanelButton>
            <span style={{ color: t.muted }}>{note}</span>
          </div>
        </div>
      )}

      <div className="flex flex-col gap-1">
        <div className="font-bold tracking-wider" style={{ color: t.muted }}>
          SAVED ({saved.items.length}/{MAX_SAVED_POLYGONS})
        </div>
        {saved.items.length === 0 && <div style={{ color: t.muted }}>None yet.</div>}
        {saved.items.map(p => (
          <div key={p.id} className="rounded-lg px-2 py-1 flex flex-col gap-1 border"
            style={{ backgroundColor: t.rowBg, borderColor: statsSource === p.id ? t.accent : 'transparent' }}>
            {editId === p.id ? (
              <input className={input} style={inputStyle} value={editName} autoFocus maxLength={60}
                onChange={e => setEditName(e.target.value)}
                onBlur={() => { const n = editName.trim(); if (n) saved.update(p.id, { name: n }); setEditId(null); }}
                onKeyDown={e => { if (e.key === 'Enter') e.currentTarget.blur(); if (e.key === 'Escape') { e.stopPropagation(); setEditId(null); } }} />
            ) : (
              <button type="button" className="text-left font-bold truncate cursor-pointer" style={{ color: t.text }}
                title="Use for aircraft stats" onClick={() => setStatsSource(p.id)}>{p.name}</button>
            )}
            <div style={{ color: t.muted }}>{fmtArea(p.area_km2)}</div>
            <div className="flex items-center gap-1 flex-wrap">
              <PanelButton isDark={isDark} onClick={() => saved.update(p.id, { shown: !p.shown })}>{p.shown ? 'HIDE' : 'SHOW'}</PanelButton>
              <PanelButton isDark={isDark} onClick={() => saved.update(p.id, { pinned: !p.pinned })}
                title="Keep drawn on the map after this tool is closed">{p.pinned ? 'UNPIN' : 'ALWAYS SHOW'}</PanelButton>
              <PanelButton isDark={isDark} onClick={() => { setEditId(p.id); setEditName(p.name); }}>RENAME</PanelButton>
              <PanelButton isDark={isDark} onClick={() => { saved.remove(p.id); if (statsSource === p.id) setStatsSource('active'); }}>DELETE</PanelButton>
            </div>
          </div>
        ))}
      </div>
    </ToolPanelShell>
  );
}
