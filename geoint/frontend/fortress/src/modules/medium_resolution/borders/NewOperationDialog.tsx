import { useEffect, useMemo, useState } from "react";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Input, Textarea } from "@geoint/ui";
import { ErrorNote, Field, MultiPicker, Spinner, Tabs, useAction, useDebounced, useLoad, type PickerItem } from "@app/admin/ui";
import { call } from "../../../lib/api";
import { parseCoordinateLines } from "../../../lib/coordinates";
import { createOperation, DEFAULT_SIDE_TILES, fmt, getBorders, expandStates, getBorderStates, KIND_LABEL, planBorders, type BorderPlan, type BorderSegment, type Operation, type OperationKind, type RegionPlan, type RegionShape } from "../../../lib/borders";
import { emptyRegion, RegionForm, regionShape } from "./RegionForm";

interface Loc { location_id: number; location_name: string; active: boolean; source: string | null; center_lat: number | null; center_lon: number | null }

const BLURB: Record<OperationKind, string> = {
  region: "Scan an area you define: a rectangle (type it, or take the part of the map you are looking at), a circle, or a pasted polygon.",
  border: "Scan the land border with one or more neighbours: the strip the border crosses, plus any number of tiles on the India side and on the other side. Narrow it to one or more states (say Arunachal Pradesh alone), or to the stretch between two points you clicked on the map.",
  predefined: "Scan places that are already monitored. Pick any of them, or all.",
  coordinates: "Scan new places you type or paste. Each becomes a monitored location, so it also appears in the timeline and can be assigned to users.",
};

/** The part of the borders to scan: all of it, some states, or the stretch between two points. */
export interface ScopeState { states: Set<string>; setStates: (s: Set<string>) => void; segment: BorderSegment | null; setSegment: (s: BorderSegment | null) => void }

export function BorderForm({ codes, setCodes, indiaN, setIndiaN, foreignN, setForeignN, block, setBlock, onPlan, scope }: {
  codes: Set<string>; setCodes: (s: Set<string>) => void; indiaN: string; setIndiaN: (v: string) => void; foreignN: string; setForeignN: (v: string) => void;
  block: string; setBlock: (v: string) => void; onPlan: (p: BorderPlan | null) => void; scope?: ScopeState;
}) {
  const borders = useLoad(getBorders, []);
  const stateList = useLoad(getBorderStates, []);
  const states = scope?.states ?? new Set<string>(), segment = scope?.segment ?? null;
  useEffect(() => {      // a bare state key (older operations) means every border of that state: show it as its state + country pairs
    if (scope && stateList.data && [...scope.states].some((e) => !e.includes(":"))) scope.setStates(expandStates(scope.states, stateList.data));
  }, [stateList.data]);   // eslint-disable-line react-hooks/exhaustive-deps
  const [plan, setPlan] = useState<BorderPlan | null>(null);
  const [planError, setPlanError] = useState<unknown>(null);
  const [planning, setPlanning] = useState(false);
  const india = Math.floor(Number(indiaN)), foreign = Math.floor(Number(foreignN)), blockTiles = Math.floor(Number(block));
  const valid = [india, foreign].every((n) => Number.isInteger(n) && n >= 0 && n <= 500) && Number.isInteger(blockTiles) && blockTiles >= 2 && blockTiles <= 24 && codes.size > 0;
  const key = useDebounced(valid ? `${[...codes].sort().join("+")}|${india}|${foreign}|${blockTiles}|${[...states].sort().join("+")}|${segment ? JSON.stringify(segment) : ""}` : "", 400);

  useEffect(() => {
    if (!key) { setPlan(null); onPlan(null); return; }
    let live = true;
    setPlanning(true);
    planBorders({ codes: [...codes], india_n: Math.floor(Number(indiaN)), foreign_n: Math.floor(Number(foreignN)), block_tiles: Math.floor(Number(block)), ...(segment ? { segment } : states.size ? { states: [...states] } : {}) }).then(
      (p) => { if (live) { setPlan(p); setPlanError(null); onPlan(p); } },
      (e: unknown) => { if (live) { setPlan(null); setPlanError(e); onPlan(null); } },
    ).finally(() => live && setPlanning(false));
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  useEffect(() => { if (borders.data && codes.size === 0) setCodes(new Set(borders.data.borders.map((b) => b.code))); }, [borders.data]);   // eslint-disable-line react-hooks/exhaustive-deps

  if (borders.loading && !borders.data) return <Spinner />;
  const items: PickerItem[] = (borders.data?.borders ?? []).map((b) => ({ id: b.code, label: `${b.country} (${b.code})`, hint: `${fmt(b.border_tiles)} border tiles` }));
  return (
    <div className="space-y-3">
      <ErrorNote error={borders.error} onRetry={borders.reload} />
      {segment ? (
        <div className="space-y-1 rounded-md border bg-muted/30 p-3 text-sm" data-testid="border-segment">
          <p><strong>Between two points</strong>{plan?.segment ? <> · {plan.segment.country} border · about <strong>{fmt(plan.segment.length_km, 1)} km</strong> of border</> : null}</p>
          <p className="text-xs text-muted-foreground">From {segment.a.lat.toFixed(4)}, {segment.a.lon.toFixed(4)} to {segment.b.lat.toFixed(4)}, {segment.b.lon.toFixed(4)} (each point is moved to the nearest border line).</p>
          <Button type="button" size="sm" variant="outline" onClick={() => scope?.setSegment(null)}>Scan the whole border instead</Button>
        </div>
      ) : (
        <>
          <MultiPicker label="Borders" items={items} selected={codes} onChange={setCodes} maxHeightClass="max-h-48" />
          {scope && (
            <MultiPicker label="Only these states and countries (optional)" selected={states} onChange={scope.setStates} maxHeightClass="max-h-56"
              items={(stateList.data ?? []).flatMap((st) => st.borders.map((b) => ({ id: `${st.key}:${b.code}`, label: `${st.name} — ${b.country}`, hint: `${fmt(b.border_tiles)} border tiles` })))} />
          )}
          {scope && states.size > 0 && <p className="text-xs text-muted-foreground">Only these state borders are scanned, and the Borders list above is not used. Untick them all to scan the whole of the chosen countries' borders.</p>}
        </>
      )}
      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="Tiles on the India side" hint="0 = border tiles only">{(id) => <Input id={id} type="number" min={0} max={500} inputMode="numeric" value={indiaN} onChange={(e) => setIndiaN(e.target.value)} />}</Field>
        <Field label="Tiles on the other side" hint="the neighbour's side">{(id) => <Input id={id} type="number" min={0} max={500} inputMode="numeric" value={foreignN} onChange={(e) => setForeignN(e.target.value)} />}</Field>
        <Field label="Scan target size (tiles)" hint="one target = a square of this many tiles">{(id) => <Input id={id} type="number" min={2} max={24} inputMode="numeric" value={block} onChange={(e) => setBlock(e.target.value)} />}</Field>
      </div>
      {!valid && <p className="text-xs text-destructive">Choose at least one border; the side tiles are 0–500 and the target size 2–24.</p>}
      <ErrorNote error={planError} />
      <div className="rounded-md border bg-muted/30 p-3 text-sm" aria-live="polite" data-testid="border-plan">
        {planning && !plan ? <Spinner label="Counting tiles…" /> : plan ? (
          <div className="space-y-2">
            <p><strong>{fmt(plan.total.total_tiles)}</strong> tiles ({fmt(plan.total.border_tiles)} border + {fmt(plan.total.india_tiles)} India side + {fmt(plan.total.foreign_tiles)} other side) · <strong>{fmt(plan.total.area_km2, 1)} km²</strong> · <strong>{fmt(plan.targets)}</strong> scan targets{plan.target_area_km2 ? <> covering <strong>{fmt(plan.target_area_km2, 1)} km²</strong> of ground</> : null}</p>
            {plan.too_many && <p role="alert" className="text-destructive">That is more than the {fmt(plan.max_targets)} targets one operation may hold. Choose fewer borders, fewer tiles on each side, or a larger target size.</p>}
            {plan.borders.length > 1 && (
              <ul className="grid gap-x-4 text-xs text-muted-foreground sm:grid-cols-2">
                {plan.borders.map((b) => <li key={b.code}>{b.country ?? b.code}: {fmt(b.total_tiles)} tiles · {fmt(b.area_km2, 1)} km²</li>)}
              </ul>
            )}
          </div>
        ) : <p className="text-muted-foreground">Pick borders (or states) to see the tile count, area and number of scan targets before anything is created.</p>}
      </div>
    </div>
  );
}

export function NewOperationDialog({ onClose, onCreated, initial, getMapBounds }: { onClose: () => void; onCreated: (op: Operation) => void; initial?: { codes: string[] | null; indiaN: number; foreignN: number; block: number; states?: string[]; segment?: BorderSegment | null; region?: RegionShape | null }; getMapBounds?: () => [number, number, number, number] | null }) {
  const [kind, setKind] = useState<OperationKind>(initial?.region ? "region" : "border");
  const [name, setName] = useState("");
  const { busy, error, run } = useAction();
  // border
  const [codes, setCodes] = useState<Set<string>>(new Set(initial?.codes ?? []));
  const [indiaN, setIndiaN] = useState(String(initial?.indiaN ?? DEFAULT_SIDE_TILES));
  const [foreignN, setForeignN] = useState(String(initial?.foreignN ?? DEFAULT_SIDE_TILES));
  const [block, setBlock] = useState(String(initial?.block ?? 6));
  const [states, setStates] = useState<Set<string>>(new Set(initial?.states ?? []));
  const [segment, setSegment] = useState<BorderSegment | null>(initial?.segment ?? null);
  const [plan, setPlan] = useState<BorderPlan | null>(null);
  // region
  const [region, setRegion] = useState(() => emptyRegion(initial?.region ?? null, initial?.block ?? 6));
  const [regionPlan, setRegionPlan] = useState<RegionPlan | null>(null);
  // predefined
  const locations = useLoad(() => call<Loc[]>("/fortress/locations"), []);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  // coordinates
  const [text, setText] = useState("");
  const parsed = useMemo(() => parseCoordinateLines(text), [text]);

  const nameOk = name.trim().length >= 2;
  const ready = nameOk && (kind === "border" ? !!plan && !plan.too_many && plan.targets > 0 : kind === "region" ? !!regionPlan && !regionPlan.too_many && regionPlan.targets > 0 : kind === "predefined" ? picked.size > 0 : parsed.rows.length > 0 && parsed.errors.length === 0);

  const submit = async () => {
    if (!ready) return;
    const body: Record<string, unknown> = { name: name.trim(), kind };
    if (kind === "border") Object.assign(body, { codes: [...codes], india_n: Math.floor(Number(indiaN)), foreign_n: Math.floor(Number(foreignN)), block_tiles: Math.floor(Number(block)), ...(segment ? { segment } : states.size ? { states: [...states] } : {}) });
    else if (kind === "region") Object.assign(body, { region: regionShape(region), block_tiles: Math.floor(Number(region.block)) });
    else if (kind === "predefined") Object.assign(body, { location_ids: [...picked].map(Number) });
    else Object.assign(body, { points: parsed.rows.map((r) => ({ name: r.name, lat: r.lat, lon: r.lon, radius_m: r.radius_m })) });
    const r = await run(() => createOperation(body));
    if (r.ok) onCreated(r.value);
  };

  return (
    <Dialog open onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>New scan operation</DialogTitle>
          <DialogDescription>Choose what to scan. Nothing is scanned until you run the operation.</DialogDescription>
        </DialogHeader>
        <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
          <Tabs<OperationKind> label="What to scan" value={kind} onChange={setKind} tabs={(["border", "region", "predefined", "coordinates"] as OperationKind[]).map((k) => ({ id: k, label: KIND_LABEL[k] }))} />
          <p className="text-sm text-muted-foreground">{BLURB[kind]}</p>
          <Field label="Operation name" hint="Shown in the list, e.g. “Eastern Ladakh watch”">{(id) => <Input id={id} value={name} onChange={(e) => setName(e.target.value)} maxLength={120} autoComplete="off" />}</Field>

          {kind === "border" && <BorderForm codes={codes} setCodes={setCodes} indiaN={indiaN} setIndiaN={setIndiaN} foreignN={foreignN} setForeignN={setForeignN} block={block} setBlock={setBlock} onPlan={setPlan} scope={{ states, setStates, segment, setSegment }} />}

          {kind === "region" && <RegionForm draft={region} setDraft={setRegion} onPlan={setRegionPlan} getMapBounds={getMapBounds} />}

          {kind === "predefined" && (locations.loading && !locations.data ? <Spinner /> : (
            <div className="space-y-2">
              <ErrorNote error={locations.error} onRetry={locations.reload} />
              <MultiPicker label="Monitored locations" selected={picked} onChange={setPicked} maxHeightClass="max-h-64"
                items={(locations.data ?? []).filter((l) => l.active && l.source !== "border").map((l) => ({ id: String(l.location_id), label: l.location_name, hint: l.center_lat != null ? `${l.center_lat.toFixed(3)}, ${l.center_lon?.toFixed(3)}` : undefined }))} />
              <p className="text-xs text-muted-foreground">{picked.size} selected</p>
            </div>
          ))}

          {kind === "coordinates" && (
            <div className="space-y-2">
              <Field label="Places, one per line" hint="name, latitude, longitude — optional radius in metres as a fourth value (default 3000). A bare “lat, lon” is named Point 1, Point 2…">
                {(id) => <Textarea id={id} rows={6} value={text} onChange={(e) => setText(e.target.value)} placeholder={"Galwan Valley, 34.75, 78.19\nDepsang, 35.1, 77.9, 1500"} spellCheck={false} />}
              </Field>
              {text.trim() && (
                <div className="rounded-md border p-2 text-xs" aria-live="polite">
                  <p>{parsed.rows.length} place{parsed.rows.length === 1 ? "" : "s"} understood{parsed.errors.length ? `, ${parsed.errors.length} with a problem` : ""}.</p>
                  {parsed.errors.length > 0 && <ul className="mt-1 space-y-0.5 text-destructive">{parsed.errors.slice(0, 6).map((e) => <li key={e.line}>Line {e.line}: {e.error}</li>)}</ul>}
                </div>
              )}
            </div>
          )}

          <ErrorNote error={error} />
          <div className="flex justify-end gap-2">
            <Button type="button" variant="outline" onClick={onClose} disabled={busy}>Cancel</Button>
            <Button type="submit" disabled={!ready || busy}>{busy ? "Creating…" : "Create operation"}</Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
