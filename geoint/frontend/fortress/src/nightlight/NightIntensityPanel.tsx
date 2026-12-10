/** Intensity: what the chosen night looks like as a whole, the brightness classes (each is a layer on the map), the quality masks, and the legend. */
import { Flame } from "lucide-react";
import type { RailPanelProps } from "@app/modules/types";
import { ErrorNote, Spinner, useLoad } from "@app/admin/ui";
import { fetchNightStats } from "./api";
import { PanelShell } from "./PanelShell";
import { wantLayer, useWantedRoles, type ImageRole } from "./layers";
import { setNightDate, setMedianFilter, setMinNeighbors, setSatellite, setThresholds, useNightState, type SatelliteChoice } from "./night-state";
import { CLASS_COLOUR, dayText, radianceText, satLabel } from "./logic";

function Card({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return <div className="rounded-md border p-2 text-center"><p className="text-[11px] uppercase tracking-wide text-muted-foreground">{label}</p><p className="mt-0.5 text-lg font-semibold tabular-nums">{value}</p>{sub && <p className="text-[11px] text-muted-foreground">{sub}</p>}</div>;
}

const SAT_OPTIONS: { id: SatelliteChoice; label: string }[] = [
  { id: "", label: "Best" },
  { id: "noaa20", label: "NOAA-20" },
  { id: "noaa21", label: "NOAA-21" },
];

export default function NightIntensityPanel({ onClose }: RailPanelProps) {
  const n = useNightState();
  const wanted = useWantedRoles();
  const accepted = n.days.filter((d) => d.state === "accepted");
  const day = n.days.find((d) => d.date === n.date);
  const activeDate = day?.state === "accepted" ? n.date : (accepted[0]?.date ?? n.date);
  const activeDay = n.days.find((d) => d.date === activeDate);
  const satPass = n.satellite ? activeDay?.passes?.find((p) => p.satellite === n.satellite) : undefined;
  const shownCells = satPass ? satPass.valid_cells : (activeDay?.valid_cells ?? null);
  const hasSatLight = activeDay?.state === "accepted" && (!n.satellite || (satPass?.valid_cells ?? 0) > 0);
  const stats = useLoad(
    () => (activeDate && hasSatLight ? fetchNightStats(activeDate, n.satellite, n.lowMax, n.avgMax, n.medianFilter, n.minNeighbors) : Promise.resolve(null)),
    [activeDate, hasSatLight, n.satellite, n.lowMax, n.avgMax, n.medianFilter, n.minNeighbors],
    0,
  );
  const s = stats.data;
  const labels = {
    low: `Low (<${n.lowMax})`,
    average: `Average (${n.lowMax}-${n.avgMax})`,
    high: `High (${n.avgMax}+)`,
  } as const;
  const Toggle = ({ role, label, colour, disabled }: { role: ImageRole; label: string; colour?: string; disabled?: boolean }) => (
    <label className={`flex items-center gap-2 text-xs ${disabled ? "opacity-50" : ""}`}>
      <input type="checkbox" checked={wanted.has(role)} disabled={disabled} onChange={(e) => wantLayer(role, e.target.checked)} />
      {colour && <span className="h-2.5 w-2.5 rounded-sm" style={{ background: colour }} />}{label}
    </label>);
  return (
    <PanelShell id="intensity" title="Intensity" icon={<Flame className="h-[18px] w-[18px]" aria-hidden="true" />} badge={<span className="rounded-full border px-2 py-0.5 text-xs text-amber-500">{activeDate ? dayText(activeDate) : "-"}</span>} onClose={onClose}>
      {n.days.length > 0 && (
        <div className="space-y-1.5">
          <label className="flex items-center justify-between gap-2 text-xs">
            <span className="text-muted-foreground">Analysis night</span>
            <select aria-label="Analysis night" value={activeDate} onChange={(e) => setNightDate(e.target.value)} className="h-7 rounded-md border border-input bg-background px-2 text-xs tabular-nums">
              {n.days.map((d) => <option key={d.date} value={d.date}>{dayText(d.date)}{d.state === "no_light" ? " (no light)" : ""}</option>)}
            </select>
          </label>
          <div className="flex items-center justify-between gap-2 text-xs">
            <span className="text-muted-foreground">Satellite</span>
            <div className="inline-flex rounded-md border border-input bg-background p-0.5">
              {SAT_OPTIONS.map((opt) => (
                <button
                  key={opt.id || "best"}
                  type="button"
                  onClick={() => setSatellite(opt.id)}
                  className={`rounded px-2 py-0.5 text-[11px] font-medium transition-colors ${n.satellite === opt.id ? "bg-amber-500/20 text-amber-300" : "text-muted-foreground hover:text-foreground"}`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>
        </div>
      )}
      <ErrorNote error={stats.error} />
      <div className="grid grid-cols-2 gap-2">
        <Card label="Available nights" value={String(n.days.length)} sub={`${accepted.length} with light`} />
        <Card label="Accepted cells" value={shownCells !== null ? shownCells.toLocaleString("en-US") : "-"} sub={n.satellite ? satLabel(n.satellite) : (activeDay ? activeDay.satellites.map(satLabel).join(" + ") : "")} />
        <Card label="Typical intensity" value={radianceText(s?.median ?? null)} sub="median nW/cm²/sr" />
        <Card label="Brightest peak" value={radianceText(s?.max ?? null)} sub="nW/cm²/sr" />
      </div>
      {(activeDay?.state === "no_light" || (n.satellite && (!satPass || satPass.valid_cells <= 0))) && (
        <p className="rounded-md border border-dashed border-amber-500/40 bg-amber-500/10 p-2 text-xs text-amber-200">
          No accepted light for this {n.satellite ? `${satLabel(n.satellite)} pass` : "night"} (cloud, moon or viewing angle removed every cell). That is a gap in the data, not darkness.
        </p>
      )}
      {stats.loading && !s && <Spinner />}
      {s && (
        <div className="space-y-1.5 rounded-md border p-2">
          <p className="text-xs font-medium">Lit cells by brightness</p>
          <div className="flex h-3 overflow-hidden rounded-full bg-muted" role="img" aria-label="Share of lit cells in each brightness class">
            {(["low", "average", "high"] as const).map((k) => <span key={k} style={{ width: `${s.classes[k].share}%`, background: CLASS_COLOUR[k] }} title={`${labels[k]}: ${s.classes[k].share}%`} />)}
          </div>
          <ul className="space-y-0.5 text-xs">{(["low", "average", "high"] as const).map((k) => <li key={k} className="flex items-center gap-2"><span className="h-2.5 w-2.5 rounded-sm" style={{ background: CLASS_COLOUR[k] }} />{labels[k]} nW/cm²/sr<span className="ms-auto tabular-nums text-muted-foreground">{s.classes[k].share}%</span></li>)}</ul>
          <p className="text-[11px] text-muted-foreground">Shares come from {s.sampling}, so they are what the night looks like, not an exact count.</p>
        </div>)}
      <div className="space-y-2 rounded-md border p-2">
        <p className="text-xs font-medium">Manual thresholds (nW/cm²/sr)</p>
        <label className="block space-y-1 text-[11px]">
          <span className="flex justify-between text-muted-foreground"><span>Low max</span><span className="tabular-nums text-foreground">{n.lowMax} nW</span></span>
          <input type="range" min={1} max={25} step={0.5} value={n.lowMax} onChange={(e) => { const v = Number(e.target.value); setThresholds(v, Math.max(n.avgMax, v + 1)); }} className="w-full accent-sky-400" />
        </label>
        <label className="block space-y-1 text-[11px]">
          <span className="flex justify-between text-muted-foreground"><span>Average max (High starts above)</span><span className="tabular-nums text-foreground">{n.avgMax} nW</span></span>
          <input type="range" min={Math.max(5, n.lowMax + 1)} max={100} step={1} value={n.avgMax} onChange={(e) => setThresholds(n.lowMax, Number(e.target.value))} className="w-full accent-amber-400" />
        </label>
      </div>
      <div className="space-y-2 rounded-md border p-2">
        <p className="text-xs font-medium">Swath-edge & pixel filtering</p>
        <label className="flex items-center gap-2 text-xs">
          <input type="checkbox" checked={n.medianFilter} onChange={(e) => setMedianFilter(e.target.checked)} />
          <span>Apply 3×3 median filter (removes spikes & swath noise)</span>
        </label>
        <label className="block space-y-1 text-[11px]">
          <span className="flex justify-between text-muted-foreground"><span>Valid pixel threshold (min 3×3 neighbors)</span><span className="tabular-nums text-foreground">{n.minNeighbors === 1 ? "Off (1)" : `${n.minNeighbors} / 9`}</span></span>
          <input type="range" min={1} max={7} step={1} value={n.minNeighbors} onChange={(e) => setMinNeighbors(Number(e.target.value))} className="w-full accent-cyan-400" />
        </label>
      </div>
      <div className="space-y-1.5 rounded-md border p-2">
        <p className="text-xs font-medium">Show on the map (they appear in the Layers list)</p>
        {n.loadingLayer && <Spinner label={n.loadingLayer} />}
        <Toggle role="display" label="Night light (radiance)" disabled={!activeDay?.has_display} />
        <Toggle role="bright" label="Bright picture (JPSS look: orange to cream, 2 to 100 nW)" colour="#ffcd46" disabled={!activeDay?.has_display} />
        <Toggle role="low" label={`Low intensity (<${n.lowMax} nW)`} colour={CLASS_COLOUR.low} disabled={!hasSatLight} />
        <Toggle role="average" label={`Average intensity (${n.lowMax}-${n.avgMax} nW)`} colour={CLASS_COLOUR.average} disabled={!hasSatLight} />
        <Toggle role="high" label={`High intensity (${n.avgMax}+ nW)`} colour={CLASS_COLOUR.high} disabled={!hasSatLight} />
        <p className="pt-1 text-xs font-medium">Quality masks</p>
        <Toggle role="cloud" label="Cloud confidence mask" disabled={!activeDay?.has_cloud} />
        <Toggle role="quality" label="Observation quality mask" disabled={!activeDay?.has_quality} />
        <p className="text-[11px] text-muted-foreground">A class is drawn the first time it is asked for each night and threshold setting, which can take a little while.</p>
      </div>
    </PanelShell>
  );
}
