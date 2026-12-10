import { useEffect, useMemo, useState } from "react";
import { Button, Input } from "@geoint/ui";
import { ArrowLeft, Check, Play, RotateCcw, X } from "lucide-react";
import { Badge, Card, EmptyState, ErrorNote, Section, Spinner, TableScroll, useAction, useLoad } from "@app/admin/ui";
import { useCan } from "@app/access/SessionContext";
import { AreaMap } from "@app/features/monitoring/AreaMap";
import { bboxOf, outlineOfPlace, type AreaPlace, type DrawnShape } from "@app/features/monitoring/areas";
import { call } from "../../../lib/api";
import { boxesBounds, confidenceText, countNow, detectionShapes, fetchRun, fetchRuns, isRunning, reviewDetection, runStatusText, timeline, visibleText, type Detection, type FlightRun } from "./flight";

/** One place: the count over time, the boxes of the chosen count on a satellite map, and a confirm / reject button for each box. */
export function PlaceAircraft({ locationId, name, initialRun, onBack }: { locationId: number; name: string; initialRun: string; onBack: () => void }) {
  const canRun = useCan("geoint.scan.run");
  const canReview = useCan("geoint.changes.review");
  const act = useAction();
  const [runId, setRunId] = useState(initialRun);
  const [date, setDate] = useState("");
  const [fit, setFit] = useState<{ box: [number, number, number, number] | null; key: number }>({ box: null, key: 0 });
  const place = useLoad(() => call<AreaPlace>(`/fortress/locations/${locationId}`), [locationId]);
  const runs = useLoad(() => fetchRuns(locationId), [locationId], 4000);       // polls while a count may be running
  const list: FlightRun[] = runs.data ?? [];
  const chosen = runId || list.find((r) => r.status === "completed")?.flight_run_id || "";
  const detail = useLoad(() => (chosen ? fetchRun(chosen) : Promise.resolve(null)), [chosen, list.length, list.find((r) => r.flight_run_id === chosen)?.finished_at ?? ""]);
  const dets: Detection[] = detail.data?.detections ?? [];
  const run = detail.data?.run ?? null;
  const chart = useMemo(() => timeline(list), [list]);

  const shapes: DrawnShape[] = useMemo(() => {
    const outline = place.data ? outlineOfPlace(place.data) : null;
    return [...(outline ? [{ id: "place", geometry: outline, tone: "chosen" as const }] : []), ...detectionShapes(dets)];
  }, [place.data, dets]);
  useEffect(() => {
    const own = boxesBounds(dets) ?? (place.data ? bboxOf(outlineOfPlace(place.data)) : null);
    if (own) setFit((f) => ({ box: own, key: f.key + 1 }));
  }, [chosen, detail.data, place.data]);                                         // eslint-disable-line react-hooks/exhaustive-deps

  const mark = async (d: Detection, review: Detection["review"]) => { const r = await act.run(() => reviewDetection(d.detection_id, review)); if (r.ok) { detail.reload(); runs.reload(); } };
  const count = async (force: boolean) => { const r = await act.run(() => countNow(locationId, date || undefined, force)); if (r.ok) { setRunId(""); runs.reload(); } };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="outline" size="sm" onClick={onBack}><ArrowLeft className="me-1 h-4 w-4" aria-hidden="true" />All places</Button>
        <h2 className="text-lg font-semibold">{name}</h2>
        {isRunning(list) && <Badge tone="info">Counting…</Badge>}
        <span className="grow" />
        {canRun && <>
          <label className="text-xs">Picture date<Input className="ms-2 inline-block w-40" type="date" value={date} onChange={(e) => setDate(e.target.value)} aria-label="Picture date (empty = the latest picture)" /></label>
          <Button size="sm" onClick={() => void count(false)} disabled={act.busy || isRunning(list)}><Play className="me-1 h-4 w-4" aria-hidden="true" />Count now</Button>
          <Button size="sm" variant="outline" onClick={() => void count(true)} disabled={act.busy || isRunning(list)} title="Count again and replace the earlier count of that date">Count again</Button>
        </>}
      </div>
      <ErrorNote error={act.error ?? runs.error ?? detail.error} />

      <div className="grid gap-5 lg:grid-cols-[1fr_22rem]">
        <div className="space-y-3">
          <AreaMap shapes={shapes} fit={fit} className="h-80 sm:h-[26rem]" />
          {run && (
            <div className="rounded-md border p-3 text-sm" aria-live="polite">
              <div className="flex flex-wrap items-center gap-2"><strong>{run.picture_date}</strong><Badge tone={run.status === "completed" ? "ok" : run.status === "running" ? "info" : "bad"}>{runStatusText(run)}</Badge>
                <span className="text-muted-foreground">{run.source === "manual" ? "counted by hand" : "counted by the daily scan"} · {run.model ?? "?"} {run.model_version ?? ""}</span></div>
              <p className="mt-1 text-muted-foreground">{visibleText(run.visible_percent)}. Red boxes are aircraft, amber ones lie under cloud, green ones were confirmed. The map shows sharper imagery than the scan picture, so a box can look small against it.</p>
              {run.gaps.length > 0 && <p className="mt-1 text-xs text-destructive">{run.gaps.join("; ")}</p>}
            </div>
          )}
        </div>

        <div className="space-y-4">
          <Section title="Count over time">
            {chart.points.length === 0 ? <p className="text-sm text-muted-foreground">No finished count yet.</p> : (
              <Card><div className="p-3">
                <svg viewBox="0 0 240 48" className="h-14 w-full" role="img" aria-label={`Aircraft count over time, latest ${chart.points[chart.points.length - 1].count}`}>
                  <path d={chart.path} fill="none" stroke="currentColor" strokeWidth="1.5" className="text-primary" />
                  {chart.points.map((p) => <circle key={p.date} cx={p.x} cy={p.y} r="3" className={p.clear ? "fill-primary" : "fill-background stroke-amber-500"} strokeWidth="1.5"><title>{`${p.date}: ${p.count}${p.clear ? "" : " (cloudy, may be low)"}`}</title></circle>)}
                </svg>
                <p className="text-xs text-muted-foreground">Hollow points: cloudy pictures, the real count may be higher.</p>
              </div></Card>
            )}
          </Section>
          <Section title="Counts">
            {runs.loading && !runs.data && <Spinner />}
            {list.length === 0 && runs.data && <EmptyState title="No count yet" hint="The daily scan counts this place once it is switched on, or press Count now." />}
            <ul className="max-h-60 space-y-1 overflow-y-auto" aria-label="Counts of this place">
              {list.map((r) => (
                <li key={r.flight_run_id}><button type="button" aria-pressed={r.flight_run_id === chosen} onClick={() => setRunId(r.flight_run_id)}
                  className={`flex w-full items-center justify-between gap-2 rounded-md border px-2 py-1.5 text-start text-sm ${r.flight_run_id === chosen ? "border-primary bg-primary/5" : "hover:bg-accent"}`}>
                  <span>{r.picture_date}</span><span className="text-xs text-muted-foreground">{runStatusText(r)}</span></button></li>
              ))}
            </ul>
          </Section>
        </div>
      </div>

      {run && (
        <Section title="Aircraft found" description={dets.length ? `${dets.length} box${dets.length === 1 ? "" : "es"}; rejected ones leave the count.` : undefined}>
          {dets.length === 0 ? <p className="text-sm text-muted-foreground">{run.status === "completed" ? "None found in this picture." : "Nothing to show."}</p> : (
            <TableScroll>
              <table className="w-full text-sm">
                <thead><tr><th className="px-3 text-start">#</th><th className="px-3 text-start">Confidence</th><th className="px-3 text-start">Position</th><th className="px-3 text-start">State</th>{canReview && <th className="px-3 text-start">Review</th>}</tr></thead>
                <tbody>
                  {dets.map((d, i) => (
                    <tr key={d.detection_id} className={d.review === "rejected" ? "opacity-50" : ""}>
                      <td className="px-3 py-2">{i + 1}</td><td className="px-3 py-2 tabular-nums">{confidenceText(d.confidence)}</td>
                      <td className="px-3 py-2 text-xs">{d.lat != null && d.lon != null ? `${d.lat.toFixed(5)}, ${d.lon.toFixed(5)}` : "no position"}</td>
                      <td className="px-3 py-2">{d.review === "confirmed" ? <Badge tone="ok">Confirmed</Badge> : d.review === "rejected" ? <Badge tone="neutral">Rejected</Badge> : d.in_cloud ? <Badge tone="warn">Under cloud</Badge> : <Badge tone="info">Found</Badge>}</td>
                      {canReview && <td className="px-3 py-2"><div className="flex gap-1">
                        <Button size="sm" variant="outline" aria-label={`Confirm aircraft ${i + 1}`} disabled={act.busy || d.review === "confirmed"} onClick={() => void mark(d, "confirmed")}><Check className="h-4 w-4" aria-hidden="true" /></Button>
                        <Button size="sm" variant="outline" aria-label={`Reject aircraft ${i + 1}`} disabled={act.busy || d.review === "rejected"} onClick={() => void mark(d, "rejected")}><X className="h-4 w-4" aria-hidden="true" /></Button>
                        {d.review !== "" && <Button size="sm" variant="outline" aria-label={`Undo the review of aircraft ${i + 1}`} disabled={act.busy} onClick={() => void mark(d, "")}><RotateCcw className="h-4 w-4" aria-hidden="true" /></Button>}
                      </div></td>}
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableScroll>
          )}
        </Section>
      )}
    </div>
  );
}
