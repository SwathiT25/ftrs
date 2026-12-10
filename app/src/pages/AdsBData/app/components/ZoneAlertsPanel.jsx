import { useCallback, useEffect, useMemo, useState } from 'react';
import { zonesApi, takeZonePrefill } from '../lib/zonesApi';
import { formatDateTime } from '../../../../lib/dateFormat';
import { useAuth } from '../../../../auth/AuthContext';

const EVENT_LABELS = { enter: 'Enters zone', exit: 'Leaves zone', dwell: 'Stays inside (dwell)', landing: 'Lands inside', takeoff: 'Takes off inside' };
const CATEGORY_LABELS = { military: 'Military (trusted)', uav: 'UAV', helicopter: 'Helicopter', any_identified: 'Any identified aircraft', any: 'Any aircraft' };
const BLANK = {
  name: '', enabled: true, layer: 'ADIZ', zone_ids: [], events: ['enter'], dwell_minutes: 10, categories: ['military'],
  country_mode: 'any', countries: [], min_alt_ft: '', max_alt_ft: '', min_speed_kts: '', severity: 'high',
  notify_email: true, cooldown_minutes: 60, max_per_hour: 20,
};
const numOrNull = (v) => (v === '' || v === null || v === undefined ? null : Number(v));

export default function ZoneAlertsPanel({ isDark }) {
  const { user } = useAuth();
  const isAdmin = user?.role === 'admin';
  const [meta, setMeta] = useState(null);
  const [rules, setRules] = useState([]);
  const [zones, setZones] = useState([]);              // zones of the layer being edited
  const [form, setForm] = useState(null);              // null = list view
  const [editId, setEditId] = useState(null);
  const [country, setCountry] = useState('');
  const [zoneQuery, setZoneQuery] = useState('');
  const [history, setHistory] = useState(null);        // { rule, alerts }
  const [msg, setMsg] = useState('');
  const [busy, setBusy] = useState(false);

  const card = isDark ? 'bg-[#0A112B] border-slate-800 text-slate-200' : 'bg-white border-slate-200 text-slate-800';
  const input = `rounded border px-2 py-1 text-xs ${isDark ? 'bg-[#0F1A2E] border-slate-700 text-white' : 'bg-white border-slate-300 text-slate-900'}`;
  const muted = isDark ? 'text-slate-400' : 'text-slate-500';
  const btn = 'px-3 py-1.5 rounded-lg text-xs font-bold cursor-pointer';

  const load = useCallback(async () => {
    try {
      const [m, r] = await Promise.all([zonesApi.layers(), zonesApi.rules()]);
      setMeta(m);
      setRules(r.rules || []);
    } catch (e) { setMsg(e.message); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const startNew = useCallback((prefill) => {
    setEditId(null);
    setHistory(null);
    setCountry(prefill?.iso || '');
    setForm({ ...BLANK, ...(prefill ? { layer: prefill.layer, zone_ids: [prefill.id], name: `${prefill.name} alert` } : {}) });
  }, []);
  useEffect(() => {
    const pre = takeZonePrefill();
    if (pre) startNew(pre);
  }, [startNew]);

  const layer = form?.layer;
  const layerMeta = useMemo(() => meta?.layers?.find((l) => l.layer === layer), [meta, layer]);
  useEffect(() => {
    if (!form || !layer || !country) { setZones([]); return; }
    zonesApi.zones(layer, [country]).then((r) => setZones(r.zones || [])).catch(() => setZones([]));
  }, [layer, country, !!form]); // eslint-disable-line react-hooks/exhaustive-deps

  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }));
  const toggleIn = (k, v) => setForm((f) => ({ ...f, [k]: f[k].includes(v) ? f[k].filter((x) => x !== v) : [...f[k], v] }));

  const edit = (rule) => {
    const first = (meta?.layers || []).find((l) => rule.zone_ids[0]?.startsWith(`${l.layer}:`));
    setEditId(rule.id);
    setHistory(null);
    setCountry('');
    setForm({
      ...BLANK, ...rule, layer: first?.layer || 'ADIZ',
      min_alt_ft: rule.min_alt_ft ?? '', max_alt_ft: rule.max_alt_ft ?? '', min_speed_kts: rule.min_speed_kts ?? '',
    });
  };

  const save = async () => {
    setMsg('');
    if (!form.name.trim()) return setMsg('Give the rule a name.');
    if (!form.zone_ids.length) return setMsg('Pick at least one zone.');
    if (!form.events.length) return setMsg('Pick at least one event.');
    const body = {
      name: form.name.trim(), enabled: form.enabled, zone_ids: form.zone_ids, events: form.events, dwell_minutes: Number(form.dwell_minutes) || 10,
      categories: form.categories.length ? form.categories : ['military'], country_mode: form.country_mode,
      countries: form.country_mode === 'list' ? form.countries : [],
      min_alt_ft: numOrNull(form.min_alt_ft), max_alt_ft: numOrNull(form.max_alt_ft), min_speed_kts: numOrNull(form.min_speed_kts),
      severity: form.severity, notify_email: form.notify_email, cooldown_minutes: Number(form.cooldown_minutes) || 60, max_per_hour: Number(form.max_per_hour) || 20,
    };
    setBusy(true);
    try {
      if (editId) await zonesApi.update(editId, body); else await zonesApi.create(body);
      setForm(null);
      setMsg(editId ? 'Rule updated.' : 'Rule created. It starts watching on the next poll.');
      await load();
    } catch (e) { setMsg(e.message); } finally { setBusy(false); }
  };

  const toggleEnabled = async (r) => { try { await zonesApi.update(r.id, { enabled: !r.enabled }); await load(); } catch (e) { setMsg(e.message); } };
  const remove = async (r) => {
    if (!window.confirm(`Delete zone alert "${r.name}"? Its history stays in the alert list.`)) return;
    try { await zonesApi.remove(r.id); await load(); } catch (e) { setMsg(e.message); }
  };
  const openHistory = async (r) => {
    setForm(null);
    try { const h = await zonesApi.history(r.id); setHistory({ rule: r, alerts: h.alerts || [] }); } catch (e) { setMsg(e.message); }
  };

  const zoneName = (id) => {
    const z = zones.find((x) => x.id === id);
    return z ? `${z.country} · ${z.name}` : id.replace(/^[A-Z]+:/, '');
  };
  const shownZones = zones.filter((z) => !zoneQuery || (z.name || '').toLowerCase().includes(zoneQuery.toLowerCase()));

  if (!meta) return <div className={`p-6 text-sm ${muted}`}>{msg || 'Loading zone alerts…'}</div>;

  // ── editor ──────────────────────────────────────────────────────────────────────────────
  if (form) {
    const needsDwell = form.events.includes('dwell');
    return (
      <div className={`border rounded-xl p-5 flex flex-col gap-4 ${card}`}>
        <div className="flex items-center justify-between">
          <h2 className="text-base font-semibold text-purple-400">{editId ? 'Edit zone alert' : 'New zone alert'}</h2>
          <button className={`${btn} border`} onClick={() => setForm(null)}>Cancel</button>
        </div>
        <label className="flex flex-col gap-1 text-xs">Name
          <input className={input} value={form.name} maxLength={120} onChange={(e) => set('name', e.target.value)} placeholder="e.g. Foreign military in Pakistan ADIZ" />
        </label>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
          <label className="flex flex-col gap-1">Layer
            <select className={input} value={form.layer} onChange={(e) => { set('layer', e.target.value); setCountry(''); }}>
              {meta.layers.filter((l) => l.available && l.layer !== 'ASR').map((l) => <option key={l.layer} value={l.layer}>{l.layer}</option>)}
            </select>
          </label>
          <label className="flex flex-col gap-1">Country
            <select className={input} value={country} onChange={(e) => setCountry(e.target.value)}>
              <option value="">Choose to list its zones…</option>
              {(layerMeta?.countries || []).map((c) => <option key={c.iso} value={c.iso}>{c.country} ({c.zones})</option>)}
            </select>
          </label>
          <label className="flex flex-col gap-1">Filter zones
            <input className={input} value={zoneQuery} onChange={(e) => setZoneQuery(e.target.value)} placeholder="Search by name" />
          </label>
        </div>
        {country && (
          <div className="flex flex-wrap gap-1.5">
            {shownZones.map((z) => (
              <label key={z.id} className={`flex items-center gap-1.5 px-2 py-1 rounded border text-xs cursor-pointer ${form.zone_ids.includes(z.id) ? 'border-purple-500 bg-purple-500/10' : (isDark ? 'border-slate-700' : 'border-slate-300')}`}>
                <input type="checkbox" checked={form.zone_ids.includes(z.id)} onChange={() => toggleIn('zone_ids', z.id)} />{z.name}
              </label>
            ))}
            {!shownZones.length && <span className={muted}>No zones match.</span>}
          </div>
        )}
        <div className="text-xs">
          <div className="font-semibold mb-1">Selected zones ({form.zone_ids.length})</div>
          <div className="flex flex-wrap gap-1.5">
            {form.zone_ids.map((id) => (
              <span key={id} className="px-2 py-0.5 rounded-full bg-purple-500/15 text-purple-300 border border-purple-500/40">
                {zoneName(id)} <button type="button" className="ml-1 cursor-pointer" onClick={() => toggleIn('zone_ids', id)} aria-label="Remove zone">×</button>
              </span>
            ))}
            {!form.zone_ids.length && <span className={muted}>None yet. Choose a country above, or click a zone on the map.</span>}
          </div>
        </div>

        <div className="text-xs">
          <div className="font-semibold mb-1">Alert when the aircraft</div>
          <div className="flex flex-wrap gap-3">
            {Object.entries(EVENT_LABELS).map(([k, label]) => (
              <label key={k} className="flex items-center gap-1.5 cursor-pointer"><input type="checkbox" checked={form.events.includes(k)} onChange={() => toggleIn('events', k)} />{label}</label>
            ))}
          </div>
          {needsDwell && (
            <label className="flex items-center gap-2 mt-2">Dwell after
              <input type="number" min="1" max="1440" className={`${input} w-20`} value={form.dwell_minutes} onChange={(e) => set('dwell_minutes', e.target.value)} /> minutes inside
            </label>
          )}
        </div>

        <div className="text-xs">
          <div className="font-semibold mb-1">Aircraft</div>
          <div className="flex flex-wrap gap-3">
            {Object.entries(CATEGORY_LABELS).map(([k, label]) => (
              <label key={k} className="flex items-center gap-1.5 cursor-pointer"><input type="checkbox" checked={form.categories.includes(k)} onChange={() => toggleIn('categories', k)} />{label}</label>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-3 mt-2">
            <label className="flex items-center gap-1.5">Registration country
              <select className={input} value={form.country_mode} onChange={(e) => set('country_mode', e.target.value)}>
                <option value="any">Any</option>
                <option value="foreign">Foreign to the zone</option>
                <option value="list">Only these…</option>
              </select>
            </label>
            {form.country_mode === 'list' && (
              <input className={`${input} w-64`} placeholder="Countries, comma separated (e.g. Pakistan, China)"
                value={form.countries.join(', ')} onChange={(e) => set('countries', e.target.value.split(',').map((x) => x.trim()).filter(Boolean))} />
            )}
          </div>
          {form.country_mode !== 'any' && <div className={`mt-1 ${muted}`}>Only aircraft whose country is confirmed (data source, operator, or ICAO block) are matched.</div>}
          <div className="flex flex-wrap gap-3 mt-2">
            <label className="flex items-center gap-1.5">Altitude ft ≥ <input type="number" className={`${input} w-24`} value={form.min_alt_ft} onChange={(e) => set('min_alt_ft', e.target.value)} /></label>
            <label className="flex items-center gap-1.5">≤ <input type="number" className={`${input} w-24`} value={form.max_alt_ft} onChange={(e) => set('max_alt_ft', e.target.value)} /></label>
            <label className="flex items-center gap-1.5">Speed kts ≥ <input type="number" className={`${input} w-20`} value={form.min_speed_kts} onChange={(e) => set('min_speed_kts', e.target.value)} /></label>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-4 text-xs">
          <label className="flex items-center gap-1.5">Severity
            <select className={input} value={form.severity} onChange={(e) => set('severity', e.target.value)}>
              {['low', 'medium', 'high', 'critical'].map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
          </label>
          <label className="flex items-center gap-1.5">Repeat no sooner than
            <input type="number" min="1" className={`${input} w-20`} value={form.cooldown_minutes} onChange={(e) => set('cooldown_minutes', e.target.value)} /> min per aircraft
          </label>
          <label className="flex items-center gap-1.5">Max
            <input type="number" min="1" className={`${input} w-16`} value={form.max_per_hour} onChange={(e) => set('max_per_hour', e.target.value)} /> alerts / hour
          </label>
          <label className="flex items-center gap-1.5 cursor-pointer"><input type="checkbox" checked={form.notify_email} onChange={(e) => set('notify_email', e.target.checked)} />E-mail me</label>
          <label className="flex items-center gap-1.5 cursor-pointer"><input type="checkbox" checked={form.enabled} onChange={(e) => set('enabled', e.target.checked)} />Enabled</label>
        </div>
        {msg && <div className="text-xs text-amber-400">{msg}</div>}
        <div><button disabled={busy} className={`${btn} bg-purple-600 text-white disabled:opacity-50`} onClick={save}>{busy ? 'Saving…' : 'Save rule'}</button></div>
      </div>
    );
  }

  // ── list + history ──────────────────────────────────────────────────────────────────────
  return (
    <div className="flex flex-col gap-4">
      <div className={`border rounded-xl p-5 flex flex-col gap-3 ${card}`}>
        <div className="flex items-center justify-between">
          <div>
            <h2 className="text-base font-semibold text-purple-400">Zone alerts</h2>
            <p className={`text-xs ${muted}`}>Be told when aircraft enter, leave, stay in, land in or take off from ADIZ / EEZ zones. {isAdmin ? 'As admin you see every user’s rules.' : 'Your rules and alerts are private to you and admins.'}</p>
          </div>
          <button className={`${btn} bg-purple-600 text-white`} onClick={() => startNew(null)}>+ New zone alert</button>
        </div>
        {msg && <div className="text-xs text-amber-400">{msg}</div>}
        {!rules.length && <div className={`text-xs ${muted}`}>No zone alerts yet. You can also click a zone on the map (layers button, bottom right) and choose “Create alert for this zone”.</div>}
        <div className="flex flex-col gap-2">
          {rules.map((r) => (
            <div key={r.id} className={`border rounded-lg p-3 flex flex-wrap items-center gap-3 text-xs ${isDark ? 'border-slate-700' : 'border-slate-200'}`}>
              <div className="flex-1 min-w-[220px]">
                <div className="font-bold text-sm">{r.name} {!r.enabled && <span className={`ml-1 ${muted}`}>(paused)</span>}</div>
                <div className={muted}>
                  {r.zone_ids.length} zone{r.zone_ids.length === 1 ? '' : 's'} · {r.events.map((e) => EVENT_LABELS[e] || e).join(', ')} · {r.categories.map((c) => CATEGORY_LABELS[c] || c).join(', ')}
                  {isAdmin && <> · owner {r.owner_email}</>}
                </div>
                <div className={muted}>{r.alerts_24h} alert{r.alerts_24h === 1 ? '' : 's'} in the last 24 h · severity {r.severity}</div>
              </div>
              <button className={`${btn} border`} onClick={() => openHistory(r)}>History</button>
              <button className={`${btn} border`} onClick={() => edit(r)}>Edit</button>
              <button className={`${btn} border`} onClick={() => toggleEnabled(r)}>{r.enabled ? 'Pause' : 'Resume'}</button>
              <button className={`${btn} border text-red-400`} onClick={() => remove(r)}>Delete</button>
            </div>
          ))}
        </div>
      </div>

      {history && (
        <div className={`border rounded-xl p-5 ${card}`}>
          <div className="flex items-center justify-between mb-2">
            <h3 className="text-sm font-semibold">History · {history.rule.name} <span className={muted}>(last 72 h, {history.alerts.length})</span></h3>
            <button className={`${btn} border`} onClick={() => setHistory(null)}>Close</button>
          </div>
          {!history.alerts.length && <div className={`text-xs ${muted}`}>No alerts from this rule yet.</div>}
          <div className="flex flex-col divide-y divide-slate-700/30 max-h-96 overflow-y-auto">
            {history.alerts.map((a) => (
              <div key={a.id} className="py-2 text-xs">
                <div className={muted}>{formatDateTime(a.detected_at)} · {a.hex?.toUpperCase()} · {a.severity_level}</div>
                <div>{a.description}</div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
