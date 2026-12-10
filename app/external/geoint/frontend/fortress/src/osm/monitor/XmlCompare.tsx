import { useMemo, useState } from "react";
import { Button } from "@geoint/ui";
import { Download } from "lucide-react";
import { ErrorNote, Spinner, useLoad } from "@app/admin/ui";
import { fetchSnapshot, fetchVersionXml, type Snapshot, type VersionXml } from "./api";
import { xmlChangedOnly, xmlDiff, type XmlLine } from "./logic";

const LINE_TONE: Record<XmlLine["op"], string> = { same: "", add: "bg-emerald-500/15", del: "bg-destructive/15" };
const MARK: Record<XmlLine["op"], string> = { same: " ", add: "+", del: "-" };

function XmlDiff({ past, now, pastLabel, nowLabel, pastVersion, nowVersion }: { past: Snapshot | null; now: Snapshot | null; pastLabel: string; nowLabel: string; pastVersion: number | null; nowVersion: number }) {
  const [only, setOnly] = useState(true);
  const lines = useMemo(() => xmlDiff(past?.xml ?? "", now?.xml ?? ""), [past, now]);
  const rows = useMemo(() => (only ? xmlChangedOnly(lines, 2) : lines), [lines, only]);
  const changed = lines.filter((l) => l.op !== "same").length;
  const saveGeoJson = async (kind: string, osmId: number, version: number | null, label: string) => {
    const snap = await fetchSnapshot(kind, osmId, undefined, version ?? undefined);
    const fc = {
      type: "FeatureCollection",
      features: (snap.features ?? []).map((f: any) => ({
        type: "Feature",
        geometry: f.geometry,
        properties: { ...(snap.tags ?? {}), osm_type: snap.kind, osm_id: snap.osm_id, version: snap.version ?? version, snapshot_at: snap.at ?? null, role: f.properties?.role },
      })),
    };
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([JSON.stringify(fc, null, 2)], { type: "application/geo+json" }));
    a.download = `osm-${kind}-${osmId}-${label}.geojson`;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 60_000);
  };
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
        <span><span className="rounded bg-amber-500/15 px-1.5 py-0.5 font-mono font-medium text-amber-600 dark:text-amber-400">Past {pastLabel}</span> <span className="font-mono text-destructive">(− red)</span> · <span className="rounded bg-blue-500/15 px-1.5 py-0.5 font-mono font-medium text-blue-600 dark:text-blue-400">Now {nowLabel}</span> <span className="font-mono text-emerald-600">(+ green)</span> · {changed} line{changed === 1 ? "" : "s"} differ</span>
        <label className="ms-auto flex items-center gap-2"><input type="checkbox" checked={only} onChange={(e) => setOnly(e.target.checked)} />Changed lines only</label>
        <Button size="sm" variant="outline" className="h-7 px-2 text-xs" disabled={!past} onClick={() => void saveGeoJson(past?.kind ?? "node", past?.osm_id ?? 0, pastVersion, "past")}><Download className="me-1 h-3 w-3" aria-hidden="true" />Past GeoJSON</Button>
        <Button size="sm" variant="outline" className="h-7 px-2 text-xs" disabled={!now} onClick={() => void saveGeoJson(now?.kind ?? "node", now?.osm_id ?? 0, nowVersion, "now")}><Download className="me-1 h-3 w-3" aria-hidden="true" />Now GeoJSON</Button>
      </div>
      <div className="max-h-96 overflow-auto rounded-md border bg-muted/20 font-mono text-xs" role="region" aria-label="XML of the two versions, line by line" tabIndex={0}>
        {rows.length === 0 && <p className="p-4 text-center text-muted-foreground">The XML of the two versions is identical.</p>}
        {rows.map((l, i) => l === null
          ? <div key={i} className="select-none bg-muted/60 px-3 py-0.5 text-center text-muted-foreground">…</div>
          : <div key={i} className={`flex whitespace-pre ${LINE_TONE[l.op]}`}><span className="w-10 shrink-0 select-none px-1 text-end text-muted-foreground">{l.past ?? ""}</span><span className="w-10 shrink-0 select-none px-1 text-end text-muted-foreground">{l.now ?? ""}</span><span className="w-4 shrink-0 select-none text-center">{MARK[l.op]}</span><span>{l.text}</span></div>)}
      </div>
      {(past?.xml_cut || now?.xml_cut) && <p className="text-xs text-muted-foreground">The XML is long: the first part is shown. The download is cut the same way.</p>}
    </div>
  );
}

/** An exact version's XML from the OSM API, shaped like a snapshot so the line-by-line comparison can read it. */
const asXml = (v: VersionXml): Snapshot => ({ kind: v.kind, osm_id: v.osm_id, at: null, found: v.found, detail: "geom", note: v.note, tags: {}, features: [], points: 0, xml: v.xml, xml_bytes: v.xml_bytes, xml_cut: v.xml_cut });


/** The raw OSM XML of two exact versions of one object, compared line by line (what nodes or members were added or removed, which tags changed). Read straight from the OSM API: it answers at once. */
export default function XmlCompare({ kind, osmId, past, now }: { kind: string; osmId: number; past: number | null; now: number }) {
  const a = useLoad<Snapshot | null>(() => (past !== null ? fetchVersionXml(kind, osmId, past).then(asXml) : Promise.resolve(null)), [kind, osmId, past]);
  const b = useLoad<Snapshot | null>(() => fetchVersionXml(kind, osmId, now).then(asXml), [kind, osmId, now]);
  const loading = (a.loading && !a.data) || (b.loading && !b.data);
  const note = b.data?.note || a.data?.note;
  return (
    <div className="space-y-2">
      {loading && <Spinner label="Reading both versions from OpenStreetMap…" />}
      <ErrorNote error={a.error || b.error} onRetry={() => { a.reload(); b.reload(); }} />
      {note && <p role="status" className="rounded-md border border-amber-400/50 bg-amber-50 p-2 text-xs dark:bg-amber-950/30">{note}</p>}
      {!loading && !a.error && !b.error && <XmlDiff past={a.data ?? null} now={b.data ?? null} pastLabel={past !== null ? `v${past}` : "(none)"} nowLabel={`v${now}`} pastVersion={past} nowVersion={now} />}
    </div>
  );
}
