import { useState } from 'react';
import { toolTheme } from '../tools/toolUtils';
import { PanelButton } from '../tools/ToolPanelShell';
import DateInput from '../../../../../../components/DateInput';
import { describeSchedule, emptySchedule, isoPlus, rangeDates, scheduleIsOver } from './scheduleUtils';

const MAX_DATES = 366;

/**
 * Effective dates and times of a geofence. Off = always active. On = active on the chosen dates (whole days), or only between two
 * times on each of them (one window for all dates; an end before the start runs past midnight). Dates are dd/mm/yyyy, times 24-hour.
 */
export default function ScheduleEditor({ value, onChange, isDark, title = 'EFFECTIVE DATES AND TIMES' }) {
  const t = toolTheme(isDark);
  const [one, setOne] = useState('');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const on = !!value;
  const set = (patch) => onChange({ ...value, ...patch });
  const addDates = (list) => {
    const merged = [...new Set([...(value?.dates || []), ...list.filter(Boolean)])].sort().slice(0, MAX_DATES);
    set({ dates: merged });
  };
  const cell = 'rounded-md border px-1.5 py-1 text-[10px] font-mono focus:outline-none focus:border-blue-500';
  const inp = { backgroundColor: t.rowBg, borderColor: t.border, color: t.text };
  const timed = !!(value?.start || value?.end);

  return (
    <fieldset className="flex flex-col gap-1.5 rounded-lg border px-2 py-1.5" style={{ borderColor: t.border }}>
      <legend className="px-1 font-bold tracking-wider" style={{ color: t.accent }}>{title}</legend>
      <label className="flex items-center gap-1.5 cursor-pointer">
        <input type="checkbox" checked={on} onChange={(e) => onChange(e.target.checked ? emptySchedule() : null)} />
        <span>Only on certain dates (otherwise the geofence is always active)</span>
      </label>
      {on && (
        <>
          <div className="flex flex-wrap items-center gap-1.5">
            <span style={{ color: t.muted }}>Times are in</span>
            <select value={value.tz} onChange={(e) => set({ tz: e.target.value })} className={cell} style={inp} aria-label="Time zone">
              <option value="IST">IST (UTC+05:30)</option><option value="UTC">UTC</option>
            </select>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <span style={{ color: t.muted }}>Add a date</span>
            <DateInput type="date" value={one} onChange={(e) => setOne(e.target.value)} className={cell} style={inp} />
            <PanelButton isDark={isDark} disabled={!one} onClick={() => { addDates([one]); setOne(''); }}>ADD</PanelButton>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <span style={{ color: t.muted }}>Or a range</span>
            <DateInput type="date" value={from} onChange={(e) => setFrom(e.target.value)} className={cell} style={inp} />
            <span style={{ color: t.muted }}>to</span>
            <DateInput type="date" value={to} onChange={(e) => setTo(e.target.value)} min={from || undefined} className={cell} style={inp} />
            <PanelButton isDark={isDark} disabled={!from || !to || to < from} onClick={() => { addDates(rangeDates(from, to)); setFrom(''); setTo(''); }}>ADD</PanelButton>
            <PanelButton isDark={isDark} onClick={() => { const d = value.dates.at(-1) || new Date().toISOString().slice(0, 10); addDates([isoPlus(d, value.dates.length ? 1 : 0)]); }} title="Add the day after the last date">+1 DAY</PanelButton>
          </div>
          <div className="flex flex-wrap gap-1 max-h-20 overflow-y-auto">
            {value.dates.map((d) => (
              <span key={d} className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md border" style={{ borderColor: t.border }}>
                {`${d.slice(8, 10)}/${d.slice(5, 7)}/${d.slice(0, 4)}`}
                <button type="button" aria-label={`Remove ${d}`} onClick={() => set({ dates: value.dates.filter((x) => x !== d) })} style={{ color: t.muted }}>✕</button>
              </span>
            ))}
            {!value.dates.length && <span style={{ color: t.muted }}>No dates yet.</span>}
            {value.dates.length > 0 && <button type="button" className="underline" style={{ color: t.muted }} onClick={() => set({ dates: [] })}>clear</button>}
          </div>

          <label className="flex items-center gap-1.5 cursor-pointer">
            <input type="checkbox" checked={timed} onChange={(e) => set(e.target.checked ? { start: '10:00', end: '13:00' } : { start: '', end: '' })} />
            <span>Only between these times on each date (otherwise the whole date)</span>
          </label>
          {timed && (
            <div className="flex flex-wrap items-center gap-1.5">
              <span style={{ color: t.muted }}>From</span>
              <DateInput type="time" value={value.start} onChange={(e) => set({ start: e.target.value })} className={cell} style={inp} />
              <span style={{ color: t.muted }}>to</span>
              <DateInput type="time" value={value.end} onChange={(e) => set({ end: e.target.value })} className={cell} style={inp} />
              <span style={{ color: t.muted }}>{value.tz} · 24-hour</span>
            </div>
          )}
          <div style={{ color: scheduleIsOver(value) ? '#f87171' : t.muted }}>
            {scheduleIsOver(value) ? 'These dates are already over: choose dates that are still to come. ' : 'Effective: '}
            <b style={{ color: t.text }}>{describeSchedule(value)}</b>
          </div>
        </>
      )}
    </fieldset>
  );
}
