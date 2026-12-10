import { useCallback, useEffect, useMemo, useState } from 'react';
import { ADSB_API_BASE, adsbAuthHeaders } from '../../apiBase';
import { api } from '../../lib/api';

// The same airport selection the administrator has on AIR-001: pick a category, filter, click rows to include or remove airports,
// chips for what is monitored. For a user the "list" is the admin's list with their own hides and additions applied.
const CATEGORIES = [
  { value: 'all', label: '🌐 All Airports & Airbases (Global Database Search)' },
  { value: 'priority', label: '⭐ Priority Airbases / Airports' },
  { value: 'military', label: '🛡️ Military Airbases & Stations' },
  { value: 'large', label: '✈️ Large International Airports' },
  { value: 'medium', label: '🛩️ Medium Regional Airports' },
  { value: 'small', label: '🛩️ Small Local Airfields' },
  { value: 'heliport', label: '🚁 Heliports & Helipads' },
  { value: 'other', label: '⚓ Other / Seaplane & Local Strips' },
];

export default function AirportSelector({ onChanged }) {
  const [view, setView] = useState(null);
  const [category, setCategory] = useState('priority');
  const [list, setList] = useState([]);
  const [loading, setLoading] = useState(false);
  const [filter, setFilter] = useState('');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');

  const load = useCallback(() => api.air001.mine().then(setView).catch((e) => setMsg(e.message)), []);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    let live = true;
    setLoading(true);
    fetch(`${ADSB_API_BASE}/airports/by-type?category=${category}`, { headers: adsbAuthHeaders() })
      .then((r) => r.json()).then((d) => { if (live) setList(Array.isArray(d) ? d : []); })
      .catch(() => { if (live) setList([]); }).finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [category]);

  const apply = async (body) => {
    setBusy(true); setMsg('');
    try { setView(await api.air001.update(body)); onChanged?.(); } catch (e) { setMsg(e.message); } finally { setBusy(false); }
  };
  const selected = useMemo(() => new Set((view?.airports || []).filter((a) => !a.removed).map((a) => a.ident)), [view]);
  const hidden = (view?.airports || []).filter((a) => a.removed);
  const chips = (view?.airports || []).filter((a) => !a.removed);
  const shown = useMemo(() => {
    const t = filter.trim().toLowerCase();
    return list.filter((a) => !t || `${a.ident} ${a.name || ''} ${a.iso_country || ''} ${a.municipality || ''}`.toLowerCase().includes(t));
  }, [list, filter]);
  const toggle = (apt) => {
    const id = String(apt.ident).toUpperCase();
    return selected.has(id) ? apply({ remove: [id] }) : apply({ add: [id] });
  };

  if (!view) return <div className="text-xs font-mono animate-pulse">{msg || 'Loading your airports…'}</div>;
  return (
    <div className="p-4 rounded-xl bg-[#060814] border border-[#16223A] space-y-3.5">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 border-b border-[#16223A] pb-3">
        <div>
          <div className="text-xs font-mono uppercase text-white font-bold flex items-center gap-2">
            <span>✈️ MY MONITORED AIRBASES / AIRPORTS</span>
            <span className="px-2.5 py-0.5 rounded-full bg-[#3B82F6]/20 border border-[#3B82F6]/40 text-[#3B82F6] font-mono text-[11px] font-bold">({view.effective_count})</span>
          </div>
          <p className="text-[10px] text-[#A6B0D0] font-sans mt-0.5">
            Starts as the administrator’s list ({view.system_count}). Choose a category, filter, and click rows to include or remove airports for your version. Only you are affected.
          </p>
        </div>
        <button type="button" disabled={busy || (!view.added_count && !view.removed_count)}
          onClick={() => { if (window.confirm('Go back to the administrator’s list? Your additions and hidden airports are forgotten.')) apply({ reset: true }); }}
          className="px-2.5 py-1 bg-red-500/20 border border-red-500/40 text-red-400 hover:bg-red-500/30 rounded-lg text-xs font-bold transition-all cursor-pointer disabled:opacity-40">
          Reset to admin’s list
        </button>
      </div>

      <div className="p-2.5 rounded-lg bg-[#0A112B] border border-[#16223A]">
        <div className="text-[10px] font-mono text-[#A6B0D0] uppercase font-bold mb-1.5 flex items-center justify-between">
          <span>Currently monitored ({chips.length}){view.added_count ? ` · ${view.added_count} added by you` : ''}</span>
          <span className="text-[9px] text-[#3B82F6]">Click ✕ on any chip to remove</span>
        </div>
        <div className="flex flex-wrap gap-1.5 max-h-32 overflow-y-auto pr-1 custom-scrollbar">
          {chips.map((a) => (
            <span key={a.ident} className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border text-xs font-mono text-white ${a.added ? 'bg-violet-500/20 border-violet-500/50' : 'bg-[#16223A] border-[#2A3E66]'}`}>
              <span className="font-bold text-[#3B82F6]">{a.ident}</span>
              <span className="text-[#A6B0D0] text-[11px] truncate max-w-[180px]">{a.name || a.ident}{a.iso_country ? ` (${a.iso_country})` : ''}</span>
              <button type="button" disabled={busy} onClick={() => apply({ remove: [a.ident] })} className="text-red-400 hover:text-red-300 ml-1 font-bold" title="Remove for me" aria-label={`Remove ${a.ident}`}>✕</button>
            </span>
          ))}
        </div>
        {hidden.length > 0 && (
          <div className="mt-2 pt-2 border-t border-[#16223A]">
            <div className="text-[10px] font-mono text-[#A6B0D0] uppercase font-bold mb-1">Hidden from your version ({hidden.length}) — click ↺ to bring back</div>
            <div className="flex flex-wrap gap-1.5 max-h-24 overflow-y-auto pr-1 custom-scrollbar">
              {hidden.map((a) => (
                <span key={a.ident} className="inline-flex items-center gap-1 px-2 py-0.5 rounded-lg border border-slate-500/40 text-[11px] font-mono text-slate-500 line-through">
                  {a.ident}
                  <button type="button" disabled={busy} onClick={() => apply({ add: [a.ident] })} className="no-underline text-slate-300" title="Bring back" aria-label={`Bring back ${a.ident}`}>↺</button>
                </span>
              ))}
            </div>
          </div>
        )}
      </div>

      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        <div>
          <label className="block text-[10px] font-mono uppercase text-[#A6B0D0] font-bold mb-1">1. Select Airport Category / Type:</label>
          <select value={category} onChange={(e) => setCategory(e.target.value)}
            className="w-full bg-[#0A112B] border border-[#16223A] text-xs font-mono text-white rounded-lg px-3 py-2 focus:border-[#3B82F6] focus:outline-none cursor-pointer">
            {CATEGORIES.map((c) => <option key={c.value} value={c.value} className="bg-[#0A112B] text-white">{c.label}</option>)}
          </select>
        </div>
        <div className="md:col-span-2">
          <label className="block text-[10px] font-mono uppercase text-[#A6B0D0] font-bold mb-1">2. Search & Filter Airports in "{CATEGORIES.find((c) => c.value === category)?.label || category}":</label>
          <input type="text" placeholder="Type ICAO code, Airport Name, or Country (e.g. Nur Khan, OPRN, PK)..." value={filter} onChange={(e) => setFilter(e.target.value)}
            className="w-full bg-[#0A112B] border border-[#16223A] text-xs font-mono text-white rounded-lg px-3 py-2 focus:border-[#3B82F6] focus:outline-none" />
        </div>
      </div>

      <div className="rounded-lg border border-[#16223A] bg-[#0A112B] overflow-hidden">
        <div className="p-2 bg-[#060814] border-b border-[#16223A] text-[10px] font-mono text-[#A6B0D0] flex items-center justify-between">
          <span>Click any row or checkbox to include or remove airport</span>
          <span>{loading ? 'Loading airports...' : `Showing ${shown.length} airports`}</span>
        </div>
        {loading ? (
          <div className="p-6 text-center text-xs font-mono text-[#A6B0D0] animate-pulse">⏳ Fetching master airport database records...</div>
        ) : (
          <div className="max-h-56 overflow-y-auto custom-scrollbar divide-y divide-[#16223A]">
            {shown.length === 0 ? <div className="p-4 text-center text-xs font-mono text-[#A6B0D0]">No airports match filter "{filter}"</div> : shown.map((apt) => {
              const id = String(apt.ident).toUpperCase();
              const on = selected.has(id);
              return (
                <div key={id} onClick={() => !busy && toggle(apt)}
                  className={`px-3 py-2 text-xs flex items-center justify-between cursor-pointer transition-colors ${on ? 'bg-[#3B82F6]/20 text-white font-medium' : 'hover:bg-[#16223A]/60 text-[#CBD5E1]'}`}>
                  <div className="flex items-center gap-2 truncate pr-2">
                    <input type="checkbox" checked={on} onChange={() => {}} className="cursor-pointer accent-[#3B82F6]" />
                    <span className={`font-mono text-xs px-1.5 py-0.5 rounded ${on ? 'bg-[#3B82F6] text-white font-bold' : 'bg-[#16223A] text-[#93C5FD]'}`}>{id}</span>
                    <span className="truncate">{apt.name}</span>
                    {apt.municipality && <span className="text-[11px] text-[#A6B0D0]">({apt.municipality})</span>}
                  </div>
                  <div className="flex items-center gap-2 font-mono text-[11px] shrink-0">
                    <span className="text-[#94A3B8]">{apt.iso_country}</span>
                    {apt.is_priority && <span className="text-pink-400 font-bold" title="Priority Airbase">⭐ Priority</span>}
                    {apt.is_military && <span className="text-red-400 font-bold" title="Military Airbase">🛡️ Military</span>}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
      {msg && <div role="alert" className="text-xs text-amber-400">{msg}</div>}
    </div>
  );
}
