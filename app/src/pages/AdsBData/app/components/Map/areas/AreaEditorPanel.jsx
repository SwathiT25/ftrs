import { useMemo } from 'react';
import ToolPanelShell, { PanelButton } from '../tools/ToolPanelShell';
import { toolTheme } from '../tools/toolUtils';
import { polygonAreaKm2, isSelfIntersecting, fmtArea } from '../../../lib/geo';
import AreaSettingsForm from './AreaSettingsForm';
import ScheduleEditor from './ScheduleEditor';
import { scheduleToBody } from './scheduleUtils';
import { MAX_VERTICES, settingsToBody } from './areaUtils';

const cell = 'w-full rounded-md border px-1.5 py-0.5 text-[10px] font-mono focus:outline-none focus:border-blue-500';

/**
 * Create or edit one area. The shape is drawn on the map (circle: two clicks, polygon: click corners, close on the first
 * one / double-click / Enter); the numbers here can be typed to fine-tune it and the map follows live.
 * draft: {id?, name, shape, lat, lon, radius, enabled, settings}; points: polygon corners [[lat, lon], ...].
 */
export default function AreaEditorPanel({ isDark, mode, draft, setDraft, points, setPoints, onSave, onCancel, onRedraw, saving, notice }) {
  const t = toolTheme(isDark);
  const inp = { backgroundColor: t.rowBg, borderColor: t.border, color: t.text };
  const isPoly = draft.shape === 'polygon';
  const complex = !!draft.complex;                   // from a file: several parts / holes / very many corners; the shape is kept, name, alerts and dates can change
  const numeric = (v) => v !== '' && Number.isFinite(Number(v));
  const polyOk = isPoly && points.length >= 3 && points.every(p => numeric(p[0]) && numeric(p[1]));
  const area = useMemo(() => (polyOk ? polygonAreaKm2(points.map(p => [Number(p[0]), Number(p[1])])) : 0), [polyOk, points]);
  const crossing = useMemo(() => (polyOk ? isSelfIntersecting(points.map(p => [Number(p[0]), Number(p[1])])) : false), [polyOk, points]);

  const setPoint = (i, k, v) => setPoints(points.map((p, j) => (j === i ? (k === 0 ? [v, p[1]] : [p[0], v]) : p)));
  const addPoint = () => {
    const a = points[points.length - 1], b = points[0];
    setPoints([...points, a && b ? [(Number(a[0]) + Number(b[0])) / 2, (Number(a[1]) + Number(b[1])) / 2] : [0, 0]]);
  };

  const submit = () => {
    try {
      const name = draft.name.trim();
      if (!name) throw new Error('Enter a name before saving.');
      const body = { name, enabled: draft.enabled, settings: settingsToBody(draft.settings), schedule: scheduleToBody(draft.schedule) };
      if (complex) {
        onSave(body);
        return;
      }
      if (isPoly) {
        if (!polyOk) throw new Error('A polygon needs at least 3 corners with valid numbers.');
        if (points.length > MAX_VERTICES) throw new Error(`A polygon may have at most ${MAX_VERTICES} corners.`);
        if (crossing) throw new Error('The outline crosses itself. Move a corner so the edges do not cross.');
        const coords = points.map(p => [Number(p[1]), Number(p[0])]);
        if (coords.some(([lo, la]) => lo < -180 || lo > 180 || la < -90 || la > 90)) throw new Error('A corner is outside the valid latitude/longitude range.');
        Object.assign(body, { shape: 'polygon', coordinates: coords });
      } else {
        const lat = Number(draft.lat), lon = Number(draft.lon), r = Number(draft.radius);
        if (draft.lat === '' || !Number.isFinite(lat) || lat < -90 || lat > 90) throw new Error('Latitude must be between -90 and 90.');
        if (draft.lon === '' || !Number.isFinite(lon) || lon < -180 || lon > 180) throw new Error('Longitude must be between -180 and 180.');
        if (draft.radius === '' || !Number.isFinite(r) || r < 0.1 || r > 500) throw new Error('Radius must be between 0.1 and 500 km.');
        Object.assign(body, { shape: 'circle', lat, lon, radius_km: r });
      }
      onSave(body);
    } catch (e) {
      onSave(null, e.message);
    }
  };

  return (
    <ToolPanelShell title={`${mode === 'edit' ? 'EDIT' : 'NEW'} ${isPoly ? 'POLYGON' : 'CIRCLE'} AREA`} isDark={isDark} onClose={onCancel} width={340}>
      <label className="flex flex-col gap-0.5">Name
        <input type="text" value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} maxLength={120}
          className={cell} style={inp} placeholder="e.g. Training ground north" autoFocus />
      </label>

      {complex ? (
        <div className="rounded-md border px-2 py-1.5" style={{ borderColor: t.border, color: t.muted }}>
          This shape comes from a file ({draft.complex.parts} part{draft.complex.parts === 1 ? '' : 's'}, {draft.complex.holes} hole{draft.complex.holes === 1 ? '' : 's'}, {draft.complex.corners.toLocaleString('en-GB')} corners) and is kept as it is.
          To change the shape, delete the geofence and import it again. Its name, alerts and dates can be changed here.
        </div>
      ) : isPoly ? (
        <div className="flex flex-col gap-1">
          <div className="flex items-center justify-between">
            <span className="font-bold tracking-wider" style={{ color: t.accent }}>CORNERS ({points.length})</span>
            <span style={{ color: crossing ? '#f87171' : t.muted }}>{polyOk ? (crossing ? 'outline crosses itself' : fmtArea(area)) : ''}</span>
          </div>
          <div className="max-h-40 overflow-y-auto flex flex-col gap-1 pr-0.5">
            {points.map((p, i) => (
              <div key={i} className="flex items-center gap-1">
                <span className="w-4 text-right" style={{ color: t.muted }}>{i + 1}</span>
                <input type="number" step="any" value={p[0]} onChange={(e) => setPoint(i, 0, e.target.value)} className={cell} style={inp} aria-label={`Corner ${i + 1} latitude`} title="Latitude (N)" />
                <input type="number" step="any" value={p[1]} onChange={(e) => setPoint(i, 1, e.target.value)} className={cell} style={inp} aria-label={`Corner ${i + 1} longitude`} title="Longitude (E)" />
                <button type="button" disabled={points.length <= 3} onClick={() => setPoints(points.filter((_, j) => j !== i))}
                  className="px-1 disabled:opacity-30" style={{ color: t.muted }} title="Remove this corner" aria-label={`Remove corner ${i + 1}`}>✕</button>
              </div>
            ))}
          </div>
          <div className="flex gap-1.5">
            <PanelButton isDark={isDark} onClick={addPoint} disabled={points.length >= MAX_VERTICES}>+ CORNER</PanelButton>
            <PanelButton isDark={isDark} onClick={onRedraw}>REDRAW ON MAP</PanelButton>
          </div>
        </div>
      ) : (
        <div className="grid grid-cols-3 gap-1.5">
          {[['lat', 'Centre lat (°N)'], ['lon', 'Centre lon (°E)'], ['radius', 'Radius (km)']].map(([k, label]) => (
            <label key={k} className="flex flex-col gap-0.5">{label}
              <input type="number" step="any" value={draft[k]} onChange={(e) => setDraft({ ...draft, [k]: e.target.value })} className={cell} style={inp} />
            </label>
          ))}
          <div className="col-span-3 flex items-center justify-between" style={{ color: t.muted }}>
            <span>Edit a value to fine-tune; radius up to 500 km.</span>
            <PanelButton isDark={isDark} onClick={onRedraw}>REDRAW</PanelButton>
          </div>
        </div>
      )}

      <ScheduleEditor value={draft.schedule} onChange={(schedule) => setDraft({ ...draft, schedule })} isDark={isDark} />

      <AreaSettingsForm value={draft.settings} onChange={(settings) => setDraft({ ...draft, settings })} isDark={isDark} />

      <label className="flex items-center gap-1.5 cursor-pointer">
        <input type="checkbox" checked={draft.enabled} onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })} /> <span>Alerts on for this area</span>
      </label>
      <div className="text-[9px]" style={{ color: t.muted }}>This area and its alerts are private: only you see them (administrators can review them).</div>
      {notice && <div role="status" className="text-amber-400">{notice}</div>}
      <div className="flex gap-1.5 justify-end sticky bottom-0 py-1" style={{ backgroundColor: t.bg }}>
        <PanelButton isDark={isDark} onClick={onCancel}>CANCEL</PanelButton>
        <PanelButton isDark={isDark} primary disabled={saving} onClick={submit}>{saving ? 'SAVING…' : 'SAVE AREA'}</PanelButton>
      </div>
    </ToolPanelShell>
  );
}
