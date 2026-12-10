import { useState } from 'react';
import { parseLatLon, fmtLatLon, fmtLatLonDms, haversineKm, initialBearingDeg, fmtDist, fmtBearing } from '../../../lib/geo';
import ToolPanelShell, { PanelButton } from './ToolPanelShell';
import { toolTheme, copyText } from './toolUtils';
import { MAX_PINS } from './pins';

export default function PinPanel({ pins, isDark, onClose, onFlyTo, selectedLatLon }) {
  const t = toolTheme(isDark);
  const [coords, setCoords] = useState('');
  const [name, setName] = useState('');
  const [error, setError] = useState('');
  const [dms, setDms] = useState(false);
  const [editId, setEditId] = useState(null);
  const [editName, setEditName] = useState('');
  const [confirmClear, setConfirmClear] = useState(false);
  const [copied, setCopied] = useState('');

  const submit = () => {
    const ll = parseLatLon(coords);
    if (!ll) { setError('Enter lat, lon: 28.6139, 77.2090 | 28.6139N 77.2090E | 28°36\'50"N 77°12\'32"E (lat ±90, lon ±180).'); return; }
    if (pins.full) { setError(`Limit of ${MAX_PINS} pins reached.`); return; }
    const lat = Number(ll.lat.toFixed(6)); const lon = Number(ll.lon.toFixed(6));
    pins.add(lat, lon, name.trim() || fmtLatLon(lat, lon, 4));
    onFlyTo(lat, lon);
    setCoords(''); setName(''); setError('');
  };
  const onKey = (e) => { if (e.key === 'Enter') { e.preventDefault(); submit(); } };
  const copy = async (p) => {
    setCopied((await copyText(fmtLatLon(p.lat, p.lon))) ? p.id : '');
    setTimeout(() => setCopied(''), 1500);
  };

  const input = 'w-full rounded-md border px-2 py-1 text-[10px] focus:outline-none focus:border-[#3B82F6]';
  const inputStyle = { backgroundColor: t.rowBg, borderColor: error ? '#f43f5e' : t.border, color: t.text };

  return (
    <ToolPanelShell title="PIN" isDark={isDark} onClose={onClose}>
      <div style={{ color: t.muted }} className="leading-snug">
        Type coordinates below, or click the map to drop a pin. Drag a pin to adjust it.
      </div>
      <input className={input} style={inputStyle} placeholder={'28.6139, 77.2090  or  28°36\'50"N 77°12\'32"E'} value={coords}
        aria-label="Coordinates" onChange={e => { setCoords(e.target.value); setError(''); }} onKeyDown={onKey} />
      <input className={input} style={inputStyle} placeholder="Name (optional)" value={name} maxLength={60}
        aria-label="Pin name" onChange={e => setName(e.target.value)} onKeyDown={onKey} />
      {error && <div role="alert" className="text-[#f43f5e] leading-snug">{error}</div>}
      <div className="flex items-center gap-1.5 flex-wrap">
        <PanelButton isDark={isDark} primary onClick={submit} disabled={!coords.trim()}>ADD PIN</PanelButton>
        <label className="flex items-center gap-1.5 cursor-pointer ml-auto" style={{ color: t.text }}>
          <input type="checkbox" checked={pins.alwaysShow} onChange={e => pins.setAlwaysShow(e.target.checked)} style={{ accentColor: t.accent }} />
          Always show pins
        </label>
      </div>

      <div className="flex items-center justify-between pt-1">
        <span className="font-bold tracking-wider" style={{ color: t.muted }}>PINS ({pins.items.length}/{MAX_PINS})</span>
        <PanelButton isDark={isDark} onClick={() => setDms(v => !v)}>{dms ? 'DMS' : 'DECIMAL'}</PanelButton>
      </div>
      {pins.items.length === 0 && <div style={{ color: t.muted }}>None yet.</div>}
      {pins.items.map((p, i) => {
        const rel = selectedLatLon
          ? `${fmtDist(haversineKm(selectedLatLon, [p.lat, p.lon]))} · ${fmtBearing(initialBearingDeg(selectedLatLon, [p.lat, p.lon]))} from selected`
          : '';
        return (
          <div key={p.id} className="rounded-lg px-2 py-1 flex flex-col gap-1" style={{ backgroundColor: t.rowBg }}>
            {editId === p.id ? (
              <input className={input} style={inputStyle} value={editName} autoFocus maxLength={60}
                onChange={e => setEditName(e.target.value)}
                onBlur={() => { const n = editName.trim(); if (n) pins.update(p.id, { name: n }); setEditId(null); }}
                onKeyDown={e => { if (e.key === 'Enter') e.currentTarget.blur(); }} />
            ) : (
              <div className="font-bold truncate"><span style={{ color: '#c026d3' }}>{i + 1}</span> {p.name}</div>
            )}
            <div style={{ color: t.muted }}>{dms ? fmtLatLonDms(p.lat, p.lon) : fmtLatLon(p.lat, p.lon)}</div>
            {rel && <div style={{ color: t.accent }}>{rel}</div>}
            <div className="flex items-center gap-1 flex-wrap">
              <PanelButton isDark={isDark} onClick={() => onFlyTo(p.lat, p.lon)}>FLY TO</PanelButton>
              <PanelButton isDark={isDark} onClick={() => copy(p)}>{copied === p.id ? 'COPIED' : 'COPY'}</PanelButton>
              <PanelButton isDark={isDark} onClick={() => { setEditId(p.id); setEditName(p.name); }}>RENAME</PanelButton>
              <PanelButton isDark={isDark} onClick={() => pins.remove(p.id)}>REMOVE</PanelButton>
            </div>
          </div>
        );
      })}
      {pins.items.length > 0 && (
        <div className="flex items-center gap-1.5">
          <PanelButton isDark={isDark} onClick={() => { if (confirmClear) { pins.clear(); setConfirmClear(false); } else setConfirmClear(true); }}>
            {confirmClear ? 'CONFIRM: CLEAR ALL' : 'CLEAR ALL'}
          </PanelButton>
          {confirmClear && <PanelButton isDark={isDark} onClick={() => setConfirmClear(false)}>CANCEL</PanelButton>}
        </div>
      )}
    </ToolPanelShell>
  );
}
