import { useEffect, useState } from "react";
import { Button, Input, Textarea } from "@geoint/ui";
import { Crop } from "lucide-react";
import { ErrorNote, Field, Spinner, Tabs, useDebounced } from "@app/admin/ui";
import { fmt, planRegion, type RegionPlan, type RegionShape } from "../../../lib/borders";

export interface RegionDraft {
  shape: "rectangle" | "circle" | "polygon";
  west: string; south: string; east: string; north: string;
  lat: string; lon: string; radius: string;
  polygon: string;
  block: string;
}

export const emptyRegion = (shape?: RegionShape | null, block = 6): RegionDraft => ({
  shape: shape?.shape ?? "rectangle",
  west: String(shape?.west ?? ""), south: String(shape?.south ?? ""), east: String(shape?.east ?? ""), north: String(shape?.north ?? ""),
  lat: String(shape?.lat ?? ""), lon: String(shape?.lon ?? ""), radius: String(shape?.radius_km ?? ""),
  polygon: shape?.geojson ? JSON.stringify(shape.geojson) : "", block: String(block),
});

const num = (v: string) => (v.trim() === "" ? NaN : Number(v));

/** The region as the server wants it, or `null` while the form is not complete. */
export function regionShape(d: RegionDraft): RegionShape | null {
  if (d.shape === "rectangle") {
    const [west, south, east, north] = [d.west, d.south, d.east, d.north].map(num);
    return [west, south, east, north].every(Number.isFinite) ? { shape: "rectangle", west, south, east, north } : null;
  }
  if (d.shape === "circle") {
    const [lat, lon, radius_km] = [d.lat, d.lon, d.radius].map(num);
    return [lat, lon, radius_km].every(Number.isFinite) ? { shape: "circle", lat, lon, radius_km } : null;
  }
  try { return d.polygon.trim() ? { shape: "polygon", geojson: JSON.parse(d.polygon) } : null; } catch { return null; }
}

const SHAPES = [{ id: "rectangle" as const, label: "Rectangle" }, { id: "circle" as const, label: "Circle" }, { id: "polygon" as const, label: "Paste a polygon" }];

/** Define a region to scan: a rectangle (type it, or take the map you are looking at), a circle, or a pasted GeoJSON polygon. */
export function RegionForm({ draft, setDraft, onPlan, getMapBounds, compact = false }: { draft: RegionDraft; setDraft: (d: RegionDraft) => void; onPlan: (p: RegionPlan | null) => void; getMapBounds?: () => [number, number, number, number] | null; compact?: boolean }) {
  const [plan, setPlan] = useState<RegionPlan | null>(null);
  const [planError, setPlanError] = useState<unknown>(null);
  const [planning, setPlanning] = useState(false);
  const set = (patch: Partial<RegionDraft>) => setDraft({ ...draft, ...patch });
  const shape = regionShape(draft);
  const block = Math.floor(Number(draft.block));
  const valid = shape !== null && Number.isInteger(block) && block >= 2 && block <= 24;
  const key = useDebounced(valid && !compact ? JSON.stringify([shape, block]) : "", 400);

  useEffect(() => {
    if (!key) { setPlan(null); setPlanError(null); onPlan(null); return; }
    let live = true;
    setPlanning(true);
    planRegion(shape as RegionShape, block).then(
      (p) => { if (live) { setPlan(p); setPlanError(null); onPlan(p); } },
      (e: unknown) => { if (live) { setPlan(null); setPlanError(e); onPlan(null); } },
    ).finally(() => live && setPlanning(false));
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  const useView = () => {
    const b = getMapBounds?.();
    if (!b) return;
    const r = (n: number) => String(Math.round(n * 1000) / 1000);
    set({ shape: "rectangle", west: r(b[0]), south: r(Math.max(-84, b[1])), east: r(b[2]), north: r(Math.min(84, b[3])) });
  };

  return (
    <div className="space-y-3">
      <Tabs<RegionDraft["shape"]> label="Shape of the region" value={draft.shape} onChange={(s) => set({ shape: s })} tabs={SHAPES} />
      {draft.shape === "rectangle" && (
        <div className="space-y-2">
          <div className="grid grid-cols-2 gap-3">
            <Field label="West (longitude)">{(id) => <Input id={id} inputMode="decimal" value={draft.west} onChange={(e) => set({ west: e.target.value })} placeholder="74.0" />}</Field>
            <Field label="East (longitude)">{(id) => <Input id={id} inputMode="decimal" value={draft.east} onChange={(e) => set({ east: e.target.value })} placeholder="75.0" />}</Field>
            <Field label="South (latitude)">{(id) => <Input id={id} inputMode="decimal" value={draft.south} onChange={(e) => set({ south: e.target.value })} placeholder="31.0" />}</Field>
            <Field label="North (latitude)">{(id) => <Input id={id} inputMode="decimal" value={draft.north} onChange={(e) => set({ north: e.target.value })} placeholder="32.0" />}</Field>
          </div>
          {getMapBounds && <Button type="button" size="sm" variant="outline" onClick={useView}><Crop className="mr-1 h-4 w-4" aria-hidden="true" />Use the part of the map I am looking at</Button>}
        </div>
      )}
      {draft.shape === "circle" && (
        <div className="grid grid-cols-3 gap-3">
          <Field label="Centre latitude">{(id) => <Input id={id} inputMode="decimal" value={draft.lat} onChange={(e) => set({ lat: e.target.value })} placeholder="31.6" />}</Field>
          <Field label="Centre longitude">{(id) => <Input id={id} inputMode="decimal" value={draft.lon} onChange={(e) => set({ lon: e.target.value })} placeholder="74.57" />}</Field>
          <Field label="Radius (km)">{(id) => <Input id={id} inputMode="decimal" value={draft.radius} onChange={(e) => set({ radius: e.target.value })} placeholder="25" />}</Field>
        </div>
      )}
      {draft.shape === "polygon" && (
        <Field label="Polygon as GeoJSON" hint="A Polygon, or a Feature / FeatureCollection that contains one, in longitude/latitude.">{(id) => <Textarea id={id} rows={5} spellCheck={false} value={draft.polygon} onChange={(e) => set({ polygon: e.target.value })} placeholder='{"type":"Polygon","coordinates":[[[74,31],[75,31],[74.5,32],[74,31]]]}' />}</Field>
      )}
      {!compact && <><Field label="Scan target size (tiles)" hint="one target = a square of this many tiles">{(id) => <Input id={id} type="number" min={2} max={24} inputMode="numeric" value={draft.block} onChange={(e) => set({ block: e.target.value })} />}</Field>
      <ErrorNote error={planError} />
      <div className="rounded-md border bg-muted/30 p-3 text-sm" aria-live="polite" data-testid="region-plan">
        {planning && !plan ? <Spinner label="Counting…" /> : plan ? (
          <div className="space-y-1">
            <p><strong>{fmt(plan.targets)}</strong> scan targets · {fmt(plan.tiles)} tiles · about <strong>{fmt(plan.area_km2, 1)} km²</strong></p>
            {plan.too_many && <p role="alert" className="text-destructive">That is more than the {fmt(plan.max_targets)} targets one operation may hold. Choose a smaller region or a larger target size.</p>}
          </div>
        ) : <p className="text-muted-foreground">Fill in the region to see how many scan targets it needs before anything is created.</p>}
      </div></>}
    </div>
  );
}
