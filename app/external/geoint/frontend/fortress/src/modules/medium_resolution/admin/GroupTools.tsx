import { useEffect, useState } from "react";
import { Button, Input, Select } from "@geoint/ui";
import type { GroupToolsProps } from "@app/modules/types";
import { emptyRegion, RegionForm, regionShape } from "../borders/RegionForm";
import { DEFAULT_SIDE_TILES, getBorders, getBorderStates, listOperations, type BorderInfo, type Operation, type StateInfo } from "../../../lib/borders";
import { analyseRegion, createPlace, placesAlongBorders, type PlaceRef } from "../../../lib/data";
import { ErrorNote, Field, Tabs, useAction } from "@app/admin/ui";

type Tab = "border" | "region" | "new";

function Found({ places, onAdd }: { places: PlaceRef[]; onAdd: (ids: number[]) => void }) {
  const [added, setAdded] = useState(false);
  useEffect(() => setAdded(false), [places]);
  if (places.length === 0) return <p className="text-sm text-muted-foreground">No monitored place found there.</p>;
  return (
    <div className="space-y-2">
      <p className="text-sm">{places.length} place{places.length === 1 ? "" : "s"} found.</p>
      <ul className="max-h-32 overflow-y-auto rounded border text-xs" aria-label="Places found">{places.map((p) => <li key={p.location_id} className="border-b px-2 py-1 last:border-b-0">{p.location_name}</li>)}</ul>
      <Button type="button" size="sm" disabled={added} onClick={() => { onAdd(places.map((p) => p.location_id)); setAdded(true); }}>{added ? "Added to the group" : `Add these ${places.length} to the group`}</Button>
    </div>
  );
}

/** Extra ways to fill a group with places: along a border, inside a region, or a brand-new place that joins the monitored locations. */
export function GroupTools({ onAdd, onPlacesChanged }: GroupToolsProps) {
  const [tab, setTab] = useState<Tab>("border");
  const [borders, setBorders] = useState<BorderInfo[]>([]);
  const [code, setCode] = useState("ALL");
  const [stateList, setStateList] = useState<StateInfo[]>([]);
  const [stateChoice, setStateChoice] = useState("");          // "" = the whole border; otherwise "STATE:CODE"
  const [indiaN, setIndiaN] = useState(String(DEFAULT_SIDE_TILES));
  const [foreignN, setForeignN] = useState(String(DEFAULT_SIDE_TILES));
  const [block, setBlock] = useState("6");
  const [opId, setOpId] = useState("");
  const [ops, setOps] = useState<Operation[]>([]);
  const [targets, setTargets] = useState<number | null>(null);
  const [found, setFound] = useState<PlaceRef[] | null>(null);
  const [draft, setDraft] = useState(() => emptyRegion());
  const [place, setPlace] = useState({ name: "", lat: "", lon: "", radius: "3000" });
  const [made, setMade] = useState<string | null>(null);
  const find = useAction();
  const create = useAction();
  /** Add the place; an overlap with places already monitored is asked about first (see "Add anyway" below), never refused. */
  const addPlace = (confirm: boolean) => void create.run(() => createPlace(place.name.trim(), lat, lon, radius, confirm)).then((r) => { if (r.ok) { onAdd([r.value.location_id]); onPlacesChanged(); setMade(r.value.location_name); setPlace({ name: "", lat: "", lon: "", radius: "3000" }); } });
  useEffect(() => {
    void getBorders().then((b) => setBorders(b.borders)).catch(() => undefined);
    void getBorderStates().then(setStateList).catch(() => undefined);
    void listOperations().then((o) => setOps(o.filter((x) => x.kind === "border" || x.kind === "region"))).catch(() => undefined);
  }, []);
  const n = (v: string, max: number) => Math.max(0, Math.min(max, Math.floor(Number(v) || 0)));
  const shape = regionShape(draft);
  const lat = Number(place.lat), lon = Number(place.lon), radius = Number(place.radius);
  // what is wrong with the new place, told under each box while the person types
  const nameError = place.name !== "" && place.name.trim().length < 2 ? "At least 2 characters." : null;
  const latError = place.lat.trim() !== "" && !(Math.abs(lat) <= 90) ? "Between -90 and 90." : null;
  const lonError = place.lon.trim() !== "" && !(Math.abs(lon) <= 180) ? "Between -180 and 180." : null;
  const radiusError = place.radius.trim() !== "" && !(radius >= 100 && radius <= 100000) ? "Between 100 and 100,000 metres." : null;
  const placeOk = place.name.trim().length >= 2 && place.lat.trim() !== "" && place.lon.trim() !== "" && Math.abs(lat) <= 90 && Math.abs(lon) <= 180 && radius >= 100 && radius <= 100000;

  return (
    <details className="rounded-md border">
      <summary className="cursor-pointer select-none px-3 py-2 text-sm font-medium">Add places by border, by region, or a new place</summary>
      <div className="space-y-3 border-t p-3">
        <Tabs<Tab> label="Ways to add places" value={tab} onChange={(t) => { setTab(t); setFound(null); }} tabs={[{ id: "border", label: "Along a border" }, { id: "region", label: "Inside a region" }, { id: "new", label: "A new place" }]} />
        {tab === "border" && (
          <div className="space-y-3">
            <p className="text-sm text-muted-foreground">The person can then see the monitored places inside the border area of tiles that gets scanned: the border tiles plus a number of tiles on each side, cut into scan targets.</p>
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Border">{(id) => <Select id={id} value={code} disabled={opId !== "" || stateChoice !== ""} onChange={(e) => { setCode(e.target.value); setFound(null); }}><option value="ALL">Every border</option>{borders.map((b) => <option key={b.code} value={b.code}>{b.country}</option>)}</Select>}</Field>
              <Field label="Only one state's border (optional)" hint="Pick a state and country, e.g. Arunachal Pradesh — China.">{(id) => <Select id={id} value={stateChoice} disabled={opId !== ""} onChange={(e) => { setStateChoice(e.target.value); setFound(null); }}><option value="">Whole border (no state)</option>{stateList.flatMap((st) => st.borders.filter((b) => code === "ALL" || b.code === code).map((b) => <option key={`${st.key}:${b.code}`} value={`${st.key}:${b.code}`}>{st.name} — {b.country}</option>))}</Select>}</Field>
              <Field label="Or the targets of a scan operation" hint="Uses exactly the tiles that operation scans.">{(id) => <Select id={id} value={opId} onChange={(e) => { setOpId(e.target.value); setFound(null); }}><option value="">None: use the border and tiles below</option>{ops.map((o) => <option key={o.operation_id} value={o.operation_id}>{o.name}</option>)}</Select>}</Field>
              <Field label="Tiles on the India side" hint="0–500 tiles (about 1 km each).">{(id) => <Input id={id} type="number" min={0} max={500} disabled={opId !== ""} value={indiaN} onChange={(e) => { setIndiaN(e.target.value); setFound(null); }} />}</Field>
              <Field label="Tiles on the other side" hint="0–500 tiles.">{(id) => <Input id={id} type="number" min={0} max={500} disabled={opId !== ""} value={foreignN} onChange={(e) => { setForeignN(e.target.value); setFound(null); }} />}</Field>
              <Field label="Scan target size (tiles)" hint="A target is this many tiles wide and high (6 is usual).">{(id) => <Input id={id} type="number" min={2} max={24} disabled={opId !== ""} value={block} onChange={(e) => { setBlock(e.target.value); setFound(null); }} />}</Field>
            </div>
            <Button type="button" size="sm" disabled={find.busy} onClick={() => void find.run(() => placesAlongBorders({ codes: stateChoice || code === "ALL" ? null : [code], ...(stateChoice ? { states: [stateChoice] } : {}), india_n: n(indiaN, 500), foreign_n: n(foreignN, 500), block_tiles: n(block, 24) || 6, operation_id: opId || null })).then((r) => { if (r.ok) { setFound(r.value.places); setTargets(r.value.targets); } })}>{find.busy ? "Looking…" : "Find the places"}</Button>
            {found && targets !== null && <p className="text-xs text-muted-foreground">{targets.toLocaleString("en-IN")} scan target{targets === 1 ? "" : "s"} cover this area.</p>}
          </div>
        )}
        {tab === "region" && (
          <div className="space-y-3">
            <RegionForm draft={draft} setDraft={(d) => { setDraft(d); setFound(null); }} onPlan={() => undefined} compact />
            <Button type="button" size="sm" disabled={!shape || find.busy} onClick={() => shape && void find.run(() => analyseRegion(shape)).then((r) => r.ok && setFound(r.value.places))}>{find.busy ? "Looking…" : "Find the places"}</Button>
          </div>
        )}
        {tab !== "new" && <><ErrorNote error={find.error} />{found && <Found places={found} onAdd={onAdd} />}</>}
        {tab === "new" && (
          <div className="space-y-3">
            <p className="text-sm text-muted-foreground">A place that is not on the list. It becomes a monitored location straight away, and is added to this group.</p>
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Name" error={nameError}>{(id) => <Input id={id} value={place.name} onChange={(e) => setPlace({ ...place, name: e.target.value })} aria-invalid={nameError ? true : undefined} />}</Field>
              <Field label="Radius (metres)" hint="100 to 100,000. 3000 is usual." error={radiusError}>{(id) => <Input id={id} type="number" min={100} max={100000} value={place.radius} onChange={(e) => setPlace({ ...place, radius: e.target.value })} />}</Field>
              <Field label="Latitude" error={latError}>{(id) => <Input id={id} type="number" step="any" min={-90} max={90} value={place.lat} onChange={(e) => setPlace({ ...place, lat: e.target.value })} />}</Field>
              <Field label="Longitude" error={lonError}>{(id) => <Input id={id} type="number" step="any" min={-180} max={180} value={place.lon} onChange={(e) => setPlace({ ...place, lon: e.target.value })} />}</Field>
            </div>
            <Button type="button" size="sm" disabled={!placeOk || create.busy} onClick={() => addPlace(false)}>{create.busy ? "Adding…" : "Add the place"}</Button>
            <ErrorNote error={create.error} />
            {String(create.error ?? "").includes("Add it anyway?") && <Button type="button" size="sm" variant="outline" disabled={create.busy} onClick={() => addPlace(true)}>Add it anyway</Button>}
            {made && <p role="status" className="text-sm text-emerald-600 dark:text-emerald-400">“{made}” is now a monitored location and is in this group.</p>}
          </div>
        )}
      </div>
    </details>
  );
}
