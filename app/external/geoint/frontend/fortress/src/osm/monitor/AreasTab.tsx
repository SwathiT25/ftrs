import { useEffect, useMemo, useState } from "react";
import { Button, Input } from "@geoint/ui";
import { Download, History, Pause, Play, Plus, Trash2 } from "lucide-react";
import { Badge, Card, EmptyState, Section, Spinner, Time } from "@app/admin/ui";
import { AreaMap } from "@app/features/monitoring/AreaMap";
import { bboxOf, bboxOfMany, type DrawnShape } from "@app/features/monitoring/areas";
import { AREA_GROUPS, ORIGIN_LABEL, areaCounts, areaTitle, filterAreas, readLine, type AreaGroup, type OsmArea, type OsmBorder } from "../osm";

const BOX_WORLD: [number, number, number, number] = [60, 5, 100, 40];
const TONE = { ok: "text-muted-foreground", neutral: "text-muted-foreground", warn: "text-amber-600 dark:text-amber-400", bad: "text-destructive" } as const;

/** Every watched area: the configured regions, the monitored places and the areas people added (draw, upload a file, or give an OSM relation id). Pause, resume, remove, and jump to an area's changes. */
export default function AreasTab({ areas, borders = [], loading, busy, onAdd, onToggle, onRemove, onShow, onLoad, onFocus, onUpdateBorders, hideMap = false, canAdd = true, compact = false }: {
  areas: OsmArea[]; borders?: OsmBorder[]; loading: boolean; busy: boolean; onAdd: () => void; onToggle: (a: OsmArea) => void; onRemove: (a: OsmArea) => void; onShow: (a: OsmArea) => void;
  /** Load the last 30 days of one area (administrators): without re-reading every other area. */
  onLoad?: (a: OsmArea) => void;
  /** Fly the main map to an area (the map panel shows the areas on the GeoInt map itself, so its table needs no map of its own). */
  onFocus?: (a: OsmArea) => void;
  /** Assign or clear border tags on an area (administrators). */
  onUpdateBorders?: (a: OsmArea, borderCodes: string[]) => void;
  hideMap?: boolean;
  /** Whether this person may add areas (the OSM analyst and administrators may). */
  canAdd?: boolean;
  /** In a narrow side panel: one column, whatever the screen width. */
  compact?: boolean;
}) {
  const [group, setGroup] = useState<AreaGroup>("all");
  const [borderFilter, setBorderFilter] = useState<string>("all");
  const [find, setFind] = useState("");
  const [chosen, setChosen] = useState<string>("");
  const [fit, setFit] = useState<{ box: [number, number, number, number] | null; key: number }>({ box: null, key: 0 });
  const shown = useMemo(() => {
    const base = filterAreas(areas, group, find);
    if (borderFilter === "all") return base;
    if (borderFilter === "none") return base.filter((a) => !(a.border_codes ?? []).length);
    return base.filter((a) => (a.border_codes ?? []).includes(borderFilter));
  }, [areas, group, find, borderFilter]);

  const shapes: DrawnShape[] = useMemo(() => areas.filter((a) => a.geometry).map((a) => ({ id: a.area_id, geometry: a.geometry as never, tone: a.area_id === chosen ? ("chosen" as const) : a.active ? ("good" as const) : ("other" as const) })), [areas, chosen]);
  useEffect(() => {
    const one = areas.find((a) => a.area_id === chosen);
    const box = one ? (one.geometry ? bboxOf(one.geometry as never) : one.bbox ? [one.bbox[1], one.bbox[0], one.bbox[3], one.bbox[2]] as [number, number, number, number] : null)
      : bboxOfMany(areas.map((a) => (a.geometry ? bboxOf(a.geometry as never) : null)).filter(Boolean) as [number, number, number, number][]);
    setFit((f) => ({ box: box ?? BOX_WORLD, key: f.key + 1 }));
  }, [areas.length, chosen]);                                                                         // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className={hideMap ? "" : "grid gap-5 lg:grid-cols-[minmax(0,26rem)_1fr]"}>
      <Section title="Watched areas" description={areaCounts(areas)}>
        <div className="mb-3 flex flex-wrap gap-2">
          {canAdd && <Button onClick={onAdd}><Plus className="me-2 h-4 w-4" aria-hidden="true" />Add area</Button>}
          {(areas.length > 6 || borders.length > 0) && (
            <>
              <select aria-label="Which areas to list" value={group} onChange={(e) => setGroup(e.target.value as AreaGroup)} className="h-9 rounded-md border bg-background px-2 text-sm">
                {AREA_GROUPS.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
              </select>
              <Input aria-label="Find an area" placeholder="Find an area" className="w-40" value={find} onChange={(e) => setFind(e.target.value)} />
            </>
          )}
        </div>
        {loading && areas.length === 0 && <Spinner />}
        {!loading && areas.length === 0 && <EmptyState title="No area yet" hint="Add one to start collecting OpenStreetMap changes. Draw it, upload a file, or give an OSM relation id." />}
        <ul className={`space-y-2 pe-1 ${hideMap ? compact ? "space-y-2" : "grid gap-2 space-y-0 sm:grid-cols-2 xl:grid-cols-3" : "max-h-[36rem] overflow-y-auto"}`}>
          {shown.length === 0 && areas.length > 0 && <li className="px-1 text-sm text-muted-foreground">No area matches.</li>}
          {shown.map((a) => {
            const line = readLine(a);
            const assigned = a.border_codes ?? [];
            return (
              <li key={a.area_id} className={`rounded-md border p-2 text-sm ${a.area_id === chosen ? "border-primary bg-primary/5" : ""}`}>
                <button type="button" onClick={() => { setChosen(a.area_id === chosen ? "" : a.area_id); if (a.area_id !== chosen) onFocus?.(a); }} aria-pressed={a.area_id === chosen} className="w-full text-start">
                  <span className="font-medium">{areaTitle(a)}</span>
                  <span className={`mt-0.5 block text-xs ${TONE[line.tone]}`}>{line.text}</span>
                  <span className="mt-1 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                    <span>{a.changes} change{a.changes === 1 ? "" : "s"}</span>{a.sensitive > 0 && <Badge tone="bad">{a.sensitive} sensitive</Badge>}{!a.active && <Badge tone="neutral">Paused</Badge>}
                    {a.origin !== "user" && <Badge tone="info">{ORIGIN_LABEL[a.origin]}</Badge>}
                    {a.latest_change && <span>latest <Time iso={a.latest_change} relative /></span>}
                  </span>
                </button>
                <div className="mt-2 flex flex-wrap gap-2">
                  <Button size="sm" variant="outline" onClick={() => onShow(a)}><History className="me-1.5 h-4 w-4" aria-hidden="true" />Show its changes</Button>
                  {onLoad && a.active && <Button size="sm" variant="outline" onClick={() => onLoad(a)} disabled={busy} title="Read the last 30 days of this area only, quietly (no alerts)"><Download className="me-1.5 h-4 w-4" aria-hidden="true" />Load 30 days</Button>}
                  <Button size="sm" variant="outline" onClick={() => onToggle(a)} disabled={busy}>{a.active ? <Pause className="me-1.5 h-4 w-4" aria-hidden="true" /> : <Play className="me-1.5 h-4 w-4" aria-hidden="true" />}{a.active ? "Pause" : "Resume"}</Button>
                  {a.origin === "user" && <Button size="sm" variant="outline" onClick={() => onRemove(a)} aria-label={`Remove ${a.name}`}><Trash2 className="h-4 w-4" aria-hidden="true" /></Button>}
                </div>
              </li>
            );
          })}
        </ul>
      </Section>
      {!hideMap && <div className="space-y-2">
        <AreaMap shapes={shapes} fit={fit} className="h-72 sm:h-[32rem]" />
        <Card><p className="p-3 text-xs text-muted-foreground">Outlines are shown for areas that have a shape (drawn, uploaded, or a monitored place). A region given as an OSM relation id has no outline here: OpenStreetMap holds its border. Pausing an area keeps its history and stops reading it; managed areas (regions and monitored places) can be paused but not removed.</p></Card>
      </div>}
    </div>
  );
}
