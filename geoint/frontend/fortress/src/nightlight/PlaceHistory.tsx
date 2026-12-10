import { useEffect, useState } from "react";
import { ArrowLeft, Download, LayoutDashboard, Radar } from "lucide-react";
import { NightTrendGraph } from "./NightTrendGraph";
import { Badge, ErrorNote, Spinner, useLoad } from "@app/admin/ui";
import { downloadDailyExport, fetchSpikeRadar, fetchSpikes, fetchSeries, regionLight, regionSeriesExportUrl, type ManualTrend, type Point, type RegionRow, type Spikes } from "./api";
import { RADAR_META } from "./dashboard-logic";
import { clearClip, clearSpikes, showClip, showSpikes } from "./layers";
import { CLASS_COLOUR, CLASS_LABEL, changeText, changeTone, classShares, dayText, radianceText, type MetricId } from "./logic";

const TONE = { bad: "bad", warn: "warn", ok: "ok", neutral: "neutral" } as const;

export function PlaceDetail({ place, selected, onBack, onPick, points, range, manualTrend }: { place: RegionRow; selected: string; onBack: () => void; onPick: (d: string) => void; points?: Point[]; range?: { from: string; to: string }; manualTrend?: ManualTrend | null }) {
  // `points`: the history already loaded (and cut to a date range) by the trend page; without it the history is read here
  const series = useLoad(() => (points ? Promise.resolve({ name: place.name, points }) : fetchSeries(place.region_id)), [place.region_id, points], 0);
  const radar = useLoad(() => fetchSpikeRadar(place.region_id), [place.region_id], 60_000);
  const pts = points ?? series.data?.points ?? [];
  const [metric, setMetric] = useState<MetricId>("mean");
  const [only, setOnly] = useState(false);
  const [spikeOverlay, setSpikeOverlay] = useState(true);
  const [spikes, setSpikes] = useState<{ loading: boolean; error: string; data: Spikes | null }>({ loading: false, error: "", data: null });
  // "show only this region's light": the night's light cut to the region, replaced when the night changes
  useEffect(() => {
    if (!only || !selected) { clearClip("region-light"); return; }
    let live = true;
    regionLight(place.region_id, selected).then((r) => { if (live) showClip("region-light", `${r.name} (light only)`, r.token, r.coordinates); }).catch(() => { if (live) clearClip("region-light"); });
    return () => { live = false; };
  }, [only, selected, place.region_id]);
  useEffect(() => () => { clearClip("region-light"); clearSpikes(); }, []);
  useEffect(() => {
    if (spikes.data?.status === "ok" && spikeOverlay) showSpikes(spikes.data.features);
    else clearSpikes();
  }, [spikes.data, spikeOverlay]);
  const findSpikes = async () => {
    setSpikes({ loading: true, error: "", data: null });
    try { const d = await fetchSpikes(place.region_id); setSpikes({ loading: false, error: "", data: d }); setSpikeOverlay(true); }
    catch (e) { setSpikes({ loading: false, error: e instanceof Error ? e.message : "Could not compare the nights.", data: null }); }
  };
  const at = pts.find((p) => p.date === selected) ?? pts[pts.length - 1];
  const rd = radar.data;
  const rdMeta = rd ? RADAR_META[rd.status] : null;
  return (
    <div className="space-y-3">
      <button type="button" onClick={onBack} className="flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"><ArrowLeft className="h-3 w-3" aria-hidden="true" />Back</button>
      <h3 className="sr-only">{place.name}</h3>
      <ErrorNote error={series.error} />
      {series.loading && !series.data && <Spinner />}
      {series.data && <NightTrendGraph points={pts} selected={selected} onSelect={onPick} metric={metric} onMetric={setMetric} manualTrend={manualTrend} />}
      <label className="flex items-center gap-1.5 text-xs" title="Cut the night's light to this region and draw only that"><input type="checkbox" checked={only} onChange={(e) => setOnly(e.target.checked)} />Show only this region's light</label>
      {at && (
        <div className="space-y-2 rounded-xl border border-border bg-card p-3 text-xs shadow-sm">
          <div className="flex items-center justify-between"><span className="font-medium">{dayText(at.date)}</span><Badge tone={TONE[changeTone(at.change_percent)]} icon={false}>{changeText(at.change_percent)}</Badge></div>
          <div className="grid grid-cols-3 gap-2 text-center">
            <div><p className="text-muted-foreground">Mean</p><p className="font-semibold tabular-nums">{radianceText(at.mean)}</p></div>
            <div><p className="text-muted-foreground">Peak</p><p className="font-semibold tabular-nums">{radianceText(at.max)}</p></div>
            <div><p className="text-muted-foreground">Seen</p><p className="font-semibold tabular-nums">{at.observed_percent.toFixed(0)}%</p></div>
          </div>
          <div className="flex h-2 overflow-hidden rounded-full bg-muted" role="img" aria-label="Share of lit cells by brightness class">
            {classShares(at).map((c) => <span key={c.key} style={{ width: `${c.share}%`, background: CLASS_COLOUR[c.key] }} title={`${CLASS_LABEL[c.key]}: ${c.share}%`} />)}
          </div>
          <p className="text-muted-foreground">Nights that are not trusted (little of the place was seen) never raise an alert.</p>
        </div>
      )}
      <div className="space-y-1.5 rounded-xl border border-border bg-card p-3 text-xs shadow-sm">
        <div className="flex items-center justify-between gap-2">
          <span className="inline-flex items-center gap-1.5 font-medium"><Radar className="h-3.5 w-3.5 text-primary" aria-hidden="true" />Spike telemetry</span>
          <div className="flex items-center gap-1.5">
            {rd && rdMeta && <Badge tone={rdMeta.tone} icon={false}>{rdMeta.label}</Badge>}
            <button type="button" onClick={() => window.location.assign("/admin/nl-dashboard")} className="inline-flex items-center gap-1 rounded border px-2 py-0.5 hover:bg-accent" title="Open Night-light Intelligence Hub"><LayoutDashboard className="h-3 w-3" aria-hidden="true" />Hub</button>
          </div>
        </div>
        {rd && (
          <div className="grid grid-cols-4 gap-1 text-center text-[10px]">
            <div className="rounded border bg-background/60 px-1 py-1"><p className="text-muted-foreground">Active</p><p className="font-semibold tabular-nums">{rd.counts.active}</p></div>
            <div className="rounded border bg-background/60 px-1 py-1"><p className="text-muted-foreground">Moderate</p><p className="font-semibold tabular-nums text-amber-500">{rd.counts.moderate}</p></div>
            <div className="rounded border bg-background/60 px-1 py-1"><p className="text-muted-foreground">Critical</p><p className="font-semibold tabular-nums text-red-500">{rd.counts.critical_surge}</p></div>
            <div className="rounded border bg-background/60 px-1 py-1"><p className="text-muted-foreground">Blackout</p><p className="font-semibold tabular-nums text-purple-500">{rd.counts.blackout}</p></div>
          </div>
        )}
        <div className="flex items-center justify-between gap-2 pt-1"><p className="font-medium">New and old lights</p><button type="button" onClick={() => void findSpikes()} disabled={spikes.loading} className="rounded border px-2 py-0.5 hover:bg-accent disabled:opacity-50">{spikes.loading ? "Comparing…" : spikes.data ? "Compare again" : "Find them"}</button></div>
        {!spikes.data && !spikes.loading && !spikes.error && <p className="text-muted-foreground">Compares two nights of this region (the pair seen together over the most area, at least 3 days apart) and marks bright spots that are new, lost, brighter or dimmer.</p>}
        {spikes.error && <p className="text-destructive">{spikes.error}</p>}
        {spikes.data?.status !== "ok" && spikes.data && <p className="text-muted-foreground">{spikes.data.note}</p>}
        {spikes.data?.status === "ok" && (
          <>
            <label className="flex items-center gap-1.5 text-xs"><input type="checkbox" checked={spikeOverlay} onChange={(e) => setSpikeOverlay(e.target.checked)} />Show spike-radar overlay on map</label>
            <p className="text-muted-foreground">{dayText(spikes.data.before!)} → {dayText(spikes.data.after!)} · bright-spot threshold {radianceText(spikes.data.threshold_nw)} nW/cm²/sr · {Math.round((spikes.data.overlap_share ?? 0) * 100)}% seen on both nights</p>
            <ul className="space-y-0.5">{Object.entries(spikes.data.counts ?? {}).map(([k, v]) => <li key={k} className="flex justify-between"><span>{k.replace("_", " ").toLowerCase()}</span><span className="tabular-nums">{v}</span></li>)}</ul>
            <p className="font-medium">Area that changed</p>
            <ul className="grid grid-cols-2 gap-x-3 text-muted-foreground">{Object.entries(spikes.data.change_area_km2 ?? {}).filter(([k]) => !k.endsWith("_km2")).map(([k, v]) => <li key={k} className="flex justify-between"><span>{k.replace("_", " ")}</span><span className="tabular-nums">{v.toFixed(1)} km²</span></li>)}</ul>
            <p className="text-[11px] text-muted-foreground">The spots are on the map, one layer per kind (see Layers › New and old lights).</p>
          </>)}
      </div>
      {pts.length > 0 && (
        <div className="space-y-1.5">
          <div className="flex items-center justify-between gap-2 text-xs">
            <span className="font-medium text-muted-foreground">Daily values ({pts.length})</span>
            <div className="flex items-center gap-1">
              <button type="button" onClick={() => void downloadDailyExport(regionSeriesExportUrl(place.region_id, "csv", range?.from, range?.to), `nightlight-${place.region_id}-daily.csv`)} className="inline-flex items-center gap-1 rounded border px-2 py-0.5 hover:bg-accent" title="Download daily values as CSV"><Download className="h-3 w-3" aria-hidden="true" />CSV</button>
              <button type="button" onClick={() => void downloadDailyExport(regionSeriesExportUrl(place.region_id, "xlsx", range?.from, range?.to), `nightlight-${place.region_id}-daily.xlsx`)} className="inline-flex items-center gap-1 rounded border px-2 py-0.5 hover:bg-accent" title="Download daily values as Excel"><Download className="h-3 w-3" aria-hidden="true" />Excel</button>
            </div>
          </div>
          <div className="max-h-56 overflow-auto rounded-xl border border-border bg-card shadow-sm">
            <table className="w-full text-xs"><thead className="sticky top-0 bg-muted/60"><tr><th className="px-2 py-1 text-start">Night</th><th className="px-2 py-1 text-end">Mean</th><th className="px-2 py-1 text-end">Median</th><th className="px-2 py-1 text-end">Peak</th><th className="px-2 py-1 text-end">Sum</th><th className="px-2 py-1 text-end">Seen</th><th className="px-2 py-1 text-end">Change</th></tr></thead>
              <tbody>{[...pts].reverse().map((p) => (
                <tr key={p.date} onClick={() => onPick(p.date)} className={`cursor-pointer border-t hover:bg-accent ${p.date === selected ? "bg-accent/60" : ""}`}>
                  <td className="whitespace-nowrap px-2 py-1 tabular-nums">{dayText(p.date)}</td><td className="px-2 py-1 text-end tabular-nums">{radianceText(p.mean)}</td><td className="px-2 py-1 text-end tabular-nums">{radianceText(p.median)}</td><td className="px-2 py-1 text-end tabular-nums">{radianceText(p.max)}</td><td className="px-2 py-1 text-end tabular-nums">{radianceText(p.sum)}</td><td className="px-2 py-1 text-end tabular-nums">{p.observed_percent.toFixed(0)}%</td><td className="px-2 py-1 text-end tabular-nums">{changeText(p.change_percent)}</td>
                </tr>))}</tbody></table>
          </div>
        </div>
      )}
    </div>
  );
}

