/**
 * Border monitoring (replaces Border scan in the night-light workspace). It is the satellite Border scan's own explorer: the same borders, states and two-point stretch, with the distance from the border in exact km (no map tiles) on the
 * India side and the other side. Instead of setting up a scan it measures the night's light in that corridor and draws ONLY that light on the map.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { Eraser, Radar } from "lucide-react";
import { Button } from "@geoint/ui";
import type { RailPanelProps } from "@app/modules/types";
import { ErrorNote, Spinner, TableScroll } from "@app/admin/ui";
import { BorderExplorer, type CorridorSettings } from "../borders/BorderExplorer";
import { useMapInstance } from "../borders/useMapInstance";
import { nightBorderClient, borderMeasure, type BorderBody, type BorderMeasured, type ClipStat } from "./api";
import { PanelShell } from "./PanelShell";
import { clearClip, showClip } from "./layers";
import { setNightDate, useNightState } from "./night-state";
import { CLASS_COLOUR, dayText, radianceText } from "./logic";

const PART = { india: "India side", foreign: "Other side" } as Record<string, string>;

function toBody(date: string, s: CorridorSettings): BorderBody {
  return { date, codes: s.codes, states: s.states, india_km: s.indiaKm ?? 1, foreign_km: s.foreignKm ?? 1,
    segment: s.segment ? { a: s.segment.a, b: s.segment.b, code: s.segment.code ?? null } : null,
    region: s.region && s.region.shape === "rectangle" ? { west: s.region.west, south: s.region.south, east: s.region.east, north: s.region.north } : null };
}

const label = (key: string, names: Record<string, string> | undefined): string => { const [code, part] = key.split(":"); return `${names?.[code] ?? code} · ${PART[part] ?? part}`; };

export default function NightBorderPanel({ mapControllerRef, onClose }: RailPanelProps) {
  const map = useMapInstance(mapControllerRef);
  const n = useNightState();
  const accepted = n.days.filter((d) => d.state === "accepted");
  const curDay = n.days.find((d) => d.date === n.date);
  const activeDate = curDay?.state === "accepted" ? n.date : (accepted[0]?.date ?? n.date);
  const day = n.days.find((d) => d.date === activeDate);
  const [result, setResult] = useState<BorderMeasured | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const last = useRef<CorridorSettings | null>(null);
  const seq = useRef(0);

  const run = useCallback(async (s: CorridorSettings, date: string) => {
    const mine = ++seq.current;
    setBusy(true); setError(null);
    try {
      const r = await borderMeasure(toBody(date, s));
      if (mine !== seq.current) return;
      setResult(r);
      showClip("border", "Border light (chosen corridor)", r.token, r.coordinates);
    } catch (e) { if (mine === seq.current) { setError(e); setResult(null); clearClip("border"); } }
    finally { if (mine === seq.current) setBusy(false); }
  }, []);
  const measure = (s: CorridorSettings) => { last.current = s; if (activeDate && day?.state === "accepted") void run(s, activeDate); };
  useEffect(() => {                                           // another night: the same corridor, that night's light
    if (last.current && activeDate && day?.state === "accepted") void run(last.current, activeDate);
    else if (day?.state === "no_light") { setResult(null); clearClip("border"); }
  }, [activeDate]);                                               // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => clearClip("border"), []);
  const clear = () => { last.current = null; seq.current++; setResult(null); setError(null); setBusy(false); clearClip("border"); };

  const t: ClipStat | null = result?.total ?? null;
  const total = t ? t.low + t.average + t.high : 0;
  return (
    <PanelShell id="border" title="Border monitoring" icon={<Radar className="h-[18px] w-[18px]" aria-hidden="true" />} badge={<span className="rounded-full border px-2 py-0.5 text-xs text-amber-500">{activeDate ? dayText(activeDate) : "-"}</span>}
      actions={result || busy ? <Button size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={clear}><Eraser className="me-1 h-3 w-3" aria-hidden="true" />Clear</Button> : null} onClose={onClose} width={440}>
      {accepted.length > 0 && (
        <label className="flex items-center justify-between gap-2 text-xs">
          <span className="text-muted-foreground">Analysis night</span>
          <select aria-label="Border analysis night" value={activeDate} onChange={(e) => setNightDate(e.target.value)} className="h-7 rounded-md border border-input bg-background px-2 text-xs tabular-nums">
            {accepted.map((d) => <option key={d.date} value={d.date}>{dayText(d.date)}</option>)}
          </select>
        </label>
      )}
      {day?.state === "no_light" && <p className="rounded-md border border-dashed p-2 text-xs text-muted-foreground">No accepted light this night, so there is no border light to show. Choose another night.</p>}
      <BorderExplorer map={map} targets={null} onCreate={measure} actionLabel="Measure the light in this corridor" boxLabel="Measure the box between them" client={nightBorderClient} exactKm busy={busy || day?.state !== "accepted"} />
      <ErrorNote error={error} />
      {busy && <Spinner label="Measuring the corridor (the first time for a night takes a little while)…" />}
      {t && result && (
        <div className="space-y-2 border-t pt-3" aria-label="Border light">
          <div className="grid grid-cols-3 gap-2 text-center text-xs">
            <div className="rounded-md border p-2"><p className="text-muted-foreground">Lit cells</p><p className="text-base font-semibold tabular-nums">{t.lit.toLocaleString("en-US")}</p></div>
            <div className="rounded-md border p-2"><p className="text-muted-foreground">Mean</p><p className="text-base font-semibold tabular-nums">{radianceText(t.mean)}</p></div>
            <div className="rounded-md border p-2"><p className="text-muted-foreground">Peak</p><p className="text-base font-semibold tabular-nums">{radianceText(t.peak)}</p></div>
          </div>
          {total > 0 && <div className="flex h-2 overflow-hidden rounded-full bg-muted" role="img" aria-label="Brightness classes in the corridor">{(["low", "average", "high"] as const).map((k) => <span key={k} style={{ width: `${(100 * t[k]) / total}%`, background: CLASS_COLOUR[k] }} title={`${k}: ${t[k].toLocaleString("en-US")} cells`} />)}</div>}
          {Object.keys(result.parts).length > 0 && (
            <TableScroll>
              <table className="w-full text-xs"><thead><tr><th className="px-2 py-1 text-start">Part</th><th className="px-2 py-1 text-end">Lit cells</th><th className="px-2 py-1 text-end">Mean</th><th className="px-2 py-1 text-end">Peak</th><th className="px-2 py-1 text-end">High</th></tr></thead>
                <tbody>{Object.entries(result.parts).map(([k, v]) => <tr key={k} className="border-t"><td className="px-2 py-1 font-medium">{label(k, result.names)}</td><td className="px-2 py-1 text-end tabular-nums">{v.lit.toLocaleString("en-US")}</td><td className="px-2 py-1 text-end tabular-nums">{radianceText(v.mean)}</td><td className="px-2 py-1 text-end tabular-nums">{radianceText(v.peak)}</td><td className="px-2 py-1 text-end tabular-nums">{v.high.toLocaleString("en-US")}</td></tr>)}</tbody></table>
            </TableScroll>)}
          <p className="text-[11px] text-muted-foreground">{result.kind === "corridor" ? `Within ${result.india_km ?? 0} km of the border on the India side and ${result.foreign_km ?? 0} km on the other side. ` : ""}It appears in the Layers list as “Border light”.</p>
        </div>)}
    </PanelShell>
  );
}
