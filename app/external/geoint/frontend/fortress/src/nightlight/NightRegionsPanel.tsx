/** Regions (AOI analysis of JPSS): the monitored regions and custom areas managed in Administration. Open one for its light history; watch it so a drop or a surge raises an alert. */
import { useEffect, useMemo, useRef, useState } from "react";
import { Crosshair, ExternalLink, MapPinned } from "lucide-react";
import { Button, Input } from "@geoint/ui";
import type { RailPanelProps } from "@app/modules/types";
import { Badge, ErrorNote, Spinner, useAction, useLoad } from "@app/admin/ui";
import { useCan } from "@app/access/SessionContext";
import { useMapInstance } from "../borders/useMapInstance";
import { fetchRegions, patchRegion, type RegionRow } from "./api";
import { PanelShell } from "./PanelShell";
import { PlaceDetail } from "./PlaceHistory";
import { polygonBounds, setHighlight } from "./highlight";
import { useNightState } from "./night-state";
import { filterRegions, fromHash, radianceText } from "./logic";
import { whereText } from "./regions-logic";

export default function NightRegionsPanel({ mapControllerRef, onClose }: RailPanelProps) {
  const map = useMapInstance(mapControllerRef);
  const n = useNightState();
  const canWatch = useCan("fortress_sicd.nightlight.manage");
  const act = useAction();
  const regions = useLoad(fetchRegions, [], 60_000);
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<number | null>(() => fromHash(window.location.hash).region);
  const shown = useMemo(() => filterRegions(regions.data ?? [], q), [regions.data, q]);
  const current = (regions.data ?? []).find((r) => r.region_id === open) ?? null;
  const fly = (r: RegionRow) => { setHighlight(r.geometry); map?.fitBounds(polygonBounds(r.geometry), { padding: 80, duration: 800, maxZoom: 11 }); };
  const autoFlew = useRef<number | null>(null);
  useEffect(() => {
    if (current && map && autoFlew.current !== current.region_id) {
      autoFlew.current = current.region_id;
      setHighlight(current.geometry);
      map.fitBounds(polygonBounds(current.geometry), { padding: 80, duration: 800, maxZoom: 11 });
    }
  }, [current, map]);
  const reload = () => regions.reload();
  const watch = async (r: RegionRow) => { const x = await act.run(() => patchRegion(r.region_id, { watched: !r.watched })); if (x.ok) reload(); };

  return (
    <PanelShell id="regions" title="Regions" icon={<MapPinned className="h-[18px] w-[18px]" aria-hidden="true" />} onClose={onClose}
      actions={canWatch ? (
        <Button size="sm" variant="outline" className="h-7 px-2 text-xs" onClick={() => window.location.assign("/admin/nl-regions")}>
          <ExternalLink className="me-1 h-3 w-3" aria-hidden="true" />Manage in Admin
        </Button>
      ) : undefined}>
      <ErrorNote error={regions.error ?? act.error} />
      {current ? <PlaceDetail place={current} selected={n.date} onBack={() => { setOpen(null); setHighlight(null); }} onPick={(d) => { void import("./night-state").then((m) => m.setNightDate(d)); }} /> : (
        <div className="space-y-2">
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search regions…" aria-label="Search regions" className="h-8 text-xs" />
          {regions.loading && !regions.data && <Spinner />}
          {regions.data && shown.length === 0 && <p className="text-xs text-muted-foreground">No region matches.</p>}
          <ul className="divide-y rounded-md border">
            {shown.map((r) => (
              <li key={r.region_id} className="flex items-center gap-2 px-2 py-1.5 text-xs">
                <button type="button" className="min-w-0 flex-1 text-start" onClick={() => { setOpen(r.region_id); fly(r); }}>
                  <span className="flex items-center gap-1.5"><span className="truncate font-medium">{r.name}</span>{r.kind === "drawn" && <Badge tone="info" icon={false}>drawn</Badge>}</span>
                  <span className="block truncate text-[11px] text-muted-foreground">{whereText(r)}</span>
                  <span className="text-muted-foreground">{r.latest ? `${r.latest.date} · mean ${radianceText(r.latest.mean)} · seen ${r.latest.observed_percent.toFixed(0)}%` : "not measured yet"}</span>
                </button>
                <Button size="icon" variant="ghost" className="h-6 w-6" title="Zoom the map to this region" aria-label={`Zoom to ${r.name}`} onClick={() => fly(r)}><Crosshair className="h-3.5 w-3.5" /></Button>
                {canWatch
                  ? <button type="button" role="switch" aria-checked={r.watched} aria-label={`Watch the light in ${r.name}`} disabled={act.busy} onClick={() => void watch(r)} className={`rounded-full border px-2.5 py-0.5 ${r.watched ? "border-primary bg-primary text-primary-foreground" : "hover:bg-accent"}`}>{r.watched ? "Watching" : "Off"}</button>
                  : <Badge tone={r.watched ? "ok" : "neutral"} icon={false}>{r.watched ? "Watching" : "Off"}</Badge>}
              </li>))}
          </ul>
          <p className="text-[11px] text-muted-foreground">To add, edit, or delete regions, go to Administration → Places &amp; regions → Regions. Watched regions are compared with their recent normal every night.</p>
        </div>)}
    </PanelShell>
  );
}
