import { useMemo, useState } from "react";
import { Button } from "@geoint/ui";
import { ArrowLeft, ChevronLeft, ChevronRight } from "lucide-react";
import { Badge, ErrorNote, Spinner, useLoad } from "@app/admin/ui";
import { fetchVersionXml, type History, type Target, type Version } from "./api";
import { changedRows, diffVersions, diffText, distanceText, moved, structureDiff, structureText, versionSummary, type ShapeDiff } from "./logic";
import { OutsideLink } from "./links";
import XmlCompare from "./XmlCompare";
import { ago } from "../osm";

export interface DetailState { h: History; past: number | null; now: number | null; diff: ShapeDiff; hasPast: boolean }
type Section = "tags" | "xml" | "versions";
type OpFilter = "CHANGED_ALL" | "ADDED" | "CHANGED" | "REMOVED" | "SAME";
export interface DetailNav { index: number; total: number; onPrev: (() => void) | null; onNext: (() => void) | null }
const OP_TONE = { ADDED: "ok", CHANGED: "warn", REMOVED: "bad", SAME: "neutral" } as const;
const OP_WORD = { ADDED: "Added", CHANGED: "Changed", REMOVED: "Removed", SAME: "Same" } as const;

/** One object, opened inside the map panel: its version history with any two versions picked as Past and Now, what changed tag by tag, the raw XML of both, and every version. The Difference and the Past and
 *  Now layers are on the main map (their switch is the bar at the top of the panel), so this view has no map of its own. */
export default function ObjectDetail({ target, state, loading, error, pastLoading = false, pastError = "", onRetryPast, onBack, onRetry, onPick, onChangeset, nav }: {
  target: Target; state: DetailState | null; loading: boolean; error: string; onBack: () => void; onRetry: () => void;
  /** The Past shape of a way or relation loads in the background (a historical query on OpenStreetMap's server): while it does, and if it fails, say so. */
  pastLoading?: boolean; pastError?: string; onRetryPast?: () => void;
  onPick: (pick: { past: number | null; now: number | null }) => void; onChangeset: (id: string) => void;
  /** Previous / next change in the list being browsed (the panel passes it when the change came from that list). */
  nav?: DetailNav | null;
}) {
  const [section, setSection] = useState<Section>("tags");
  const [op, setOp] = useState<OpFilter>("CHANGED_ALL");
  const h = state && state.h.osm_id === target.osm_id ? state.h : null;
  const byV = useMemo(() => new Map((h?.versions ?? []).map((v) => [v.v, v])), [h]);
  const past = state && state.past !== null ? byV.get(state.past) ?? null : null;
  const now = state && state.now !== null ? byV.get(state.now) ?? null : null;
  const rows = useMemo(() => (now ? diffVersions(past, now) : []), [past, now]);
  const counts = useMemo(() => ({ ADDED: rows.filter((r) => r.op === "ADDED").length, CHANGED: rows.filter((r) => r.op === "CHANGED").length, REMOVED: rows.filter((r) => r.op === "REMOVED").length, SAME: rows.filter((r) => r.op === "SAME").length }), [rows]);
  const shown = op === "CHANGED_ALL" ? changedRows(rows) : rows.filter((r) => r.op === op);
  const dist = past && now ? moved(past, now) : null;
  const newest = [...(h?.versions ?? [])].reverse();
  // the structure change (nodes / members added and removed) is read from the XML of the two versions: quick, so it is shown while the shape is still loading
  // only versions of THIS object (a stale state of the previously opened object would ask for a version that does not exist)
  const vPast = h && state && state.past != null && byV.has(state.past) ? state.past : null;
  const vNow = h && state && state.now != null && byV.has(state.now) ? state.now : null;
  const xmlA = useLoad(() => (target.type !== "node" && vPast != null ? fetchVersionXml(target.type, target.osm_id, vPast).then((x) => x.xml) : Promise.resolve(null)), [target.type, target.osm_id, vPast]);
  const xmlB = useLoad(() => (target.type !== "node" && vNow != null ? fetchVersionXml(target.type, target.osm_id, vNow).then((x) => x.xml) : Promise.resolve(null)), [target.type, target.osm_id, vNow]);
  const structure = xmlB.data ? structureDiff(vPast != null ? (xmlA.data ?? null) : null, xmlB.data) : null;
  const people = new Set((h?.versions ?? []).map((v) => v.user)).size;

  const card = (label: "Past" | "Now", v: Version | null) => (
    <div className={`rounded-lg border border-t-4 p-2.5 text-xs ${label === "Past" ? "border-t-amber-500" : "border-t-blue-500"}`}>
      <p className={`font-semibold uppercase tracking-wide ${label === "Past" ? "text-amber-600 dark:text-amber-400" : "text-blue-600 dark:text-blue-400"}`}>{label}</p>
      {v ? (
        <>
          <p className="text-sm font-medium">Version {v.v}{!v.visible && <Badge tone="bad" className="ms-2" icon={false}>Deleted</Badge>}</p>
          <p className="text-muted-foreground">{v.ts.replace("T", " ").slice(0, 16)} UTC · {ago(v.ts)}</p>
          <p>by <b>{v.user || "unknown"}</b>{v.changeset && <> · <button type="button" className="text-primary hover:underline" onClick={() => onChangeset(v.changeset)}>changeset {v.changeset}</button></>}</p>
          {v.comment && <p className="mt-1 italic text-muted-foreground">“{v.comment}”</p>}
        </>
      ) : <p className="text-muted-foreground">Nothing before this: the object was created here.</p>}
    </div>
  );

  return (
    <div className="space-y-3" data-testid="osm-object-detail">
      <div className="flex items-start gap-2">
        <Button size="icon" variant="ghost" className="h-8 w-8 shrink-0" onClick={onBack} aria-label="Back to the list"><ArrowLeft className="h-4 w-4" /></Button>
        <div className="min-w-0 flex-1">
          <p className="text-[10px] uppercase tracking-wide text-muted-foreground">Version history</p>
          <h3 className="truncate text-sm font-semibold">{target.name || `${target.type}/${target.osm_id}`}</h3>
          <p className="text-xs text-muted-foreground">{target.type}/{target.osm_id}{h && <> · {h.total_versions} version{h.total_versions === 1 ? "" : "s"} · {people} editor{people === 1 ? "" : "s"}</>}</p>
        </div>
        {nav && nav.total > 1 && (
          <div className="flex shrink-0 items-center gap-0.5" role="group" aria-label="Previous or next change">
            <Button size="icon" variant="outline" className="h-8 w-8" onClick={() => nav.onPrev?.()} disabled={!nav.onPrev} title="Previous change (←)" aria-label="Previous change"><ChevronLeft className="h-4 w-4" /></Button>
            <span className="min-w-[4.2rem] text-center text-[11px] tabular-nums text-muted-foreground" aria-live="polite">{nav.index >= 0 ? `${nav.index + 1} of ${nav.total.toLocaleString()}` : `${nav.total.toLocaleString()} changes`}</span>
            <Button size="icon" variant="outline" className="h-8 w-8" onClick={() => nav.onNext?.()} disabled={!nav.onNext} title="Next change (→)" aria-label="Next change"><ChevronRight className="h-4 w-4" /></Button>
          </div>
        )}
        {h && <OutsideLink href={h.url} className="text-xs">OpenStreetMap</OutsideLink>}
      </div>

      {loading && !h && <Spinner label="Reading the history from OpenStreetMap…" />}
      <ErrorNote error={error || null} onRetry={onRetry} />
      {h && h.mode === "recent" && <p role="status" className="rounded-md border border-amber-400/50 bg-amber-50 p-2 text-xs dark:bg-amber-950/30">This object has a very long history ({h.total_versions} versions). Only its latest {h.shown} are shown.</p>}

      {h && state && h.versions.length > 0 && (
        <>
          <div className="grid grid-cols-[1fr_auto_1fr] items-end gap-2 text-xs">
            <label className="font-medium text-amber-600 dark:text-amber-400">Past
              <select className="mt-0.5 h-8 w-full rounded-md border bg-background px-1 font-normal text-foreground" value={state.past ?? ""} onChange={(e) => onPick({ past: e.target.value === "" ? null : Number(e.target.value), now: state.now })}>
                <option value="">(none: its first version)</option>{h.versions.map((v) => <option key={v.v} value={v.v}>v{v.v} · {v.ts.slice(0, 10)} · {v.user}</option>)}</select></label>
            <span aria-hidden="true" className="pb-1.5 text-muted-foreground">→</span>
            <label className="font-medium text-blue-600 dark:text-blue-400">Now
              <select className="mt-0.5 h-8 w-full rounded-md border bg-background px-1 font-normal text-foreground" value={state.now ?? ""} onChange={(e) => onPick({ past: state.past, now: Number(e.target.value) })}>
                {h.versions.map((v) => <option key={v.v} value={v.v}>v{v.v} · {v.ts.slice(0, 10)} · {v.user}</option>)}</select></label>
          </div>
          <p className="text-sm font-medium" aria-live="polite">{loading ? "Loading the Now shape on the map…" : pastLoading ? "Now is on the map. Loading the Past shape to compare…" : pastError ? "The Past shape is not loaded, so there is no shape difference yet." : diffText(state.diff, state.hasPast)}</p>
          {structure && !(vPast != null && xmlA.loading) && <p className="text-xs text-muted-foreground" data-testid="osm-structure"><span className="font-medium text-foreground">Structure:</span> {structureText(structure)}</p>}
          {pastLoading && <p role="status" className="flex items-center gap-2 rounded-md border bg-muted/40 p-2 text-xs text-muted-foreground"><Spinner />OpenStreetMap's map server answers historical shapes slowly (up to a minute when it is busy). You can keep working: the tags, XML and versions below do not wait for it.</p>}
          {pastError && <p role="alert" className="flex flex-wrap items-center gap-2 rounded-md border border-amber-400/50 bg-amber-50 p-2 text-xs dark:bg-amber-950/30"><span className="min-w-0 flex-1">The Past shape could not be loaded{/capacity|busy|502|503|504|did not answer/i.test(pastError) ? ": OpenStreetMap's map server is busy (it is a shared public server)." : `: ${pastError}`}</span>{onRetryPast && <Button size="sm" variant="outline" className="h-7 px-2 text-xs" onClick={onRetryPast}>Try again</Button>}</p>}
          <div className="grid gap-2 sm:grid-cols-2">{card("Past", past)}{card("Now", now)}</div>

          <div role="tablist" aria-label="Detail" className="flex rounded-md border p-0.5 text-xs">
            {([["tags", "Tags"], ["xml", "XML compare"], ["versions", `All versions (${h.versions.length})`]] as const).map(([id, l]) => <button key={id} role="tab" type="button" aria-selected={section === id} onClick={() => setSection(id)} className={`flex-1 rounded px-2 py-1 ${section === id ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground"}`}>{l}</button>)}
          </div>

          {section === "tags" && now && (
            <div className="space-y-2">
              <div role="group" aria-label="Which tags to show" className="flex flex-wrap gap-1.5 text-xs">
                {([["CHANGED_ALL", "Changes", counts.ADDED + counts.CHANGED + counts.REMOVED], ["ADDED", "Added", counts.ADDED], ["CHANGED", "Modified", counts.CHANGED], ["REMOVED", "Removed", counts.REMOVED], ["SAME", "Unchanged", counts.SAME]] as const).map(([id, label, n]) => (
                  <button key={id} type="button" aria-pressed={op === id} onClick={() => setOp(id)} className={`rounded-full border px-2.5 py-0.5 ${op === id ? "border-primary bg-primary text-primary-foreground" : "hover:bg-accent"}`}>{label} <span className="tabular-nums opacity-80">{n}</span></button>
                ))}
              </div>
              <div className="overflow-x-auto rounded-lg border">
                <table className="w-full text-xs">
                  <thead><tr className="border-b text-left text-muted-foreground"><th className="px-2 py-1.5">Tag</th><th className="px-2 py-1.5 text-amber-600 dark:text-amber-400">Past</th><th className="px-2 py-1.5 text-blue-600 dark:text-blue-400">Now</th><th className="px-2 py-1.5"> </th></tr></thead>
                  <tbody>
                    {shown.length === 0 && <tr><td colSpan={4} className="px-2 py-3 text-center text-muted-foreground">No tag differs between these two versions{now.visible ? "" : " (the object was deleted)"}.</td></tr>}
                    {shown.map((r) => (
                      <tr key={r.key} className={`border-b last:border-0 ${r.op === "SAME" ? "" : r.op === "REMOVED" ? "bg-destructive/5" : r.op === "ADDED" ? "bg-emerald-500/5" : "bg-amber-500/5"}`}>
                        <td className="px-2 py-1 font-mono">{r.key}{now.sensitive_keys.includes(r.key) && r.op !== "SAME" && <Badge tone="bad" className="ms-1" icon={false}>Sensitive</Badge>}</td>
                        <td className={`px-2 py-1 font-mono ${r.op === "REMOVED" || r.op === "CHANGED" ? "line-through decoration-destructive/60" : ""}`}>{r.past ?? <span className="text-muted-foreground">-</span>}</td>
                        <td className="px-2 py-1 font-mono">{r.now ?? <span className="text-muted-foreground">-</span>}</td>
                        <td className="px-2 py-1"><Badge tone={OP_TONE[r.op]} icon={false}>{OP_WORD[r.op]}</Badge></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {past && now && past.lat !== null && now.lat !== null && <p className="text-xs"><span className="font-medium">Position:</span> {distanceText(dist)}{dist !== null && dist > 200 && <Badge tone="bad" className="ms-2" icon={false}>Over 200 m: raises an alert</Badge>}</p>}
            </div>
          )}
          {section === "xml" && vNow !== null && <XmlCompare key={`${vPast}-${vNow}`} kind={target.type} osmId={target.osm_id} past={vPast} now={vNow} />}
          {section === "versions" && (
            <ol className="space-y-2">
              {newest.map((v) => (
                <li key={v.v} className={`rounded-lg border p-2 text-xs ${v.v === state.now ? "border-blue-500 bg-blue-500/10" : v.v === state.past ? "border-amber-500 bg-amber-500/10" : ""}`}>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-sm font-semibold">v{v.v}</span><span className="text-muted-foreground">{v.ts.replace("T", " ").slice(0, 16)} · {ago(v.ts)}</span><span>{v.user}</span>
                    {v.hits.length > 0 && <Badge tone="bad" icon={false}>Sensitive</Badge>}{v.stored_in.length > 0 && <Badge tone="info" icon={false}>Known to GeoInt</Badge>}{!v.visible && <Badge tone="bad" icon={false}>Deleted</Badge>}
                    <span className="ms-auto flex gap-1">
                      <Button size="sm" variant={v.v === state.past ? "default" : "outline"} className={`h-6 px-2 text-[11px] ${v.v === state.past ? "bg-amber-500 text-black hover:bg-amber-500/90" : ""}`} onClick={() => onPick({ past: v.v, now: state.now })}>Past</Button>
                      <Button size="sm" variant={v.v === state.now ? "default" : "outline"} className={`h-6 px-2 text-[11px] ${v.v === state.now ? "bg-blue-500 text-white hover:bg-blue-500/90" : ""}`} onClick={() => onPick({ past: state.past, now: v.v })}>Now</Button>
                    </span>
                  </div>
                  <p className="mt-1 text-muted-foreground">{versionSummary(v)}</p>
                  {v.comment && <p className="mt-0.5 italic text-muted-foreground">“{v.comment}”</p>}
                </li>
              ))}
            </ol>
          )}
        </>
      )}
      {h && h.versions.length === 0 && <p className="text-sm text-muted-foreground">OpenStreetMap returned no versions for this object.</p>}
    </div>
  );
}
