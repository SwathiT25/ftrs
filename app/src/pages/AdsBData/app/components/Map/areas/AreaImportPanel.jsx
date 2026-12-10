import { useRef, useState } from 'react';
import ToolPanelShell, { PanelButton } from '../tools/ToolPanelShell';
import { toolTheme } from '../tools/toolUtils';
import { fmtArea } from '../../../lib/geo';
import { api } from '../../../lib/api';
import AreaSettingsForm from './AreaSettingsForm';
import ScheduleEditor from './ScheduleEditor';
import { defaultScheduleTz, scheduleToBody } from './scheduleUtils';
import { defaultSettings, fileToBase64, settingsToBody } from './areaUtils';

const FORMATS = [['xlsx', 'Excel'], ['csv', 'CSV'], ['kml', 'KML'], ['kmz', 'KMZ'], ['geojson', 'GeoJSON']];

/**
 * Import areas from a file: download a template, upload, check the preview (it is drawn on the map in amber), choose the
 * alert settings once for all, save. `onPreview(areas)` shows/clears the preview on the map.
 */
export default function AreaImportPanel({ isDark, onClose, onPreview, onSaved }) {
  const t = toolTheme(isDark);
  const fileRef = useRef(null);
  const [file, setFile] = useState(null);
  const [b64, setB64] = useState('');
  const [prev, setPrev] = useState(null);           // {areas, errors}
  const [picked, setPicked] = useState([]);
  const [settings, setSettings] = useState(defaultSettings);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [tz, setTz] = useState(defaultScheduleTz);                 // zone of the dates/times in the file that name none
  const [schedule, setSchedule] = useState(null);                  // default effective dates/times for areas whose file gives none

  const choose = async (f) => {
    setPrev(null); setPicked([]); onPreview([]); setNotice('');
    if (!f) { setFile(null); return; }
    setFile(f); setBusy(true);
    try {
      if (f.size > 2_000_000) throw new Error('The file is larger than 2 MB.');
      const data = await fileToBase64(f);
      setB64(data);
      const res = await api.userAreas.previewImport(f.name, data, tz);
      setPrev(res); setPicked(res.areas.map(a => a.index)); onPreview(res.areas);
      if (!res.areas.length) setNotice('No usable areas in this file. See the problems below.');
    } catch (e) {
      setNotice(e.message);
    } finally {
      setBusy(false);
    }
  };

  const save = async () => {
    try {
      const body = settingsToBody(settings);
      const sched = scheduleToBody(schedule);
      setBusy(true); setNotice('');
      const res = await api.userAreas.importFile(file.name, b64, body, picked, sched, tz);
      onPreview([]);
      onSaved(res);
    } catch (e) {
      setNotice(e.message);
    } finally {
      setBusy(false);
    }
  };

  // the zone changes how dates/times in the file are read: read the file again
  const changeTz = async (z) => {
    setTz(z);
    if (!file || !b64) return;
    setBusy(true); setNotice('');
    try {
      const res = await api.userAreas.previewImport(file.name, b64, z);
      setPrev(res); setPicked(res.areas.map(a => a.index)); onPreview(res.areas);
    } catch (e) { setNotice(e.message); } finally { setBusy(false); }
  };
  const close = () => { onPreview([]); onClose(); };
  const toggle = (i) => setPicked(p => (p.includes(i) ? p.filter(x => x !== i) : [...p, i]));

  return (
    <ToolPanelShell title="IMPORT AREAS FROM A FILE" isDark={isDark} onClose={close} width={360}>
      <div className="flex flex-col gap-1">
        <span className="font-bold tracking-wider" style={{ color: t.accent }}>1. DOWNLOAD A TEMPLATE</span>
        <div className="flex flex-wrap gap-1.5">
          {FORMATS.map(([f, label]) => (
            <PanelButton key={f} isDark={isDark} onClick={() => api.userAreas.downloadTemplate(f).catch(e => setNotice(e.message))}>{label}</PanelButton>
          ))}
        </div>
        <span style={{ color: t.muted }}>Circles need a centre and radius, polygons a list of corners (KML/KMZ/GeoJSON polygons keep their holes and parts; very detailed outlines are simplified). Optional columns give each area its effective dates and times. Up to 50 areas per file. KML points need a radius_km value.</span>
      </div>

      <div className="flex flex-col gap-1">
        <span className="font-bold tracking-wider" style={{ color: t.accent }}>2. CHOOSE YOUR FILE</span>
        <label className="flex items-center gap-1.5" style={{ color: t.muted }}>Dates and times in the file are in
          <select value={tz} onChange={(e) => changeTz(e.target.value)} className="rounded-md border px-1.5 py-0.5 text-[10px]" style={{ backgroundColor: t.rowBg, borderColor: t.border, color: t.text }} aria-label="Zone of the dates in the file">
            <option value="IST">IST</option><option value="UTC">UTC</option>
          </select> <span>(when the file does not say)</span>
        </label>
        <input ref={fileRef} type="file" accept=".csv,.xlsx,.geojson,.json,.kml,.kmz" onChange={(e) => choose(e.target.files?.[0])}
          className="text-[10px]" aria-label="Area file" />
      </div>

      {busy && !prev && <div style={{ color: t.muted }}>Reading the file…</div>}

      {prev && (
        <div className="flex flex-col gap-1">
          <span className="font-bold tracking-wider" style={{ color: t.accent }}>3. CHECK THE PREVIEW (amber on the map)</span>
          <div className="max-h-36 overflow-y-auto flex flex-col gap-0.5">
            {prev.areas.map(a => (
              <div key={a.index} className="flex flex-col">
              <label className="flex items-center gap-1.5 cursor-pointer">
                <input type="checkbox" checked={picked.includes(a.index)} onChange={() => toggle(a.index)} />
                <span className="truncate flex-1" title={a.name}>{a.name}</span>
                <span style={{ color: t.muted }}>{a.shape === 'circle' ? `circle ${a.radius_km} km` : `polygon ${fmtArea(a.area_km2)}${a.parts > 1 ? ` · ${a.parts} parts` : ''}${a.holes ? ` · ${a.holes} hole${a.holes === 1 ? '' : 's'}` : ''}`}</span>
              </label>
              <span className="pl-6" style={{ color: t.muted }}>{a.schedule_text ? `effective ${a.schedule_text} (from the file)` : (schedule ? 'effective dates: the default below' : 'always active')}</span>
              {(a.warnings || []).map((w, i) => <span key={i} className="pl-6 text-amber-400">{w}</span>)}
              </div>
            ))}
          </div>
          {prev.errors.length > 0 && (
            <div className="rounded-md border px-2 py-1 text-amber-400" style={{ borderColor: t.border }}>
              <div className="font-bold">{prev.errors.length} problem{prev.errors.length === 1 ? '' : 's'} (these are skipped):</div>
              <ul className="list-disc pl-4 max-h-24 overflow-y-auto">{prev.errors.map((e, i) => <li key={i}><b>{e.item}</b>: {e.message}</li>)}</ul>
            </div>
          )}
        </div>
      )}

      {prev && prev.areas.length > 0 && (
        <>
          <ScheduleEditor value={schedule} onChange={setSchedule} isDark={isDark} title="DEFAULT EFFECTIVE DATES AND TIMES (areas whose file gives none)" />
          <span className="font-bold tracking-wider" style={{ color: t.accent }}>4. ALERT SETTINGS FOR ALL OF THEM</span>
          <AreaSettingsForm value={settings} onChange={setSettings} isDark={isDark} />
          <div style={{ color: t.muted }}>You can change the settings of each area afterwards in MY AREAS.</div>
        </>
      )}
      {notice && <div role="status" className="text-amber-400">{notice}</div>}
      <div className="flex gap-1.5 justify-end sticky bottom-0 py-1" style={{ backgroundColor: t.bg }}>
        <PanelButton isDark={isDark} onClick={close}>CANCEL</PanelButton>
        <PanelButton isDark={isDark} primary disabled={busy || !prev || !picked.length} onClick={save}>
          {busy && prev ? 'SAVING…' : `SAVE ${picked.length || ''} AREA${picked.length === 1 ? '' : 'S'}`}
        </PanelButton>
      </div>
    </ToolPanelShell>
  );
}
