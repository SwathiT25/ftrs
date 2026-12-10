import { useState } from "react";
import { Button } from "@geoint/ui";
import { ArrowLeft, Copy, Download, History } from "lucide-react";
import { Badge, ErrorNote, Spinner, useLoad } from "@app/admin/ui";
import { fetchChangeset, type ChangesetObject } from "./api";
import { changeCounts, saveText } from "./logic";
import { ago } from "../osm";
import type { Target } from "./api";
import { OutsideLink } from "./links";

const ACTION_TONE = { create: "ok", modify: "warn", delete: "bad" } as const;
const ACTION_WORD = { create: "Created", modify: "Modified", delete: "Deleted" } as const;
const osm = (path: string) => `https://www.openstreetmap.org/${path}`;

/** One changeset (a mapping session) from OpenStreetMap: who, with what editor and comment, how big, the discussion, every object it touched, and the raw osmChange XML to read or save. */
export default function ChangesetPanel({ id, onClose, onOpenObject }: { id: string; onClose: () => void; onOpenObject: (t: Target) => void }) {
  const cs = useLoad(() => fetchChangeset(id), [id]);
  const [showXml, setShowXml] = useState(false);
  const [copied, setCopied] = useState(false);
  const [filter, setFilter] = useState<"all" | ChangesetObject["action"]>("all");
  const c = cs.data;
  const objs = (c?.objects ?? []).filter((o) => filter === "all" || o.action === filter);
  const stored = new Set((c?.stored ?? []).map((s) => `${s.type}/${s.osm_id}`));
  const copy = async () => { if (!c) return; try { await navigator.clipboard.writeText(c.xml); setCopied(true); setTimeout(() => setCopied(false), 1500); } catch { /* the clipboard may be blocked: the file download still works */ } };

  return (
    <div className="space-y-4" data-testid="osm-changeset-detail">
      <div className="flex items-start gap-2">
        <Button variant="ghost" size="icon" className="h-8 w-8 shrink-0" onClick={onClose} aria-label="Back"><ArrowLeft className="h-4 w-4" aria-hidden="true" /></Button>
        <div className="min-w-0 flex-1">
          <p className="text-[10px] uppercase tracking-wide text-muted-foreground">Changeset</p>
          <h3 className="truncate text-sm font-semibold">#{id}{c?.comment ? <span className="ms-2 font-normal text-muted-foreground">“{c.comment}”</span> : null}</h3>
          {c && <p className="text-xs text-muted-foreground">by <b>{c.user}</b>{c.created_at && <> · {c.created_at.replace("T", " ").slice(0, 16)} UTC ({ago(c.created_at)})</>}{c.open && <Badge tone="warn" className="ms-2" icon={false}>Still open</Badge>}</p>}
        </div>
        <OutsideLink href={osm(`changeset/${id}`)} className="text-xs">OpenStreetMap</OutsideLink>
      </div>
      <div className="space-y-4">
          {cs.loading && !c && <Spinner label="Reading the changeset from OpenStreetMap…" />}
          <ErrorNote error={cs.error} onRetry={cs.reload} />
          {c?.note && <p role="status" className="rounded-md border border-amber-400/50 bg-amber-50 p-3 text-sm dark:bg-amber-950/30">{c.note}</p>}
          {c && (
            <>
              <section aria-label="Summary" className="grid grid-cols-3 gap-2">
                {changeCounts(c.counts).map((k) => (
                  <div key={k.action} className="rounded-lg border p-3">
                    <p className="text-xs uppercase tracking-wide text-muted-foreground">{k.word}</p>
                    <p className="text-2xl font-semibold tabular-nums">{k.total.toLocaleString()}</p>
                    <p className="text-xs text-muted-foreground">{k.detail || "none"}</p>
                  </div>
                ))}
              </section>

              <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-1 rounded-lg border p-3 text-sm">
                <dt className="text-muted-foreground">Editor software</dt><dd>{c.editor || "not stated"}</dd>
                <dt className="text-muted-foreground">Source</dt><dd>{c.source || "not stated"}</dd>
                {c.imagery && <><dt className="text-muted-foreground">Imagery used</dt><dd>{c.imagery}</dd></>}
                <dt className="text-muted-foreground">Closed</dt><dd>{c.closed_at ? c.closed_at.replace("T", " ").slice(0, 16) + " UTC" : "not yet"}</dd>
                <dt className="text-muted-foreground">Area</dt><dd>{c.bbox ? `${c.bbox[0].toFixed(3)}, ${c.bbox[1].toFixed(3)} to ${c.bbox[2].toFixed(3)}, ${c.bbox[3].toFixed(3)}` : "none"}</dd>
                <dt className="text-muted-foreground">Seen by GeoInt</dt><dd>{c.stored.length ? `${c.stored.length} edit${c.stored.length === 1 ? "" : "s"} in your watched areas${c.stored.some((s) => s.hits.length) ? ", some sensitive" : ""}` : "none in your watched areas"}</dd>
              </dl>

              {c.discussion.length > 0 && (
                <section aria-label="Discussion" className="space-y-2">
                  <h3 className="text-sm font-semibold">Discussion ({c.comments_count})</h3>
                  {c.discussion.map((d, i) => <p key={i} className="rounded-md border p-2 text-sm"><b>{d.user}</b> <span className="text-xs text-muted-foreground">{d.date.slice(0, 16).replace("T", " ")}</span><span className="block">{d.text}</span></p>)}
                </section>
              )}

              <section aria-label="Objects">
                <div className="mb-2 flex flex-wrap items-center gap-2">
                  <h3 className="text-sm font-semibold">Objects touched ({c.total.toLocaleString()})</h3>
                  <div role="group" aria-label="Filter by action" className="ms-auto flex gap-1">
                    {(["all", "create", "modify", "delete"] as const).map((k) => <button key={k} type="button" aria-pressed={filter === k} onClick={() => setFilter(k)} className={`rounded-full border px-3 py-0.5 text-xs ${filter === k ? "border-primary bg-primary text-primary-foreground" : "hover:bg-accent"}`}>{k === "all" ? "All" : ACTION_WORD[k]}</button>)}
                  </div>
                </div>
                {c.objects_capped && <p className="mb-2 text-xs text-muted-foreground">Showing the first {c.objects.length} of {c.total.toLocaleString()}. The XML below (or its download) has all of them.</p>}
                <div className="max-h-72 overflow-auto rounded-lg border">
                  <table className="w-full text-sm">
                    <thead><tr className="border-b text-left text-xs text-muted-foreground"><th className="px-3 py-2">Action</th><th className="px-3 py-2">Object</th><th className="px-3 py-2">Name</th><th className="px-3 py-2"><span className="sr-only">History</span></th></tr></thead>
                    <tbody>
                      {objs.length === 0 && <tr><td colSpan={4} className="px-3 py-4 text-center text-muted-foreground">No objects.</td></tr>}
                      {objs.map((o) => (
                        <tr key={`${o.action}${o.type}${o.id}${o.version}`} className="border-b last:border-0">
                          <td className="px-3 py-1.5"><Badge tone={ACTION_TONE[o.action]} icon={false}>{ACTION_WORD[o.action]}</Badge></td>
                          <td className="px-3 py-1.5"><button type="button" className="text-primary hover:underline" onClick={() => onOpenObject({ type: o.type, osm_id: o.id, name: o.name || undefined, version: o.version })}>{o.type}/{o.id}</button> <span className="text-xs text-muted-foreground">v{o.version}</span>{stored.has(`${o.type}/${o.id}`) && <Badge tone="info" className="ms-2" icon={false}>In your areas</Badge>}</td>
                          <td className="px-3 py-1.5">{o.name || <span className="text-muted-foreground">-</span>}</td>
                          <td className="px-3 py-1.5 text-end"><Button size="sm" variant="outline" className="h-7 px-2 text-xs" onClick={() => onOpenObject({ type: o.type, osm_id: o.id, name: o.name || undefined, version: o.version })}><History className="me-1 h-3.5 w-3.5" aria-hidden="true" />History</Button></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>

              <section aria-label="osmChange XML" className="space-y-2">
                <div className="flex flex-wrap items-center gap-2">
                  <h3 className="text-sm font-semibold">osmChange XML <span className="font-normal text-muted-foreground">({(c.xml_bytes / 1024).toFixed(1)} KB)</span></h3>
                  <span className="ms-auto flex gap-1">
                    <Button size="sm" variant="outline" onClick={() => setShowXml(!showXml)} disabled={!c.xml}>{showXml ? "Hide" : "Show"} XML</Button>
                    <Button size="sm" variant="outline" onClick={() => void copy()} disabled={!c.xml}><Copy className="me-1 h-3.5 w-3.5" aria-hidden="true" />{copied ? "Copied" : "Copy"}</Button>
                    <Button size="sm" variant="outline" onClick={() => saveText(`changeset_${c.id}.osc`, c.xml)} disabled={!c.xml}><Download className="me-1 h-3.5 w-3.5" aria-hidden="true" />Save .osc</Button>
                  </span>
                </div>
                {c.xml_cut && <p className="text-xs text-muted-foreground">The file is long: the first part is shown and saved. The complete file is at <OutsideLink href={`https://api.openstreetmap.org/api/0.6/changeset/${c.id}/download`}>api.openstreetmap.org</OutsideLink>.</p>}
                {showXml && <pre className="max-h-96 overflow-auto rounded-lg border bg-muted/40 p-3 font-mono text-xs">{c.xml}</pre>}
              </section>
            </>
          )}
      </div>
    </div>
  );
}
