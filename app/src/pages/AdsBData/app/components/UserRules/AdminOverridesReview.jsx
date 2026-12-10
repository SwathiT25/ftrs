import { useCallback, useEffect, useState } from 'react';
import { api } from '../../lib/api';

/** Admin: every user's personal rule versions (read-only), with a way to clear one. */
export default function AdminOverridesReview({ isDark }) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState(null);
  const [err, setErr] = useState('');
  const load = useCallback(() => api.ruleOverrides.admin().then(setData).catch((e) => setErr(e.message)), []);
  useEffect(() => { if (open) load(); }, [open, load]);
  const line = (r) => [
    r.thresholds && Object.keys(r.thresholds).length ? Object.entries(r.thresholds).map(([k, v]) => `${k}=${v}`).join(', ') : null,
    r.add_countries?.length ? `+countries: ${r.add_countries.join(', ')}` : null, r.remove_countries?.length ? `hidden countries: ${r.remove_countries.join(', ')}` : null,
    r.add_airports?.length ? `+airports: ${r.add_airports.join(', ')}` : null, r.remove_airports?.length ? `hidden airports: ${r.remove_airports.join(', ')}` : null,
    r.severity ? `severity ${r.severity}` : null, r.channels && Object.keys(r.channels).length ? `channels ${JSON.stringify(r.channels)}` : null,
  ].filter(Boolean).join(' · ') || 'no value changes';
  const box = isDark ? 'bg-[#0A112B] border-[#16223A] text-[#EEEEF5]' : 'bg-white border-slate-200 text-slate-800';
  return (
    <div className={`p-4 rounded-xl border mb-4 text-xs font-mono ${box}`}>
      <button type="button" onClick={() => setOpen(!open)} className="font-bold text-blue-400">{open ? '▼' : '▶'} USERS’ PERSONAL RULE VERSIONS (administrator review)</button>
      {open && (
        <div className="mt-3 space-y-2">
          <div className={isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}>What each user changed on their own copy of a rule. The admin’s rules are not affected. You can clear a user’s version of a rule.</div>
          {err && <div role="alert" className="text-amber-400">{err}</div>}
          {data && !data.users.length && <div>Nobody has customised a rule.</div>}
          {(data?.users || []).map((u) => (
            <div key={u.user_id} className={`rounded-lg border p-2 ${isDark ? 'border-[#16223A]' : 'border-slate-200'}`}>
              <b>{u.email || `user ${u.user_id}`}</b>
              {u.rules.map((r) => (
                <div key={r.rule_code} className="flex flex-wrap items-center gap-2 mt-1">
                  <span className="text-[#3B82F6] font-bold">{r.rule_code}</span><span>mode: {r.mode}</span><span className="flex-1">{line(r)}</span>
                  <button type="button" className="px-2 py-0.5 rounded border border-red-500/50 text-red-400"
                    onClick={async () => { if (window.confirm(`Clear ${u.email}’s version of ${r.rule_code}?`)) { await api.ruleOverrides.adminClear(u.user_id, r.rule_code); load(); } }}>CLEAR</button>
                </div>
              ))}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
