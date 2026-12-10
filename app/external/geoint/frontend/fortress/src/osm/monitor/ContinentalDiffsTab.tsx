import { useEffect, useMemo, useState } from "react";
import { Button } from "@geoint/ui";
import { Code2, Crosshair, History, List, Shield } from "lucide-react";
import { Badge, EmptyState, ErrorNote, Spinner, useLoad } from "@app/admin/ui";
import type { Target } from "./api";
import { fetchTileSyncChanges, fetchTileSyncSequences, type TileSyncFeature } from "./tilesyncApi";
import { actionTone, CONTINENT_REGIONS } from "./tilesyncLogic";
import { borderCodeOf, isBorderRegion } from "../osm";

type ActionFilter = "all" | "created" | "modified" | "deleted";

/**
 * Map-native continental OSM diff explorer inside OsmDrawer (`osm_liveserver_nas` changes JSONs).
 * Replaces standalone `map_viewer.html` by plotting selected features on GeoInt's main MapLibre canvas
 * and linking directly into ObjectDetail for full history/XML inspection.
 */
export default function ContinentalDiffsTab({
  activeRegion,
  selectedKey,
  onFocusFeature,
  onOpenObject,
}: {
  activeRegion: string;
  selectedKey: string | null;
  onFocusFeature: (f: TileSyncFeature) => void;
  onOpenObject: (t: Target) => void;
}) {
  const [continent, setContinent] = useState("asia");
  const [seqFile, setSeqFile] = useState("");
  const [action, setAction] = useState<ActionFilter>("all");
  const [watchedOnly, setWatchedOnly] = useState(false);
  const [viewMode, setViewMode] = useState<"list" | "json">("list");

  const borderParam = useMemo(() => (isBorderRegion(activeRegion) ? borderCodeOf(activeRegion) : ""), [activeRegion]);

  useEffect(() => {
    setSeqFile("");
  }, [continent]);

  const seqs = useLoad(() => fetchTileSyncSequences(continent), [continent], 120_000);
  const changes = useLoad(() => fetchTileSyncChanges(continent, seqFile, borderParam), [continent, seqFile, borderParam], 120_000);

  const payload = changes.data;
  const rows = useMemo(() => {
    const list = payload?.changed_features ?? [];
    return list.filter((f) => {
      if (action !== "all" && f.action !== action) return false;
      if (watchedOnly && !f.in_watched_area) return false;
      return true;
    });
  }, [payload, action, watchedOnly]);

  const cats = payload?.categories;

  return (
    <div className="space-y-3 p-3">
      <div className="flex flex-wrap items-center gap-2 rounded-lg border bg-muted/20 px-3 py-2 text-xs">
        <label className="flex items-center gap-1.5">
          <span className="font-medium text-muted-foreground">Continent</span>
          <select aria-label="Continent" value={continent} onChange={(e) => setContinent(e.target.value)} className="h-8 rounded-md border bg-background px-2 text-xs">
            {CONTINENT_REGIONS.map((r) => <option key={r.id} value={r.id}>{r.label}</option>)}
          </select>
        </label>
        <label className="flex items-center gap-1.5">
          <span className="font-medium text-muted-foreground">Snapshot</span>
          <select aria-label="Diff sequence" value={seqFile} onChange={(e) => setSeqFile(e.target.value)} className="h-8 max-w-[14rem] rounded-md border bg-background px-2 text-xs">
            <option value="">Latest</option>
            {(seqs.data?.sequences ?? []).map((s) => (
              <option key={s.filename} value={s.filename}>{s.label}</option>
            ))}
          </select>
        </label>
        <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Filter by change action">
          {(["all", "created", "modified", "deleted"] as const).map((a) => (
            <button
              key={a}
              type="button"
              onClick={() => setAction(a)}
              className={`rounded-md border px-2 py-1 text-xs capitalize transition-colors ${action === a ? "border-primary bg-primary/15 font-medium text-primary" : "text-muted-foreground hover:bg-accent hover:text-foreground"}`}
            >
              {a}
            </button>
          ))}
        </div>
        <label className="flex cursor-pointer items-center gap-1.5 rounded-md border px-2 py-1">
          <input type="checkbox" checked={watchedOnly} onChange={(e) => setWatchedOnly(e.target.checked)} />
          <span>In watched areas{payload?.watched_hits ? ` (${payload.watched_hits})` : ""}</span>
        </label>
        <div className="ms-auto flex rounded-md border bg-background p-0.5">
          <button type="button" onClick={() => setViewMode("list")} className={`inline-flex items-center gap-1 rounded px-2 py-1 ${viewMode === "list" ? "bg-primary text-primary-foreground" : "text-muted-foreground"}`}>
            <List className="h-3.5 w-3.5" aria-hidden="true" />List
          </button>
          <button type="button" onClick={() => setViewMode("json")} className={`inline-flex items-center gap-1 rounded px-2 py-1 ${viewMode === "json" ? "bg-primary text-primary-foreground" : "text-muted-foreground"}`}>
            <Code2 className="h-3.5 w-3.5" aria-hidden="true" />JSON
          </button>
        </div>
      </div>

      {payload?.summary && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-card px-3 py-2 text-xs">
          <div className="flex flex-wrap items-center gap-3">
            <span className="font-semibold">Total: {payload.summary.total_formatted}</span>
            <span className="text-emerald-600 dark:text-emerald-400">Created {payload.summary.created.toLocaleString()}</span>
            <span className="text-amber-600 dark:text-amber-400">Modified {payload.summary.modified.toLocaleString()}</span>
            <span className="text-destructive">Deleted {payload.summary.deleted.toLocaleString()}</span>
          </div>
          {cats && (
            <div className="flex flex-wrap items-center gap-3 text-muted-foreground">
              <span>Roads <b>{(cats.roads?.total ?? 0).toLocaleString()}</b></span>
              <span>Buildings <b>{(cats.buildings?.total ?? 0).toLocaleString()}</b></span>
              <span>Waterways <b>{(cats.waterways?.total ?? 0).toLocaleString()}</b></span>
              <span>POIs <b>{(cats.amenities_pois?.total ?? 0).toLocaleString()}</b></span>
              <span>Landuse <b>{(cats.landuse?.total ?? 0).toLocaleString()}</b></span>
            </div>
          )}
        </div>
      )}

      <ErrorNote error={changes.error} onRetry={changes.reload} />
      {changes.loading && !payload && <Spinner label="Loading continental diff highlights…" />}

      {viewMode === "json" ? (
        <pre className="max-h-96 overflow-auto rounded-md border bg-slate-950 p-3 text-xs text-slate-200">
          {JSON.stringify(payload ?? {}, null, 2)}
        </pre>
      ) : rows.length === 0 && !changes.loading ? (
        <EmptyState
          title="No matching diff features"
          hint={payload?.error || (watchedOnly ? "No continental notable features fell inside the active watched borders for this snapshot." : "Select another continent or snapshot.")}
        />
      ) : (
        <ul className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
          {rows.map((f) => {
            const key = `${f.type}:${f.id}`;
            const active = selectedKey === key;
            const numericId = Number(f.id);
            return (
              <li key={`${key}:${f.action}`} className={`rounded-md border p-2.5 text-xs ${active ? "border-primary bg-primary/5" : ""}`}>
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <p className="truncate font-semibold">{f.name || `${f.type}/${f.id}`}</p>
                    <p className="truncate text-muted-foreground">{f.category} · {f.type}/{f.id}</p>
                  </div>
                  <Badge tone={actionTone(f.action)} icon={false}>{f.action}</Badge>
                </div>
                {f.in_watched_area && (
                  <div className="mt-1.5 flex flex-wrap items-center gap-1">
                    <Shield className="h-3 w-3 text-primary" aria-hidden="true" />
                    {(f.matched_borders ?? []).map((b) => <Badge key={b} tone="info" icon={false}>{b}</Badge>)}
                    <span className="truncate text-[11px] text-primary">{(f.matched_areas ?? []).join(", ")}</span>
                  </div>
                )}
                {f.change_desc && <p className="mt-1 line-clamp-2 text-muted-foreground">{f.change_desc}</p>}
                {f.exact_changes?.version_info && <p className="mt-1 truncate text-[11px] text-muted-foreground">{f.exact_changes.version_info}</p>}
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {f.lat !== null && f.lon !== null && (
                    <Button size="sm" variant="outline" className="h-7 px-2 text-xs" onClick={() => onFocusFeature(f)}>
                      <Crosshair className="me-1 h-3 w-3" aria-hidden="true" />Plot on map
                    </Button>
                  )}
                  {Number.isFinite(numericId) && numericId > 0 && (
                    <Button
                      size="sm"
                      variant="outline"
                      className="h-7 px-2 text-xs"
                      onClick={() => onOpenObject({ type: f.type, osm_id: numericId, name: f.name, version: Number(f.version) || undefined })}
                    >
                      <History className="me-1 h-3 w-3" aria-hidden="true" />History
                    </Button>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
