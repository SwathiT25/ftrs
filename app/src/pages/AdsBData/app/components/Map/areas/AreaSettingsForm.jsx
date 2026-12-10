import { toolTheme } from '../tools/toolUtils';
import { EVENT_OPTIONS, CATEGORY_OPTIONS } from './areaUtils';

const inputCls = 'w-full rounded-md border px-1.5 py-1 text-[10px] font-mono focus:outline-none focus:border-blue-500';

/** Which occurrences and which aircraft raise an alert for an area. `value` is the form state from areaUtils. */
export default function AreaSettingsForm({ value, onChange, isDark }) {
  const t = toolTheme(isDark);
  const set = (patch) => onChange({ ...value, ...patch });
  const toggle = (key, item) => set({ [key]: value[key].includes(item) ? value[key].filter(x => x !== item) : [...value[key], item] });
  const allAircraft = value.categories.includes('any');
  const inp = { backgroundColor: t.rowBg, borderColor: t.border, color: t.text };
  const lab = 'flex items-center gap-1.5 cursor-pointer';
  return (
    <div className="flex flex-col gap-2">
      <fieldset className="flex flex-col gap-1">
        <legend className="font-bold tracking-wider mb-1" style={{ color: t.accent }}>ALERT ME WHEN AN AIRCRAFT</legend>
        {EVENT_OPTIONS.map(([k, label]) => (
          <label key={k} className={lab}>
            <input type="checkbox" checked={value.events.includes(k)} onChange={() => toggle('events', k)} />
            <span>{label}</span>
            {k === 'dwell' && value.events.includes('dwell') && (
              <span className="flex items-center gap-1 ml-1">
                <input type="number" min="1" max="1440" value={value.dwell_minutes} onChange={(e) => set({ dwell_minutes: e.target.value })}
                  className={`${inputCls} !w-14`} style={inp} aria-label="Minutes inside" /> min
              </span>
            )}
          </label>
        ))}
        <div className="flex gap-2 mt-0.5">
          <button type="button" className="underline" style={{ color: t.muted }} onClick={() => set({ events: EVENT_OPTIONS.map(([k]) => k) })}>All</button>
          <button type="button" className="underline" style={{ color: t.muted }} onClick={() => set({ events: [] })}>None</button>
        </div>
      </fieldset>

      <fieldset className="flex flex-col gap-1">
        <legend className="font-bold tracking-wider mb-1" style={{ color: t.accent }}>AIRCRAFT</legend>
        <label className={lab}><input type="radio" name="ac-scope" checked={allAircraft} onChange={() => set({ categories: ['any'] })} /><span>All aircraft (including unidentified)</span></label>
        <label className={lab}><input type="radio" name="ac-scope" checked={!allAircraft} onChange={() => set({ categories: ['military'] })} /><span>Only these types:</span></label>
        {!allAircraft && (
          <div className="flex flex-col gap-1 pl-5">
            {CATEGORY_OPTIONS.map(([k, label]) => (
              <label key={k} className={lab}><input type="checkbox" checked={value.categories.includes(k)} onChange={() => toggle('categories', k)} /><span>{label}</span></label>
            ))}
          </div>
        )}
      </fieldset>

      <details className="rounded-md border px-2 py-1" style={{ borderColor: t.border }}>
        <summary className="cursor-pointer font-bold tracking-wider" style={{ color: t.accent }}>MORE FILTERS</summary>
        <div className="grid grid-cols-2 gap-1.5 mt-1.5">
          <label className="flex flex-col gap-0.5">Country
            <select value={value.country_mode} onChange={(e) => set({ country_mode: e.target.value })} className={inputCls} style={inp}>
              <option value="any">Any</option><option value="foreign">Foreign only</option><option value="list">These countries</option>
            </select>
          </label>
          <label className="flex flex-col gap-0.5">Severity
            <select value={value.severity} onChange={(e) => set({ severity: e.target.value })} className={inputCls} style={inp}>
              <option value="low">Low</option><option value="medium">Medium</option><option value="high">High</option><option value="critical">Critical</option>
            </select>
          </label>
          {value.country_mode === 'list' && (
            <label className="col-span-2 flex flex-col gap-0.5">Countries (names or codes, comma separated)
              <input type="text" value={value.countries} onChange={(e) => set({ countries: e.target.value })} className={inputCls} style={inp} placeholder="China, PK, Iran" />
            </label>
          )}
          <label className="flex flex-col gap-0.5">Min altitude (ft)
            <input type="number" value={value.min_alt_ft} onChange={(e) => set({ min_alt_ft: e.target.value })} className={inputCls} style={inp} /></label>
          <label className="flex flex-col gap-0.5">Max altitude (ft)
            <input type="number" value={value.max_alt_ft} onChange={(e) => set({ max_alt_ft: e.target.value })} className={inputCls} style={inp} /></label>
          <label className="flex flex-col gap-0.5">Min speed (kt)
            <input type="number" min="0" value={value.min_speed_kts} onChange={(e) => set({ min_speed_kts: e.target.value })} className={inputCls} style={inp} /></label>
          <label className="flex flex-col gap-0.5">Same alert again after (min)
            <input type="number" min="1" value={value.cooldown_minutes} onChange={(e) => set({ cooldown_minutes: e.target.value })} className={inputCls} style={inp} /></label>
          <label className={`${lab} col-span-2`}><input type="checkbox" checked={value.notify_email} onChange={(e) => set({ notify_email: e.target.checked })} />
            <span>Also send me an e-mail (alerts always appear in the app)</span></label>
        </div>
      </details>
    </div>
  );
}
