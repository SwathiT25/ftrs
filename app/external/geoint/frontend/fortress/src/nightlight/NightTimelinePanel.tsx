/**
 * Mosaic Timeline of the night-light workspace, laid out like the satellite Mosaic Timeline panel: a status line, then two tabs.
 *   Regions : the night-light regions (the 20 JPSS regions and any area drawn); a click goes there and outlines it, with details below.
 *   Dates   : the nights, each with the passes (satellite and the time it was delivered) it is made of; a click chooses the night or pass.
 * Includes the validity card, manual light-correction sliders (minRad, maxRad, gamma), and JPSS quality filters.
 */
import { useMemo, useState } from "react";
import { CalendarDays, ChevronLeft, ChevronRight, MapPin, RotateCcw, Search, SlidersHorizontal, X } from "lucide-react";
import type { RailPanelProps } from "@app/modules/types";
import { ErrorNote, Spinner, Tabs, useLoad } from "@app/admin/ui";
import { useMapInstance } from "../borders/useMapInstance";
import { fetchNightStats, fetchRegions } from "./api";
import { polygonBounds, setHighlight } from "./highlight";
import { PanelShell } from "./PanelShell";
import {
  resetDisplayControls,
  setCloudMask,
  setDisplayRange,
  setGamma,
  setMedianFilter,
  setMoonFilter,
  setNightDate,
  setPassFolder,
  setPctStretch,
  setSatellite,
  setSzaFilter,
  setVzaFilter,
  useNightState,
  type SatelliteChoice,
} from "./night-state";
import { dayText, filterRegions, radianceText, registeredText, satLabel, timeline } from "./logic";

type View = "regions" | "dates";
const VIEWS: { id: View; label: string }[] = [{ id: "regions", label: "Regions" }, { id: "dates", label: "Dates" }];
const SATS: { id: SatelliteChoice; label: string }[] = [{ id: "", label: "All passes" }, { id: "noaa20", label: "NOAA-20" }, { id: "noaa21", label: "NOAA-21" }];
const hhmm = (iso: string | null | undefined): string => registeredText(iso).slice(9);

export default function NightTimelinePanel({ mapControllerRef, onClose }: RailPanelProps) {
  const n = useNightState();
  const map = useMapInstance(mapControllerRef);
  const [view, setView] = useState<View>("regions");
  const [q, setQ] = useState("");
  const [picked, setPicked] = useState<number | null>(null);
  const [passIdx, setPassIdx] = useState<Record<string, number>>({});
  const regions = useLoad(fetchRegions, [], 0);
  const shown = useMemo(() => filterRegions(regions.data ?? [], q), [regions.data, q]);
  const pickedRegion = useMemo(() => (regions.data ?? []).find((r) => r.region_id === picked) ?? null, [regions.data, picked]);
  const t = useMemo(() => timeline(n.days), [n.days]);
  const latest = t[t.length - 1];
  const withLight = t.filter((d) => d.state === "accepted").length;
  const activeDay = n.days.find((d) => d.date === n.date);

  const passStats = useLoad(
    () =>
      n.date && (activeDay?.state === "accepted" || n.passFolder)
        ? fetchNightStats(n.date, n.satellite, n.lowMax, n.avgMax, n.medianFilter, n.minNeighbors, {
            passFolder: n.passFolder || undefined,
            cloudMask: n.cloudMask,
            moonFilter: n.moonFilter,
            szaFilter: n.szaFilter,
            vzaFilter: n.vzaFilter,
          })
        : Promise.resolve(null),
    [n.date, n.satellite, n.passFolder, n.lowMax, n.avgMax, n.medianFilter, n.minNeighbors, n.cloudMask, n.moonFilter, n.szaFilter, n.vzaFilter, activeDay?.state],
    0,
  );

  const validCells = passStats.data?.accepted_cells ?? activeDay?.valid_cells ?? 0;
  const meanRad = passStats.data?.mean ?? activeDay?.mean_radiance ?? null;
  const isValid = Boolean(n.date && (validCells > 0 || activeDay?.state === "accepted"));
  const activePassLabel = n.passFolder
    ? activeDay?.orbital_passes?.find((o) => o.folder === n.passFolder)
    : null;

  return (
    <PanelShell id="timeline" title="Mosaic Timeline" icon={<CalendarDays className="h-[18px] w-[18px]" aria-hidden="true" />} onClose={onClose}>
      <ErrorNote error={n.error} />
      <p className="px-1 text-xs leading-relaxed text-muted-foreground" role="status">
        {n.loading && !t.length ? "Loading the nights…" : t.length ? `${t.length} night${t.length === 1 ? "" : "s"} · ${withLight} with light${latest ? ` · latest ${dayText(latest.date)}` : ""}` : "No night is registered yet."}
      </p>
      <div className="flex items-center gap-1 text-xs" role="group" aria-label="Satellite filter">
        {SATS.map((s) => (
          <button key={s.id || "all"} type="button" aria-pressed={n.satellite === s.id && !n.passFolder} onClick={() => setSatellite(s.id)}
            className={`flex-1 rounded-md border px-2 py-1 text-xs font-medium transition-colors ${n.satellite === s.id && !n.passFolder ? "border-primary bg-primary text-primary-foreground" : "bg-background hover:bg-accent"}`}>
            {s.label}
          </button>
        ))}
      </div>

      {/* Validity card + manual light correction sliders + JPSS filters */}
      {n.date && (
        <div className="flex flex-col gap-2 rounded-lg border border-border bg-card p-3 text-xs shadow-sm">
          <div className="flex items-center justify-between gap-2">
            <div className="min-w-0">
              <p className="truncate font-medium tabular-nums">
                {dayText(n.date)} · {activePassLabel ? `${satLabel(activePassLabel.satellite)} ${activePassLabel.ist_time}` : n.satellite ? satLabel(n.satellite) : "All passes"}
              </p>
              <p className="text-[11px] tabular-nums text-muted-foreground">
                {validCells.toLocaleString("en-US")} valid cells · mean {radianceText(meanRad)} nW
              </p>
            </div>
            <span className={`shrink-0 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${isValid ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-400" : "border-amber-500/40 bg-amber-500/15 text-amber-300"}`}>
              {isValid ? "Valid" : "No light"}
            </span>
          </div>

          <div className="space-y-2 border-t border-border/60 pt-2">
            <div className="flex items-center justify-between">
              <span className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                <SlidersHorizontal className="h-3 w-3" aria-hidden="true" />
                Manual light correction
              </span>
              <button type="button" onClick={resetDisplayControls} className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] text-muted-foreground hover:bg-accent hover:text-foreground" title="Reset sliders & filters">
                <RotateCcw className="h-2.5 w-2.5" aria-hidden="true" />
                Reset
              </button>
            </div>
            <label className="block space-y-0.5 text-[11px]">
              <span className="flex justify-between text-muted-foreground"><span>Dimmest drawn</span><span className="tabular-nums text-foreground">{n.minRad.toFixed(1)} nW</span></span>
              <input type="range" min={0.2} max={20} step={0.1} value={n.minRad} disabled={n.pctStretch} onChange={(e) => setDisplayRange(Number(e.target.value), n.maxRad)} className="w-full accent-amber-400 disabled:opacity-40" />
            </label>
            <label className="block space-y-0.5 text-[11px]">
              <span className="flex justify-between text-muted-foreground"><span>Brightest core</span><span className="tabular-nums text-foreground">{n.maxRad.toFixed(0)} nW</span></span>
              <input type="range" min={10} max={500} step={5} value={n.maxRad} disabled={n.pctStretch} onChange={(e) => setDisplayRange(n.minRad, Number(e.target.value))} className="w-full accent-amber-400 disabled:opacity-40" />
            </label>
            <label className="block space-y-0.5 text-[11px]">
              <span className="flex justify-between text-muted-foreground"><span>Gamma</span><span className="tabular-nums text-foreground">{n.gamma.toFixed(1)}</span></span>
              <input type="range" min={0.5} max={3.0} step={0.1} value={n.gamma} onChange={(e) => setGamma(Number(e.target.value))} className="w-full accent-amber-400" />
            </label>
          </div>

          <div className="grid grid-cols-2 gap-x-2 gap-y-1 border-t border-border/60 pt-2 text-[11px]">
            <label className="flex cursor-pointer items-center gap-1.5">
              <input type="checkbox" checked={n.medianFilter} onChange={(e) => setMedianFilter(e.target.checked)} />
              <span>3×3 median filter</span>
            </label>
            <label className="flex cursor-pointer items-center gap-1.5">
              <input type="checkbox" checked={n.pctStretch} onChange={(e) => setPctStretch(e.target.checked)} />
              <span>2%–99.5% stretch</span>
            </label>
            <label className="flex cursor-pointer items-center gap-1.5" title="Applies to orbital pass granules with *_cloud.nc">
              <input type="checkbox" checked={n.cloudMask} onChange={(e) => setCloudMask(e.target.checked)} />
              <span>Cloud mask</span>
            </label>
            <label className="flex cursor-pointer items-center gap-1.5" title="Reject lunar illumination > 8% when moon above horizon">
              <input type="checkbox" checked={n.moonFilter} onChange={(e) => setMoonFilter(e.target.checked)} />
              <span>Moon filter (&lt;8%)</span>
            </label>
            <label className="flex cursor-pointer items-center gap-1.5" title="Keep astronomical night pixels (SZA ≥ 108°)">
              <input type="checkbox" checked={n.szaFilter} onChange={(e) => setSzaFilter(e.target.checked)} />
              <span>SZA night (≥108°)</span>
            </label>
            <label className="flex cursor-pointer items-center gap-1.5" title="Reject swath edge angles (|VZA| > 60°)">
              <input type="checkbox" checked={n.vzaFilter} onChange={(e) => setVzaFilter(e.target.checked)} />
              <span>View angle (≤60°)</span>
            </label>
          </div>
        </div>
      )}

      <Tabs<View> label="Timeline lists" value={view} onChange={setView} tabs={VIEWS} />

      {view === "regions" && (
        <div className="flex flex-col gap-3 rounded-lg border border-border bg-card p-4 shadow-sm">
          <span className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">Regions · click one to go there</span>
          <div className="flex items-center gap-2 rounded-md border border-input bg-background px-3 py-2 focus-within:ring-1 focus-within:ring-ring">
            <Search className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
            <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search regions…" aria-label="Search regions" className="min-w-0 flex-1 bg-transparent text-xs outline-none placeholder:text-muted-foreground" />
            {q && <button type="button" aria-label="Clear search" onClick={() => setQ("")} className="text-muted-foreground hover:text-foreground"><X className="h-3.5 w-3.5" /></button>}
          </div>
          <ErrorNote error={regions.error} />
          {regions.loading && !regions.data && <Spinner />}
          <ul className="flex max-h-[24rem] flex-col gap-0.5 overflow-y-auto rounded-md border border-border bg-background p-1" aria-label="Regions">
            {shown.map((r) => (
              <li key={r.region_id}>
                <button type="button" aria-current={picked === r.region_id ? "true" : undefined}
                  onClick={() => { setPicked(r.region_id); setHighlight(r.geometry); map?.fitBounds(polygonBounds(r.geometry), { padding: 80, duration: 800, maxZoom: 11 }); }}
                  className={`flex w-full cursor-pointer items-center justify-between gap-2 rounded-md px-3 py-2 text-start text-xs transition-colors hover:bg-accent hover:text-accent-foreground ${picked === r.region_id ? "bg-accent font-medium text-accent-foreground" : ""}`}>
                  <span className="flex min-w-0 items-center gap-2"><MapPin className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden="true" /><span className="truncate">{r.name}</span></span>
                  <span className="shrink-0 text-[11px] tabular-nums text-muted-foreground">{r.latest ? `${radianceText(r.latest.mean)} nW` : r.kind === "drawn" ? "drawn" : ""}</span>
                </button>
              </li>))}
            {regions.data && shown.length === 0 && <li className="p-3 text-center text-xs text-muted-foreground">{q ? "No region matches." : "There are no regions yet."}</li>}
          </ul>

          {/* Region detail card below the list */}
          {pickedRegion && (
            <div className="space-y-1.5 rounded-md border border-border bg-background p-3 text-xs">
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold">{pickedRegion.name}</span>
                <span className="rounded border px-1.5 py-0.5 text-[10px] uppercase text-muted-foreground">{pickedRegion.kind}</span>
              </div>
              <div className="grid grid-cols-2 gap-2 text-[11px] text-muted-foreground">
                <div>Latest mean: <span className="font-medium text-foreground tabular-nums">{pickedRegion.latest ? `${radianceText(pickedRegion.latest.mean)} nW` : "—"}</span></div>
                <div>Observed: <span className="font-medium text-foreground tabular-nums">{pickedRegion.latest ? `${pickedRegion.latest.observed_percent.toFixed(1)}%` : "—"}</span></div>
                <div>Center: <span className="font-medium text-foreground tabular-nums">{pickedRegion.lat.toFixed(2)}°, {pickedRegion.lon.toFixed(2)}°</span></div>
                <div>Latest date: <span className="font-medium text-foreground tabular-nums">{pickedRegion.latest ? dayText(pickedRegion.latest.date) : "—"}</span></div>
              </div>
            </div>
          )}
        </div>)}

      {view === "dates" && (
        <div className="flex flex-col gap-3 rounded-lg border border-border bg-card p-4 shadow-sm">
          <span className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">Dates · each night and when its passes arrived</span>
          {n.loading && !t.length && <Spinner />}
          <ul className="flex max-h-[32rem] flex-col gap-1.5 overflow-y-auto" aria-label="Nights">
            {[...t].reverse().map((d) => (
              <li key={d.date} className={`rounded-md border ${d.date === n.date ? "border-primary/60 bg-accent/50" : "border-border bg-background"}`}>
                <button type="button" onClick={() => setNightDate(d.date)} aria-current={d.date === n.date ? "date" : undefined} className="flex w-full cursor-pointer items-center justify-between gap-2 px-3 py-2 text-start text-xs">
                  <span className="flex items-center gap-2 font-medium tabular-nums"><span className={`h-2 w-2 shrink-0 rounded-full ${d.state === "no_light" ? "border border-muted-foreground" : "bg-amber-500"}`} />{dayText(d.date)}</span>
                  <span className="text-muted-foreground">{d.state === "no_light" ? "no accepted light" : `${d.valid_cells.toLocaleString("en-US")} cells · ${radianceText(d.mean_radiance)} nW`}</span>
                </button>
                {((d.passes ?? []).length > 0 || (d.orbital_passes ?? []).length > 0) && (() => {
                  const ps = d.passes ?? [];
                  const op = d.orbital_passes ?? [];
                  const idx = Math.min(passIdx[d.date] ?? 0, Math.max(0, ps.length - 1));
                  const curP = ps[idx];
                  return (
                    <div className="border-t border-border/60 px-3 py-1.5 text-[11px] text-muted-foreground">
                      {curP && (
                        <div className="mb-1 flex items-center justify-between gap-1">
                          <span>Pass {idx + 1} of {ps.length} · {satLabel(curP.satellite)} ({hhmm(curP.registered_at) || "-"})</span>
                          <div className="flex items-center gap-1">
                            <button type="button" aria-label="Previous pass" disabled={idx <= 0} onClick={() => { const nextP = ps[Math.max(0, idx - 1)]; setNightDate(d.date); setSatellite((nextP?.satellite as SatelliteChoice) || ""); setPassIdx((m) => ({ ...m, [d.date]: Math.max(0, idx - 1) })); }} className="rounded border p-0.5 disabled:opacity-40 hover:bg-accent"><ChevronLeft className="h-3 w-3" /></button>
                            <button type="button" aria-label="Next pass" disabled={idx >= ps.length - 1} onClick={() => { const nextP = ps[Math.min(ps.length - 1, idx + 1)]; setNightDate(d.date); setSatellite((nextP?.satellite as SatelliteChoice) || ""); setPassIdx((m) => ({ ...m, [d.date]: Math.min(ps.length - 1, idx + 1) })); }} className="rounded border p-0.5 disabled:opacity-40 hover:bg-accent"><ChevronRight className="h-3 w-3" /></button>
                          </div>
                        </div>
                      )}
                      {ps.length > 0 && (
                        <ul>
                          {ps.map((p, i) => (
                            <li key={p.satellite}>
                              <button type="button" onClick={() => { setNightDate(d.date); setSatellite((p.satellite as SatelliteChoice) || ""); setPassIdx((m) => ({ ...m, [d.date]: i })); }} className={`flex w-full items-center justify-between gap-2 rounded px-1.5 py-0.5 text-start ${i === idx && !n.passFolder && (!n.satellite || n.satellite === p.satellite) ? "bg-accent font-medium text-accent-foreground" : "hover:bg-accent/50"}`}>
                                <span>{satLabel(p.satellite)}</span>
                                <span className="tabular-nums">{hhmm(p.registered_at) || "-"} · {p.valid_cells.toLocaleString("en-US")} cells · {radianceText(p.mean_radiance)} nW</span>
                              </button>
                            </li>))}
                        </ul>
                      )}
                      {op.length > 0 && (
                        <div className="mt-1.5 flex flex-wrap gap-1 border-t border-border/40 pt-1">
                          {op.map((o) => (
                            <button key={o.folder} type="button" title={`${satLabel(o.satellite)} · ${o.folder}`}
                              onClick={() => { setNightDate(d.date); setPassFolder(o.folder); }}
                              className={`rounded border px-1.5 py-0.5 text-[10px] tabular-nums ${n.date === d.date && n.passFolder === o.folder ? "border-primary bg-primary/15 text-foreground font-medium" : "hover:bg-accent"}`}>
                              {satLabel(o.satellite).replace("NOAA-", "N")} · {o.ist_time}
                            </button>
                          ))}
                        </div>
                      )}
                    </div>
                  );
                })()}
              </li>))}
          </ul>
        </div>)}
    </PanelShell>
  );
}
