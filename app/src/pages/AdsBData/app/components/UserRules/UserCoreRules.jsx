import { useCallback, useEffect, useMemo, useState } from 'react';
import { api } from '../../lib/api';
import AirportSelector from './AirportSelector';
import RuleDescription from './RuleDoc';
import { SEVERITY_COLORS } from './severity';

const MODE_LABEL = { original: 'Original (admin’s rule)', edited: 'My version', both: 'Both' };
const MODE_HELP = {
  original: 'You get the admin’s alerts only. Your own changes below are kept but raise no alerts.',
  edited: 'You get alerts from your version only. Use this to stop alerts for things you hid from the admin’s list.',
  both: 'You get both. If both raise the same alert for an aircraft, you get one marked “your version”.',
};
const CHANNEL_LABEL = { email: 'E-mail', in_app: 'In-app (bell, lists)', sms: 'SMS' };
const triToValue = (v) => (v === true ? 'on' : v === false ? 'off' : 'default');
const valueToTri = (v) => (v === 'on' ? true : v === 'off' ? false : null);

function Chip({ children, tone = 'muted', isDark }) {
  const tones = {
    muted: isDark ? 'bg-[#16223A] text-[#A6B0D0]' : 'bg-slate-100 text-slate-600',
    mine: 'bg-violet-500/20 text-violet-300 border border-violet-500/40',
    warn: 'bg-amber-500/15 text-amber-300 border border-amber-500/40',
  };
  return <span className={`text-[10px] font-mono px-2 py-0.5 rounded ${tones[tone]}`}>{children}</span>;
}

function Btn({ children, onClick, disabled, isDark, primary, danger, title }) {
  const base = 'px-3 py-1.5 rounded-lg border text-[10px] font-mono font-bold tracking-wide transition-opacity disabled:opacity-40 hover:opacity-80';
  const tone = primary ? 'border-blue-500 text-blue-400 bg-blue-500/10'
    : danger ? 'border-red-500/60 text-red-400'
    : (isDark ? 'border-[#16223A] text-[#EEEEF5]' : 'border-slate-300 text-slate-700');
  return <button type="button" title={title} onClick={onClick} disabled={disabled} className={`${base} ${tone}`}>{children}</button>;
}

function ThresholdEditor({ rule, onSet, onReset, isDark, busy }) {
  const spec = rule.editable.thresholds || {};
  const ov = rule.override?.thresholds || {};
  const keys = Object.keys(spec);
  const [draft, setDraft] = useState({});
  if (!keys.length) return null;
  const input = isDark ? 'bg-[#060814] border-[#16223A] text-white' : 'bg-slate-50 border-slate-300 text-slate-900';
  return (
    <div className="space-y-2">
      <div className="text-[10px] font-mono font-bold tracking-widest text-blue-400">VALUES</div>
      {keys.map((k) => {
        const s = spec[k];
        const adminVal = rule.base.thresholds?.[k];
        const mine = ov[k];
        const shown = draft[k] ?? (mine ?? '');
        return (
          <div key={k} className="flex flex-wrap items-center gap-2 text-xs font-mono">
            <span className="w-64 shrink-0">{s.label}</span>
            <input type="number" step="any" min={s.min} max={s.max} value={shown} placeholder={adminVal == null ? '' : String(adminVal)}
              onChange={(e) => setDraft({ ...draft, [k]: e.target.value })}
              className={`w-28 border rounded-lg px-2 py-1 ${input}`} aria-label={s.label} />
            <span className={isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}>{s.unit}</span>
            <span className={isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}>admin: {adminVal ?? '—'}</span>
            <Btn isDark={isDark} disabled={busy || draft[k] === undefined || draft[k] === ''} primary onClick={async () => { await onSet({ thresholds: { [k]: Number(draft[k]) } }); setDraft((d) => { const n = { ...d }; delete n[k]; return n; }); }}>SET</Btn>
            {mine !== undefined && <Btn isDark={isDark} disabled={busy} onClick={() => onReset(`thresholds.${k}`)}>RESET</Btn>}
            {mine !== undefined && <Chip tone="mine" isDark={isDark}>yours: {mine}</Chip>}
          </div>
        );
      })}
    </div>
  );
}

function CountryEditor({ rule, onSet, isDark, busy, countries }) {
  const ov = rule.override || {};
  const added = ov.add_countries || [];
  const hidden = ov.remove_countries || [];
  const [pick, setPick] = useState('');
  const adminList = rule.base.monitored_countries || [];
  const input = isDark ? 'bg-[#060814] border-[#16223A] text-white' : 'bg-slate-50 border-slate-300 text-slate-900';
  const chip = (c, kind) => (
    <span key={`${kind}-${c}`} className={`inline-flex items-center gap-1 text-[11px] font-mono px-2 py-0.5 rounded-lg border ${
      kind === 'mine' ? 'border-violet-500/50 text-violet-300' : kind === 'hidden' ? 'border-slate-500/40 text-slate-500 line-through' : (isDark ? 'border-[#16223A] text-[#EEEEF5]' : 'border-slate-300 text-slate-700')}`}>
      {c}
      {kind === 'admin' && <button type="button" disabled={busy} title="Hide for me" aria-label={`Hide ${c} for me`} onClick={() => onSet({ remove_countries: [...hidden, c] })}>✕</button>}
      {kind === 'mine' && <button type="button" disabled={busy} title="Remove" aria-label={`Remove ${c}`} onClick={() => onSet({ add_countries: added.filter((x) => x !== c) })}>✕</button>}
      {kind === 'hidden' && <button type="button" disabled={busy} title="Show again" aria-label={`Show ${c} again`} onClick={() => onSet({ remove_countries: hidden.filter((x) => x !== c) })}>↺</button>}
    </span>
  );
  const taken = new Set([...adminList, ...added].map((c) => c.toLowerCase()));
  return (
    <div className="space-y-2">
      <div className="text-[10px] font-mono font-bold tracking-widest text-blue-400">MONITORED COUNTRIES</div>
      <div className="flex flex-wrap gap-1.5">
        {adminList.filter((c) => !hidden.includes(c)).map((c) => chip(c, 'admin'))}
        {added.map((c) => chip(c, 'mine'))}
        {hidden.map((c) => chip(c, 'hidden'))}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <input list={`countries-${rule.rule_code}`} value={pick} onChange={(e) => setPick(e.target.value)} placeholder="Add a country…"
          className={`w-56 border rounded-lg px-2 py-1 text-xs font-mono ${input}`} aria-label="Country to add" />
        <datalist id={`countries-${rule.rule_code}`}>{countries.filter((c) => !taken.has(c.toLowerCase())).map((c) => <option key={c} value={c} />)}</datalist>
        <Btn isDark={isDark} primary disabled={busy || !pick.trim()} onClick={async () => { await onSet({ add_countries: [...added, pick.trim()] }); setPick(''); }}>ADD</Btn>
      </div>
      <div className={`text-[10px] ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Plain = the admin’s list, violet = added by you, struck through = hidden from your version. India is excluded from every rule.</div>
    </div>
  );
}

function AreasEditor({ rule, isDark }) {
  const [areas, setAreas] = useState(null);
  const [err, setErr] = useState('');
  const load = useCallback(() => api.userAreas.list(false).then((r) => setAreas(r.areas || [])).catch((e) => setErr(e.message)), []);
  useEffect(() => { load(); }, [load]);
  const go = (q) => { window.location.assign(`/adsb-data/?geofence=${q}`); };
  return (
    <div className="space-y-2">
      <div className="text-[10px] font-mono font-bold tracking-widest text-blue-400">AREAS</div>
      <div className={`text-[11px] ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Shared by the admin (everyone, read-only): {rule.base.shared_areas?.length || 0}
        {rule.base.shared_areas?.length ? ` — ${rule.base.shared_areas.map((a) => a.name || 'unnamed').join(', ')}` : ''}</div>
      {err && <div className="text-amber-400 text-xs">{err}</div>}
      {areas && !areas.length && <div className="text-xs">You have no areas yet.</div>}
      {(areas || []).map((a) => (
        <div key={a.id} className={`flex flex-wrap items-center gap-2 text-xs font-mono rounded-lg border px-2 py-1.5 ${isDark ? 'border-[#16223A]' : 'border-slate-300'}`}>
          <b className="flex-1 truncate">{a.name}</b>
          <span>{a.shape === 'circle' ? `${Number(a.radius_km).toFixed(1)} km` : `${Number(a.area_km2).toLocaleString('en-GB', { maximumFractionDigits: 0 })} km²`}</span>
          <Btn isDark={isDark} danger onClick={async () => { if (window.confirm(`Delete the area “${a.name}”?`)) { try { await api.userAreas.remove(a.id); await load(); window.dispatchEvent(new Event('userAreasUpdated')); } catch (e) { setErr(e.message); } } }}>DELETE</Btn>
        </div>
      ))}
      <div className="flex flex-wrap gap-2">
        <Btn isDark={isDark} primary onClick={() => go('draw')}>DRAW ON THE MAP</Btn>
        <Btn isDark={isDark} onClick={() => go('import')}>IMPORT FROM FILE</Btn>
        <Btn isDark={isDark} onClick={() => go('list')}>EDIT ON THE MAP</Btn>
      </div>
      <div className={`text-[10px] ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>Your areas alert only you. You see only the admin’s areas and your own, never other users’.</div>
    </div>
  );
}

function RuleCard({ rule, isDark, countries, reload }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState(null);
  const ov = rule.override;
  const editable = rule.editable;
  const personal = editable.countries || editable.airports || editable.areas || Object.keys(editable.thresholds || {}).length > 0;
  const sev = SEVERITY_COLORS[(ov?.severity || rule.severity_level)] || SEVERITY_COLORS.medium;
  const mode = ov?.mode || 'both';
  const hides = (ov?.remove_airports?.length || 0) + (ov?.remove_countries?.length || 0) > 0;

  const run = async (fn) => {
    setBusy(true); setMsg(null);
    try { await fn(); await reload(); } catch (e) { setMsg(e.message); } finally { setBusy(false); }
  };
  const set = (body) => run(() => api.ruleOverrides.set(rule.rule_code, body));
  const reset = (field) => run(() => api.ruleOverrides.reset(rule.rule_code, field));
  const sel = isDark ? 'bg-[#060814] border-[#16223A] text-white' : 'bg-slate-50 border-slate-300 text-slate-900';
  const channels = ov?.channels || {};

  return (
    <div className={`p-5 rounded-2xl border ${isDark ? 'bg-[#0A112B]/90 border-[#16223A]' : 'bg-white border-slate-200'} ${rule.enabled ? '' : 'opacity-60'}`}>
      <div className="flex flex-wrap items-start gap-3 justify-between">
        <div className="flex items-start gap-3 flex-1 min-w-0">
          <span className={`font-mono text-sm font-black text-[#3B82F6] px-2.5 py-1 rounded-lg border border-[#3B82F6]/30 shrink-0 ${isDark ? 'bg-[#060814]' : 'bg-slate-50'}`}>{rule.rule_code}</span>
          <div className="min-w-0">
            <h3 className={`font-bold text-sm flex flex-wrap items-center gap-2 ${isDark ? 'text-white' : 'text-slate-900'}`}>
              <span>{rule.name}</span>
              <Chip isDark={isDark}>{rule.category}</Chip>
              <span className={`text-[10px] font-mono px-2 py-0.5 rounded border uppercase ${sev.badge}`}>{ov?.severity ? `yours: ${ov.severity}` : rule.severity_level}</span>
              {ov && rule.changed.length > 0 && <Chip tone="mine" isDark={isDark}>Your version</Chip>}
              {rule.admin_changed && <Chip tone="warn" isDark={isDark}>Admin changed a value you also changed</Chip>}
            </h3>
            {rule.description && <RuleDescription rule={rule} isDark={isDark} />}
          </div>
        </div>
        <Btn isDark={isDark} primary={open} onClick={() => setOpen(!open)}>{open ? 'CLOSE' : 'CUSTOMIZE FOR ME'}</Btn>
      </div>

      {open && (
        <div className={`mt-4 pt-4 border-t space-y-4 text-xs ${isDark ? 'border-[#16223A]' : 'border-slate-200'}`}>
          {editable.mode && (
            <div className="space-y-1">
              <div className="text-[10px] font-mono font-bold tracking-widest text-blue-400">ALERT ME FROM</div>
              <div className="flex flex-wrap gap-4">
                {['original', 'edited', 'both'].map((m) => (
                  <label key={m} className="flex items-center gap-1.5 cursor-pointer font-mono">
                    <input type="radio" name={`mode-${rule.rule_code}`} checked={mode === m} disabled={busy} onChange={() => set({ mode: m })} /> {MODE_LABEL[m]}
                  </label>
                ))}
              </div>
              <div className={isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}>{MODE_HELP[mode]}</div>
              {hides && mode !== 'edited' && (
                <div className="rounded-lg border border-amber-500/40 text-amber-300 px-2 py-1.5 flex flex-wrap items-center gap-2">
                  You hid items from the admin’s list. With “{MODE_LABEL[mode]}” you still get the admin’s alerts for them.
                  <Btn isDark={isDark} primary disabled={busy} onClick={() => set({ mode: 'edited' })}>SWITCH TO MY VERSION ONLY</Btn>
                </div>
              )}
            </div>
          )}

          <ThresholdEditor rule={rule} onSet={set} onReset={reset} isDark={isDark} busy={busy} />
          {editable.countries && <CountryEditor rule={rule} onSet={set} isDark={isDark} busy={busy} countries={countries} />}
          {editable.airports && <AirportSelector onChanged={reload} />}
          {editable.areas && <AreasEditor rule={rule} isDark={isDark} />}

          {editable.severity && (
            <div className="flex flex-wrap items-center gap-2 font-mono">
              <span className="w-40">Severity of my alerts</span>
              <select value={ov?.severity || ''} disabled={busy} onChange={(e) => set({ severity: e.target.value || null })} className={`border rounded-lg px-2 py-1 ${sel}`} aria-label="Severity of my alerts">
                <option value="">Same as admin ({rule.severity_level})</option>
                {['low', 'medium', 'high', 'critical'].map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
            </div>
          )}

          <div className="space-y-1">
            <div className="text-[10px] font-mono font-bold tracking-widest text-blue-400">WHERE I GET THEM</div>
            <div className="flex flex-wrap gap-4 font-mono">
              {Object.keys(CHANNEL_LABEL).map((c) => (
                <label key={c} className="flex items-center gap-1.5">{CHANNEL_LABEL[c]}
                  <select value={triToValue(channels[c])} disabled={busy} onChange={(e) => set({ channels: { [c]: valueToTri(e.target.value) } })} className={`border rounded-lg px-1.5 py-0.5 ${sel}`}>
                    <option value="default">follow default</option><option value="on">on</option><option value="off">off</option>
                  </select>
                </label>
              ))}
            </div>
            <div className={isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}>
              Default = what the admin set for the rule ({rule.base.send_email ? 'e-mail on' : 'e-mail off'}, {rule.base.send_notification ? 'in-app on' : 'in-app off'}) and your account-wide alert settings. These apply to both streams.
            </div>
          </div>

          {!personal && <div className={isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}>The values this rule looks at are set by the administrator and cannot be changed per user yet; you can still choose where you get its alerts.</div>}
          {msg && <div role="alert" className="text-amber-400">{msg}</div>}
          {ov && (
            <div className="flex justify-end">
              <Btn isDark={isDark} danger disabled={busy} onClick={() => { if (window.confirm(`Go back to the admin’s version of ${rule.rule_code}? All your changes to this rule are removed.`)) reset(); }}>RESET TO ORIGINAL</Btn>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

/** Core rules as a normal user sees them: the admin's rule is read-only, "Customize for me" changes only the user's own copy. */
export default function UserCoreRules({ codes, isDark }) {
  const [data, setData] = useState(null);
  const [countries, setCountries] = useState([]);
  const [err, setErr] = useState('');
  const reload = useCallback(() => api.ruleOverrides.list().then(setData).catch((e) => setErr(e.message)), []);
  useEffect(() => { reload(); api.ruleOverrides.countries().then((r) => setCountries(r.countries || [])).catch(() => {}); }, [reload]);
  const shown = useMemo(() => (data?.rules || []).filter((r) => !codes || codes.has(r.rule_code)), [data, codes]);
  if (err) return <div role="alert" className="text-amber-400 text-xs font-mono">{err}</div>;
  if (!data) return <div className="py-10 text-center text-xs font-mono animate-pulse">Loading your rule settings…</div>;
  return (
    <div className="space-y-4">
      <div className={`p-3 rounded-xl border text-xs font-mono ${isDark ? 'bg-[#0A112B] border-[#16223A] text-[#A6B0D0]' : 'bg-white border-slate-200 text-slate-600'}`}>
        The rules below are set by the administrator and apply to everyone; that never changes. <b>Customize for me</b> makes a copy that only you see, alerts only you,
        and can be reset to the original at any time. You choose whether to be alerted from the original, your version, or both.
        You have used <b>{data.caps.used_fields}</b> of <b>{data.caps.max_fields}</b> allowed changes.
      </div>
      {shown.map((r) => <RuleCard key={r.rule_code} rule={r} isDark={isDark} countries={countries} reload={reload} />)}
    </div>
  );
}
