import { useState } from 'react';
import ToolPanelShell, { PanelButton } from '../tools/ToolPanelShell';
import { toolTheme } from '../tools/toolUtils';
import { fmtArea } from '../../../lib/geo';
import { api } from '../../../lib/api';
import { settingsSummary } from './areaUtils';
import { STATUS_LABEL, STATUS_TONE } from './scheduleUtils';

/** The user's areas: zoom, edit, switch alerts on/off, delete. Administrators can switch to every user's areas (review). */
export default function MyAreasPanel({ isDark, areas, limit, isAdmin, scope, setScope, showOnMap, setShowOnMap, onClose, onZoom, onEdit, onChanged, onNew, onImport, sharedAreas = [], onZoomShared }) {
  const t = toolTheme(isDark);
  const [busyId, setBusyId] = useState(null);
  const [notice, setNotice] = useState('');
  const exportReport = async (a) => {
    setBusyId(a.id); setNotice('Preparing the Excel report (reading the observations; this can take a minute)…');
    try {
      const { blob, name } = await api.userAreas.report(a.id);
      const url = URL.createObjectURL(blob);
      const el = document.createElement('a');
      el.href = url; el.download = name;
      document.body.appendChild(el); el.click(); el.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      setNotice('Report downloaded.');
    } catch (e) { setNotice(`Report failed: ${e.message}`); } finally { setBusyId(null); }
  };
  const run = async (id, fn) => {
    setBusyId(id); setNotice('');
    try { await fn(); await onChanged(); } catch (e) { setNotice(e.message); } finally { setBusyId(null); }
  };
  return (
    <ToolPanelShell title={`${scope === 'all' ? 'ALL USERS’' : 'MY'} AREAS (${areas.length}${scope === 'all' ? '' : `/${limit}`})`} isDark={isDark} onClose={onClose} width={360}>
      <div className="flex flex-wrap gap-1.5 items-center">
        <PanelButton isDark={isDark} primary onClick={onNew}>+ NEW</PanelButton>
        <PanelButton isDark={isDark} onClick={onImport}>IMPORT FILE</PanelButton>
        <label className="flex items-center gap-1 ml-auto cursor-pointer"><input type="checkbox" checked={showOnMap} onChange={(e) => setShowOnMap(e.target.checked)} /> show on map</label>
      </div>
      {isAdmin && (
        <label className="flex items-center gap-1 cursor-pointer" style={{ color: t.muted }}>
          <input type="checkbox" checked={scope === 'all'} onChange={(e) => setScope(e.target.checked ? 'all' : 'mine')} /> administrator: review every user’s areas (read-only)
        </label>
      )}
      {!areas.length && <div style={{ color: t.muted }}>No areas yet. Draw a circle or polygon with DRAW GEOFENCE, or import a file.</div>}
      <div className="flex flex-col gap-1.5">
        {areas.map(a => {
          const mine = scope !== 'all';
          const on = a.settings?.enabled !== false && a.enabled !== false;
          return (
            <div key={a.id} className="rounded-lg border px-2 py-1.5 flex flex-col gap-1" style={{ borderColor: t.border, backgroundColor: t.rowBg, opacity: on ? 1 : 0.6 }}>
              <div className="flex items-center gap-1.5">
                <span className="font-bold truncate flex-1" title={a.name}>{a.name}</span>
                <span style={{ color: t.muted }}>{a.shape === 'circle' ? `${Number(a.radius_km).toFixed(1)} km radius` : fmtArea(a.area_km2)}</span>
              </div>
              <div style={{ color: t.muted }}>{settingsSummary(a.settings)}{a.source !== 'drawn' ? ` · ${a.source}` : ''}{scope === 'all' ? ` · ${a.owner_email}` : ''}</div>
              {a.schedule && (
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="px-1.5 rounded-md border font-bold" style={{ borderColor: STATUS_TONE[a.schedule_status], color: STATUS_TONE[a.schedule_status] }}>{STATUS_LABEL[a.schedule_status] || a.schedule_status}</span>
                  <span style={{ color: t.muted }}>{a.schedule_text}</span>
                </div>
              )}
              <div className="flex flex-wrap gap-1.5">
                <PanelButton isDark={isDark} onClick={() => onZoom(a)}>ZOOM</PanelButton>
                {mine && <PanelButton isDark={isDark} onClick={() => onEdit(a)}>{a.schedule_status === 'expired' ? 'EXTEND' : 'EDIT'}</PanelButton>}
                <PanelButton isDark={isDark} disabled={busyId === a.id} onClick={() => exportReport(a)}
                  title="Excel: every observation inside while it was effective, the aircraft, and their anomalies">EXPORT EXCEL</PanelButton>
                {mine && <PanelButton isDark={isDark} disabled={busyId === a.id} onClick={() => run(a.id, () => api.userAreas.update(a.id, { enabled: !on }))}>{on ? 'TURN ALERTS OFF' : 'TURN ALERTS ON'}</PanelButton>}
                {mine && <PanelButton isDark={isDark} disabled={busyId === a.id}
                  onClick={() => { if (window.confirm(`Delete the area "${a.name}" and its alert rule?`)) run(a.id, () => api.userAreas.remove(a.id)); }}>DELETE</PanelButton>}
              </div>
            </div>
          );
        })}
      </div>
      {scope !== 'all' && sharedAreas.length > 0 && (
        <div className="flex flex-col gap-1 pt-1 border-t" style={{ borderColor: t.border }}>
          <div className="font-bold tracking-wider" style={{ color: t.muted }}>SHARED BY THE ADMINISTRATOR ({sharedAreas.length}) · read-only</div>
          {sharedAreas.map(g => (
            <div key={g.id || `${g.lat}_${g.lon}`} className="rounded-lg px-2 py-1 flex items-center gap-1.5 border" style={{ backgroundColor: t.rowBg, borderColor: t.border }}>
              <span className="truncate flex-1" title={g.name}>{g.name || 'Geofence'}</span>
              <span style={{ color: t.muted }}>{g.radius_km} km</span>
              <PanelButton isDark={isDark} onClick={() => onZoomShared?.(g)}>ZOOM</PanelButton>
            </div>
          ))}
          <div style={{ color: t.muted }}>Everyone is alerted about these. Only an administrator can change them.</div>
        </div>
      )}
      {notice && <div role="status" className="text-amber-400">{notice}</div>}
    </ToolPanelShell>
  );
}
