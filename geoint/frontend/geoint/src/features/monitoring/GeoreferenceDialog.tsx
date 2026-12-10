import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Input } from "@geoint/ui";
import { Crosshair, Maximize2, Trash2, ZoomIn, ZoomOut } from "lucide-react";
import { Badge, ErrorNote, Field, useAction } from "../../admin/ui";
import { parseLatLon } from "@geoint/core";
import { bboxOf, outlineOfPlace, type AreaPlace } from "./areas";
import {
  addMapPoint, addPicturePoint, boxAround, cancelReplace, clearPoints, deletePair, emptyPoints, fitLevel, fitText, fitView, gcpsPayload, insidePicture, isClick, nextHint, numberOf, pairCount,
  panBy, pictureToScreen, readyText, replacePoint, screenToPicture, spreadWarning, worstFromMessage, worstPoint, zoomAt, MIN_POINTS, type GeorefReport, type PointsState, type View,
} from "./georef";
import { checkGeoreference } from "./uploads";
import { AreaMap, type MapMarker } from "./AreaMap";

/** Give a picture a position: click a spot you recognise on the picture, then the same spot on the map; repeat for at least 3 spots (4 or more is better).
 *  "Check the fit" asks the server how well the points agree; "Use these points" hands them back to the upload. */
export function GeoreferenceDialog({ file, place, onUse, onClose }: {
  file: File;
  place?: AreaPlace | null;
  onUse: (gcps: string, report: GeorefReport) => void;
  onClose: () => void;
}) {
  const [url, setUrl] = useState<string>("");
  const [size, setSize] = useState<{ w: number; h: number } | null>(null);
  const [broken, setBroken] = useState(false);
  const [points, setPoints] = useState<PointsState>(emptyPoints);
  const [view, setView] = useState<View>({ scale: 1, tx: 0, ty: 0 });
  const [report, setReport] = useState<{ payload: string; value: GeorefReport } | null>(null);
  const [goto, setGoto] = useState("");
  const [gotoProblem, setGotoProblem] = useState("");
  const placeBox = useMemo(() => bboxOf(place ? outlineOfPlace(place) : null), [place]);
  const [fit, setFit] = useState<{ box: [number, number, number, number] | null; key: number }>({ box: placeBox, key: placeBox ? 1 : 0 });
  const { busy, error, run, clearError } = useAction();
  const pane = useRef<HTMLDivElement | null>(null);
  const [paneEl, setPaneEl] = useState<HTMLDivElement | null>(null);       // the dialog content mounts through a portal: effects wait for the pane to exist
  const setPane = useCallback((el: HTMLDivElement | null) => { pane.current = el; setPaneEl(el); }, []);
  const fitted = useRef(1);
  const drag = useRef<{ lastX: number; lastY: number; startX: number; startY: number } | null>(null);

  useEffect(() => {
    const u = URL.createObjectURL(file);
    setUrl(u); setSize(null); setBroken(false); setPoints(emptyPoints()); setReport(null);
    return () => URL.revokeObjectURL(u);
  }, [file]);

  // imageOrientation "none" (on the picture below) shows the raw pixel layout the server reads, so a phone photo's EXIF turn cannot shift the clicked pixels
  const refit = (w = size?.w ?? 0, h = size?.h ?? 0) => {
    const rect = pane.current?.getBoundingClientRect();
    if (!rect || !w || !h) return;
    const v = fitView(rect.width, rect.height, w, h);
    fitted.current = v.scale;
    setView(v);
  };
  useEffect(() => { refit(); }, [size, paneEl]);               // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const el = paneEl;
    if (!el || typeof ResizeObserver === "undefined") return;
    const obs = new ResizeObserver(() => { if (size) { const rect = el.getBoundingClientRect(); fitted.current = fitView(rect.width, rect.height, size.w, size.h).scale; } });
    obs.observe(el);
    return () => obs.disconnect();
  }, [size, paneEl]);

  // wheel zoom needs a non-passive listener so the page does not scroll while zooming the picture
  useEffect(() => {
    const el = paneEl;
    if (!el) return;
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      const rect = el.getBoundingClientRect();
      setView((v) => zoomAt(v, e.clientX - rect.left, e.clientY - rect.top, e.deltaY < 0 ? 1.25 : 0.8, fitted.current));
    };
    el.addEventListener("wheel", wheel, { passive: false });
    return () => el.removeEventListener("wheel", wheel);
  }, [paneEl]);

  const payload = useMemo(() => gcpsPayload(points), [points]);
  const current = report && report.payload === payload ? report.value : null;     // a report belongs to the points it was made for
  const count = pairCount(points);
  const worst = current ? worstPoint(current) : worstFromMessage(error instanceof Error ? error.message : null);
  const level = current ? fitLevel(current) : null;
  const spread = size ? spreadWarning(points, size.w, size.h) : "";

  const onPointerDown = (e: React.PointerEvent) => {
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    drag.current = { lastX: e.clientX, lastY: e.clientY, startX: e.clientX, startY: e.clientY };
  };
  const onPointerMove = (e: React.PointerEvent) => {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.lastX, dy = e.clientY - d.lastY;
    d.lastX = e.clientX; d.lastY = e.clientY;
    if (dx || dy) setView((v) => panBy(v, dx, dy));
  };
  const onPointerUp = (e: React.PointerEvent) => {
    const d = drag.current;
    drag.current = null;
    if (!d || !size || !isClick(e.clientX - d.startX, e.clientY - d.startY)) return;
    const rect = pane.current!.getBoundingClientRect();
    const spot = insidePicture(screenToPicture(view, e.clientX - rect.left, e.clientY - rect.top), size.w, size.h);
    if (spot) { setPoints((s) => addPicturePoint(s, spot)); clearError(); }
  };
  const zoomBy = (factor: number) => { const rect = pane.current?.getBoundingClientRect(); if (rect) setView((v) => zoomAt(v, rect.width / 2, rect.height / 2, factor, fitted.current)); };

  const mapMarkers: MapMarker[] = useMemo(
    () => points.pairs.filter((p) => p.map).map((p) => ({ id: String(p.id), at: [p.map!.lon, p.map!.lat], label: String(numberOf(points, p.id)), tone: numberOf(points, p.id) === worst ? "bad" : "normal" })),
    [points, worst],
  );
  const goTo = () => {
    const parsed = parseLatLon(goto);
    if (!parsed) { setGotoProblem("Type a latitude and a longitude, for example 34.65, 78.59."); return; }
    setGotoProblem("");
    setFit((f) => ({ box: boxAround(parsed.lat, parsed.lon), key: f.key + 1 }));
  };
  const check = async () => {
    const r = await run(() => checkGeoreference([file], payload));
    if (r.ok) setReport({ payload, value: r.value });
  };
  const waiting = points.pairs.some((p) => p.picture && !p.map);

  return (
    <Dialog open onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent className="max-h-[94vh] max-w-6xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle><Crosshair className="mr-2 inline h-4 w-4" aria-hidden="true" />Georeference {file.name}</DialogTitle>
          <DialogDescription>Give the picture a position by matching it to the map. <strong>1</strong> Click a spot you can recognise on the picture. <strong>2</strong> Click the same spot on the map. Repeat for at least {MIN_POINTS} spots; 4 or more, spread near the corners, is better.</DialogDescription>
        </DialogHeader>

        <p role="status" aria-live="polite" className="rounded-md border bg-muted/40 px-3 py-2 text-sm" data-testid="georef-hint">{nextHint(points)}</p>

        <div className="grid gap-3 lg:grid-cols-2">
          <section aria-label="The picture" className="space-y-1">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-semibold">Picture {size ? <span className="font-normal text-muted-foreground">({size.w} × {size.h} pixels)</span> : null}</h3>
              <div className="flex gap-1">
                <Button type="button" size="sm" variant="outline" onClick={() => zoomBy(1.4)} aria-label="Zoom in"><ZoomIn className="h-4 w-4" /></Button>
                <Button type="button" size="sm" variant="outline" onClick={() => zoomBy(1 / 1.4)} aria-label="Zoom out"><ZoomOut className="h-4 w-4" /></Button>
                <Button type="button" size="sm" variant="outline" onClick={() => refit()} aria-label="Fit the whole picture"><Maximize2 className="h-4 w-4" /></Button>
              </div>
            </div>
            <div ref={setPane} className="relative h-72 touch-none select-none overflow-hidden rounded-md border bg-muted sm:h-96" style={{ cursor: "crosshair" }} data-testid="picture-pane"
              onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={() => { drag.current = null; }}>
              {url && !broken && (
                <img src={url} alt={`The picture ${file.name}, to be matched to the map`} draggable={false}
                  onLoad={(e) => setSize({ w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight })} onError={() => setBroken(true)}
                  style={{ position: "absolute", left: 0, top: 0, width: size?.w ?? "auto", height: size?.h ?? "auto", maxWidth: "none", transformOrigin: "0 0", transform: `translate(${view.tx}px, ${view.ty}px) scale(${view.scale})`, imageRendering: view.scale > 3 ? "pixelated" : "auto", imageOrientation: "none" }} />
              )}
              {size && points.pairs.filter((p) => p.picture).map((p) => {
                const at = pictureToScreen(view, p.picture!);
                const n = numberOf(points, p.id);
                const colour = n === worst ? "#dc2626" : p.map ? "#2563eb" : "#f59e0b";
                return <div key={p.id} aria-label={`Point ${n} on the picture`} style={{ position: "absolute", left: at.x - 11, top: at.y - 11, width: 22, height: 22, borderRadius: 9999, background: colour, color: "#fff", font: "600 12px/22px system-ui,sans-serif", textAlign: "center", border: "2px solid #fff", boxShadow: "0 1px 3px rgba(0,0,0,.5)", pointerEvents: "none" }}>{n}</div>;
              })}
              {broken && <p role="alert" className="p-4 text-sm text-destructive">Your browser cannot show this kind of file. Save the picture as a PNG or JPG and try again.</p>}
            </div>
            <p className="text-xs text-muted-foreground">Mouse wheel to zoom, drag to move, click to place a point. Zoom in for a precise spot.</p>
          </section>

          <section aria-label="The map" className="space-y-1">
            <h3 className="text-sm font-semibold">Map</h3>
            {!placeBox && (
              <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); goTo(); }}>
                <Field label="Go to latitude, longitude" error={gotoProblem || undefined} className="min-w-[14rem] flex-1">{(id) => <Input id={id} value={goto} onChange={(e) => setGoto(e.target.value)} placeholder="34.65, 78.59" inputMode="decimal" autoComplete="off" />}</Field>
                <Button type="submit" variant="outline" disabled={!goto.trim()}>Go</Button>
              </form>
            )}
            <AreaMap shapes={[]} markers={mapMarkers} drawing fit={fit} onPick={([lon, lat]) => { if (waiting || points.active?.side === "map") { setPoints((s) => addMapPoint(s, { lon, lat })); clearError(); } }} />
            <p className="text-xs text-muted-foreground">{waiting || points.active?.side === "map" ? "Click the same spot on the map." : "Place a point on the picture first; then click the same spot here."}</p>
          </section>
        </div>

        <section aria-label="Matched points" className="space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold">Matched points</h3>
            <div className="flex items-center gap-2">
              {points.active && <Button type="button" size="sm" variant="outline" onClick={() => setPoints((s) => cancelReplace(s))}>Cancel the move</Button>}
              <Button type="button" size="sm" variant="outline" onClick={() => { setPoints(clearPoints()); setReport(null); clearError(); }} disabled={points.pairs.length === 0}>Remove all</Button>
            </div>
          </div>
          <p className="text-sm" aria-live="polite" data-testid="georef-ready">{readyText(points)}</p>
          {spread && <p role="note" className="text-xs text-amber-700 dark:text-amber-400">{spread}</p>}
          {points.pairs.length > 0 && (
            <ul className="divide-y rounded-md border" aria-label="Matched points">
              {points.pairs.map((p) => {
                const n = numberOf(points, p.id);
                const entry = current?.per_point.find((x) => x.n === n);
                return (
                  <li key={p.id} className={`flex flex-wrap items-center gap-2 p-2 text-sm ${n === worst ? "bg-destructive/10" : ""}`} data-testid="point-row">
                    <strong className="w-16">Point {n}</strong>
                    <span className="min-w-[8rem] flex-1 text-xs text-muted-foreground">
                      Picture: {p.picture ? `${p.picture.px.toFixed(0)}, ${p.picture.py.toFixed(0)} px` : "not placed"} · Map: {p.map ? `${p.map.lat.toFixed(5)}, ${p.map.lon.toFixed(5)}` : "not placed"}
                      {entry ? ` · off by ${entry.error_px.toFixed(1)} px (${entry.error_m.toFixed(1)} m)` : ""}
                    </span>
                    {n === worst && <Badge tone="bad">Worst point</Badge>}
                    <Button type="button" size="sm" variant="ghost" onClick={() => setPoints((s) => replacePoint(s, p.id, "picture"))}>Move on picture</Button>
                    <Button type="button" size="sm" variant="ghost" onClick={() => setPoints((s) => replacePoint(s, p.id, "map"))} disabled={!p.map}>Move on map</Button>
                    <Button type="button" size="sm" variant="ghost" onClick={() => setPoints((s) => deletePair(s, p.id))} aria-label={`Delete point ${n}`}><Trash2 className="h-4 w-4" /></Button>
                  </li>
                );
              })}
            </ul>
          )}
        </section>

        <ErrorNote error={error} />
        {current && (
          <div role="status" className="space-y-1 rounded-md border p-3 text-sm" data-testid="georef-report">
            <p><Badge tone={level === "good" ? "ok" : level === "fair" ? "warn" : "bad"}>{level === "good" ? "Good fit" : level === "fair" ? "Fair fit" : "Poor fit"}</Badge> <span className="ml-1">{fitText(current)}</span></p>
            <p className="text-xs text-muted-foreground">The picture will cover {current.bounds[1].toFixed(4)}, {current.bounds[0].toFixed(4)} to {current.bounds[3].toFixed(4)}, {current.bounds[2].toFixed(4)}{Math.abs(current.rotation_deg) > 0.5 ? ` and is turned ${current.rotation_deg.toFixed(1)}°` : ""}.</p>
            {current.warnings.map((w) => <p key={w} className="text-xs text-amber-700 dark:text-amber-400">{w}</p>)}
          </div>
        )}

        <div className="flex flex-wrap justify-end gap-2">
          <Button type="button" variant="outline" onClick={onClose} disabled={busy}>Cancel</Button>
          <Button type="button" variant="outline" onClick={() => void check()} disabled={busy || count < MIN_POINTS || waiting} data-testid="georef-check">{busy ? "Checking…" : "Check the fit"}</Button>
          <Button type="button" onClick={() => current && onUse(payload, current)} disabled={busy || !current} data-testid="georef-use">Use these points</Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
