/** Outages and surges found in the watched regions: Spike-Radar telemetry, level filters, and Focus Map. */
import { useMemo, useState } from "react";
import { Check, LayoutDashboard, Radar, X, Zap } from "lucide-react";
import { Button } from "@geoint/ui";
import type { RailPanelProps } from "@app/modules/types";
import { Badge, ErrorNote, Spinner, useAction, useLoad } from "@app/admin/ui";
import { useCan } from "@app/access/SessionContext";
import { useMapInstance } from "../borders/useMapInstance";
import { fetchChangeHub, fetchRegions, submitEventFeedback, type HubAlertRow, type ThreatLevel } from "./api";
import { LEVEL_META, RADAR_META, THREAT_LEVELS } from "./dashboard-logic";
import { polygonBounds, setHighlight } from "./highlight";
import { PanelShell } from "./PanelShell";
import { setNightDate } from "./night-state";
import { changeText, dayText, radianceText } from "./logic";

export default function NightEventsPanel({ mapControllerRef, onClose }: RailPanelProps) {
  const map = useMapInstance(mapControllerRef);
  const canManage = useCan("fortress_sicd.nightlight.manage");
  const act = useAction();
  const [level, setLevel] = useState<ThreatLevel | "">("");
  const hub = useLoad(() => fetchChangeHub({ includeResolved: false, level, days: 180 }), [level], 60_000);
  const regions = useLoad(fetchRegions, [], 60_000);
  const regionMap = useMemo(() => new Map((regions.data ?? []).map((r) => [r.region_id, r])), [regions.data]);

  const mark = async (e: HubAlertRow, verdict: "confirmed" | "rejected") => {
    const r = await act.run(() => submitEventFeedback(e.event_id, { label: verdict, reason: verdict === "confirmed" ? (e.rule === "outage" ? "true_outage" : "true_surge") : "other" }));
    if (r.ok) hub.reload();
  };

  const focusAlert = (e: HubAlertRow) => {
    setNightDate(e.date);
    const reg = regionMap.get(e.region_id);
    if (reg && map) {
      setHighlight(reg.geometry);
      map.fitBounds(polygonBounds(reg.geometry), { padding: 80, duration: 800, maxZoom: 11 });
    }
  };

  const radar = hub.data?.spike_radar;
  const radarMeta = radar ? RADAR_META[radar.status] : null;
  const list = hub.data?.active_alerts ?? [];

  return (
    <PanelShell
      id="events"
      title="Outages & surges"
      icon={<Zap className="h-[18px] w-[18px]" aria-hidden="true" />}
      badge={radar?.counts.active ? <Badge tone="warn" icon={false}>{radar.counts.active}</Badge> : null}
      actions={
        <Button size="sm" variant="outline" className="h-7 px-2 text-xs" onClick={() => window.location.assign("/admin/nl-dashboard")}>
          <LayoutDashboard className="me-1 h-3 w-3" aria-hidden="true" />Intelligence Hub
        </Button>
      }
      onClose={onClose}
    >
      {radar && radarMeta && (
        <div className="space-y-1.5 rounded-lg border border-border bg-muted/25 p-2 text-xs">
          <div className="flex items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 font-medium"><Radar className="h-3.5 w-3.5 text-primary" aria-hidden="true" />Spike-Radar</span>
            <Badge tone={radarMeta.tone} icon={false}>{radarMeta.label}</Badge>
          </div>
          <div className="grid grid-cols-4 gap-1 text-center text-[10px]">
            <div className="rounded border bg-background/70 px-1 py-1"><p className="text-muted-foreground">Active</p><p className="font-semibold tabular-nums">{radar.counts.active}</p></div>
            <div className="rounded border bg-background/70 px-1 py-1"><p className="text-muted-foreground">Moderate</p><p className="font-semibold tabular-nums text-amber-500">{radar.counts.moderate}</p></div>
            <div className="rounded border bg-background/70 px-1 py-1"><p className="text-muted-foreground">Critical</p><p className="font-semibold tabular-nums text-red-500">{radar.counts.critical_surge}</p></div>
            <div className="rounded border bg-background/70 px-1 py-1"><p className="text-muted-foreground">Blackout</p><p className="font-semibold tabular-nums text-purple-500">{radar.counts.blackout}</p></div>
          </div>
        </div>
      )}

      <div className="flex flex-wrap gap-1 text-[11px]" role="group" aria-label="Threat level">
        <button type="button" aria-pressed={level === ""} onClick={() => setLevel("")} className={`rounded-full border px-2 py-0.5 ${level === "" ? "bg-primary text-primary-foreground" : "hover:bg-accent"}`}>All</button>
        {THREAT_LEVELS.map((lvl) => (
          <button key={lvl} type="button" aria-pressed={level === lvl} onClick={() => setLevel(level === lvl ? "" : lvl)}
            className={`rounded-full border px-2 py-0.5 ${level === lvl ? "bg-primary text-primary-foreground" : "hover:bg-accent"}`}>{lvl}</button>
        ))}
      </div>

      <ErrorNote error={act.error ?? hub.error} />
      {hub.loading && !hub.data && <Spinner />}
      {hub.data && list.length === 0 && <p className="text-xs text-muted-foreground">Nothing found. Watch a region (Regions panel) and give it a few nights: a change is judged against the region's own recent normal.</p>}
      <ul className="divide-y rounded-md border">
        {list.map((e) => {
          const meta = LEVEL_META[e.level];
          const fb = e.feedback;
          return (
            <li key={e.event_id} className="flex items-start gap-1 px-2 py-1.5 hover:bg-accent">
              <button type="button" onClick={() => focusAlert(e)} className="flex min-w-0 flex-1 flex-col gap-0.5 text-start text-xs">
                <span className="flex items-center gap-1.5">
                  <span className="h-2 w-2 shrink-0 rounded-full" style={{ background: meta.color }} aria-hidden="true" />
                  <span className="font-semibold" style={{ color: meta.color }}>{e.level}</span>
                  <span className="min-w-0 flex-1 truncate font-medium">{e.region}</span>
                  {fb && <Badge tone={fb.label === "confirmed" ? "ok" : "bad"} icon={false}>{fb.label === "confirmed" ? "Confirmed" : "False"}</Badge>}
                  <span className="tabular-nums">{changeText(e.change_percent)}</span>
                </span>
                <span className="text-muted-foreground">{dayText(e.date)} · peak {radianceText(e.observed_peak_nw)} vs {radianceText(e.normal_baseline_nw)} nW · seen {e.observed_percent?.toFixed(0) ?? "-"}%</span>
              </button>
              {canManage && (
                <div className="flex shrink-0 items-center gap-0.5 pt-0.5">
                  <button type="button" title="Confirm anomaly" aria-label={`Confirm ${e.region}`} disabled={act.busy || fb?.label === "confirmed"} onClick={() => void mark(e, "confirmed")} className="rounded p-1 text-emerald-600 hover:bg-background disabled:opacity-40 dark:text-emerald-400"><Check className="h-3.5 w-3.5" /></button>
                  <button type="button" title="Reject as false alarm" aria-label={`Reject ${e.region}`} disabled={act.busy || fb?.label === "rejected"} onClick={() => void mark(e, "rejected")} className="rounded p-1 text-red-600 hover:bg-background disabled:opacity-40 dark:text-red-400"><X className="h-3.5 w-3.5" /></button>
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </PanelShell>
  );
}
