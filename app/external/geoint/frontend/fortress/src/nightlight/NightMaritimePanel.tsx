/** Maritime: bright lights at sea and what explains them (a platform, a ship reporting by AIS, or nobody), the sea zones and India's seasonal fishing bans. */
import { useEffect, useState } from "react";
import { Anchor, Eraser } from "lucide-react";
import { Button } from "@geoint/ui";
import type { RailPanelProps } from "@app/modules/types";
import { Badge, ErrorNote, Spinner, TableScroll, Tabs, useLoad } from "@app/admin/ui";
import { useMapInstance } from "../borders/useMapInstance";
import { fetchBans, fetchEez, fetchLitVsAis, fetchMaritimeMaskBbox, maritimeMaskUrl, type LitVsAis, type SeaLight } from "./api";
import { PanelShell } from "./PanelShell";
import { clearSeaLights, clearWaterMask, showSeaLights, showWaterMask } from "./layers";
import { setNightDate, setSatellite, useNightState } from "./night-state";
import { dayText, radianceText } from "./logic";

type Tab = "lights" | "zones" | "bans";
type MaskMode = "water" | "both" | "ground";
const CLS: Record<SeaLight["class"], { label: string; tone: "ok" | "bad" | "warn" | "neutral" }> = { platform: { label: "Platform", tone: "warn" }, ais: { label: "Ship reporting", tone: "ok" }, no_ais: { label: "Boat / No AIS", tone: "bad" }, unknown: { label: "AIS not recorded", tone: "neutral" } };

export default function NightMaritimePanel({ mapControllerRef, onClose }: RailPanelProps) {
  const map = useMapInstance(mapControllerRef);
  const n = useNightState();
  const accepted = n.days.filter((d) => d.state === "accepted");
  const curDay = n.days.find((d) => d.date === n.date);
  const [pickedDate, setPickedDate] = useState("");
  const activeDate = pickedDate || (curDay?.state === "accepted" ? n.date : (accepted[0]?.date ?? n.date));
  const day = n.days.find((d) => d.date === activeDate);
  const [tab, setTab] = useState<Tab>("lights");
  const [thr, setThr] = useState(5);
  const [maskMode, setMaskMode] = useState<MaskMode>("water");
  const [showMask, setShowMask] = useState(false);
  const [coastalBufferKm, setCoastalBufferKm] = useState(0);
  const [medianFilter, setMedianFilter] = useState(false);
  const [r, setR] = useState<LitVsAis | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const eez = useLoad(fetchEez, [], 0), bans = useLoad(fetchBans, [], 0);
  useEffect(() => { setR(null); clearSeaLights(); }, [activeDate]);
  useEffect(() => () => { clearSeaLights(); clearWaterMask(); }, []);
  useEffect(() => {
    if (!showMask || !activeDate || day?.state !== "accepted") { clearWaterMask(); return; }
    let live = true;
    fetchMaritimeMaskBbox(activeDate, n.satellite)
      .then((b) => {
        if (!live) return;
        const url = maritimeMaskUrl(activeDate, maskMode, coastalBufferKm, medianFilter, n.satellite);
        showWaterMask(`Land/Water mask (${maskMode})`, url, b.coordinates);
      })
      .catch(() => { if (live) clearWaterMask(); });
    return () => { live = false; };
  }, [showMask, activeDate, day?.state, maskMode, coastalBufferKm, medianFilter, n.satellite]);
  const run = async () => {
    setBusy(true); setError(null);
    try {
      const x = await fetchLitVsAis(activeDate, thr, { maskMode: maskMode === "ground" ? "water" : maskMode === "both" ? "eez" : "water", coastalBufferKm, medianFilter, satellite: n.satellite });
      setR(x);
      showSeaLights(x.candidates);
    } catch (e) { setError(e); setR(null); clearSeaLights(); } finally { setBusy(false); }
  };
  return (
    <PanelShell id="maritime" title="Maritime" icon={<Anchor className="h-[18px] w-[18px]" aria-hidden="true" />} onClose={onClose}
      actions={r ? <Button size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={() => { setR(null); clearSeaLights(); }}><Eraser className="me-1 h-3 w-3" aria-hidden="true" />Clear</Button> : null}>
      <Tabs<Tab> label="Maritime sections" value={tab} onChange={setTab} tabs={[{ id: "lights", label: "Lights at sea" }, { id: "zones", label: "Sea zones" }, { id: "bans", label: "Fishing bans" }]} />
      {tab === "lights" && (
        <div className="space-y-2">
          <p className="text-xs text-muted-foreground">Bright lights inside the sea zones on the chosen night ({activeDate ? dayText(activeDate) : "none"}), and whether a platform or a ship reporting by AIS explains them.</p>
          {accepted.length > 0 && (
            <div className="space-y-1.5">
              <label className="flex items-center justify-between gap-2 text-xs">
                <span className="text-muted-foreground">Analysis night</span>
                <select aria-label="Maritime analysis night" value={activeDate} onChange={(e) => { setPickedDate(e.target.value); setNightDate(e.target.value); }} className="h-7 rounded-md border border-input bg-background px-2 text-xs tabular-nums">
                  {accepted.map((d) => <option key={d.date} value={d.date}>{dayText(d.date)} ({d.valid_cells.toLocaleString("en-US")} cells)</option>)}
                </select>
              </label>
              <div className="flex items-center justify-between gap-2 text-xs">
                <span className="text-muted-foreground">Satellite / Pass</span>
                <div className="inline-flex rounded-md border border-input bg-background p-0.5">
                  {([{ id: "", label: "Best" }, { id: "noaa20", label: "NOAA-20" }, { id: "noaa21", label: "NOAA-21" }] as const).map((opt) => (
                    <button key={opt.id || "best"} type="button" onClick={() => setSatellite(opt.id)} className={`rounded px-2 py-0.5 text-[11px] font-medium transition-colors ${n.satellite === opt.id ? "bg-amber-500/20 text-amber-300" : "text-muted-foreground hover:text-foreground"}`}>{opt.label}</button>
                  ))}
                </div>
              </div>
            </div>
          )}
          <div className="space-y-2 rounded-md border p-2 text-xs">
            <div className="flex items-center justify-between gap-2">
              <span className="font-medium">Ground vs Water mask</span>
              <label className="flex items-center gap-1.5 text-[11px]">
                <input type="checkbox" checked={showMask} onChange={(e) => setShowMask(e.target.checked)} disabled={day?.state !== "accepted"} />
                Show mask on map
              </label>
            </div>
            <div className="flex gap-1" role="group" aria-label="Surface mask mode">
              {([["water", "Water only"], ["both", "Ground + Water"], ["ground", "Ground only"]] as const).map(([m, l]) => (
                <button key={m} type="button" onClick={() => setMaskMode(m)} className={`flex-1 rounded border px-2 py-1 text-[11px] font-medium ${maskMode === m ? "border-primary bg-primary text-primary-foreground" : "bg-background hover:bg-accent"}`}>{l}</button>
              ))}
            </div>
            <label className="flex items-center gap-2 text-[11px]">
              <span className="text-muted-foreground">Coastal buffer</span>
              <input type="range" min={0} max={10} step={1} value={coastalBufferKm} onChange={(e) => setCoastalBufferKm(Number(e.target.value))} className="min-w-0 flex-1 accent-cyan-400" />
              <span className="w-10 text-end tabular-nums">{coastalBufferKm} km</span>
            </label>
            <label className="flex items-center gap-2 text-[11px]">
              <input type="checkbox" checked={medianFilter} onChange={(e) => setMedianFilter(e.target.checked)} />
              <span>Apply 3×3 median filter for boat detection</span>
            </label>
            {n.loadingLayer && <Spinner label={n.loadingLayer} />}
          </div>
          <label className="flex items-center gap-2 text-xs">Brighter than<input type="range" min={1} max={100} value={thr} onChange={(e) => setThr(Number(e.target.value))} className="min-w-0 flex-1 accent-[hsl(var(--primary))]" aria-label="Brightness threshold" /><span className="w-20 tabular-nums">{thr} nW/cm²/sr</span></label>
          <Button size="sm" onClick={() => void run()} disabled={busy || day?.state !== "accepted"}>{busy ? "Detecting boats…" : "Detect boats & lights in water"}</Button>
          {day?.state === "no_light" && <p className="text-xs text-muted-foreground">No accepted light this night.</p>}
          <ErrorNote error={error} />
          {busy && <Spinner label="Reading the Indian Ocean (the first time takes a little while)…" />}
          {r && (
            <>
              <div className="grid grid-cols-2 gap-2 text-center text-xs">{(Object.keys(CLS) as SeaLight["class"][]).map((k) => <div key={k} className="rounded-md border p-2"><p className="text-muted-foreground">{CLS[k].label}</p><p className="text-base font-semibold tabular-nums">{r.counts[k]}</p></div>)}</div>
              <p className="text-xs text-muted-foreground">{r.total} bright lights at sea · {r.ais_recorded ? `${r.ais_reports} AIS reports from ${r.ais_vessels} ships recorded that day` : "no AIS was recorded that day, so nobody can be said to be missing"}.</p>
              <TableScroll><table className="w-full text-xs"><thead><tr><th className="px-2 py-1 text-start">Light</th><th className="px-2 py-1 text-end">nW</th><th className="px-2 py-1 text-end">SNR</th><th className="px-2 py-1 text-start">Class / Hint</th></tr></thead>
                <tbody>{r.candidates.slice(0, 60).map((c, i) => <tr key={i} className="cursor-pointer border-t hover:bg-accent" onClick={() => map?.flyTo({ center: [c.lon, c.lat], zoom: Math.max(map.getZoom(), 8), duration: 700 })}><td className="px-2 py-1 tabular-nums">{c.lat.toFixed(2)}, {c.lon.toFixed(2)}</td><td className="px-2 py-1 text-end tabular-nums">{radianceText(c.radiance)}</td><td className="px-2 py-1 text-end tabular-nums text-muted-foreground">{c.snr ?? "-"}</td><td className="px-2 py-1"><Badge tone={CLS[c.class].tone} icon={false}>{c.vessel_hint ?? CLS[c.class].label}</Badge></td></tr>)}</tbody></table></TableScroll>
              <p className="text-[11px] text-muted-foreground">{r.caveat} The points are in the Layers list under Maritime.</p>
            </>)}
        </div>)}
      {tab === "zones" && (
        <div className="space-y-2">
          <ErrorNote error={eez.error} />{eez.loading && !eez.data && <Spinner />}
          {eez.data && <><p className="text-xs text-muted-foreground">{eez.data.count} sea zones · {eez.data.total_marine_area_km2.toLocaleString("en-US")} km² in all · India's {eez.data.india_eez_total_km2.toLocaleString("en-US")} km². Switch the outlines on under Layers › Reference › Sea zones.</p>
            <TableScroll><table className="w-full text-xs"><thead><tr><th className="px-2 py-1 text-start">Zone</th><th className="px-2 py-1 text-start">Sea</th><th className="px-2 py-1 text-end">km²</th></tr></thead><tbody>{eez.data.eezs.map((z) => <tr key={z.name} className="border-t"><td className="px-2 py-1 font-medium">{z.name}</td><td className="px-2 py-1 text-muted-foreground">{z.region}</td><td className="px-2 py-1 text-end tabular-nums">{z.area_km2.toLocaleString("en-US")}</td></tr>)}</tbody></table></TableScroll></>}
        </div>)}
      {tab === "bans" && (
        <div className="space-y-2">
          <ErrorNote error={bans.error} />{bans.loading && !bans.data && <Spinner />}
          {bans.data && (["east_coast", "west_coast"] as const).map((k) => { const b = bans.data![k]; return (
            <div key={k} className="space-y-1 rounded-md border p-2 text-xs"><div className="flex items-center gap-2"><p className="font-medium">{k === "east_coast" ? "East coast" : "West coast"}</p><Badge tone={b.status === "ACTIVE" ? "bad" : "neutral"} icon={false}>{b.status === "ACTIVE" ? "Ban active" : "No ban now"}</Badge></div>
              <p>{b.period}</p><p className="text-muted-foreground">{b.states.join(", ")}</p><p className="text-muted-foreground">{b.objective}. Mechanised trawling: {b.mechanized_trawling.toLowerCase()}. Traditional fishing: {b.traditional_artisanal.toLowerCase()}.</p></div>); })}
        </div>)}
    </PanelShell>
  );
}
