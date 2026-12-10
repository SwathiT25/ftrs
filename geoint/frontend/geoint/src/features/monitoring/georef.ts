/** The Georeferencer's plain logic: matched points between a picture and the map, screen <-> picture pixels, the payload the server fits, and the words for its report.
 *  No React and no map library in here, so all of it is unit-tested. Picture pixels are always the ORIGINAL picture's pixels, never screen pixels. */

export interface Pix { px: number; py: number }
export interface LngLat { lon: number; lat: number }
export interface Pair { id: number; picture: Pix | null; map: LngLat | null }
export type Side = "picture" | "map";
export interface PointsState { pairs: Pair[]; nextId: number; active: { id: number; side: Side } | null }

export const MIN_POINTS = 3;
export const GOOD_POINTS = 4;
export const emptyPoints = (): PointsState => ({ pairs: [], nextId: 1, active: null });

const isComplete = (p: Pair): p is Pair & { picture: Pix; map: LngLat } => p.picture !== null && p.map !== null;
export const completePairs = (s: PointsState) => s.pairs.filter(isComplete);
export const pairCount = (s: PointsState) => completePairs(s).length;
/** The number shown on the picture and on the map for a pair: its place in the list, so it stays 1, 2, 3 after a delete. */
export const numberOf = (s: PointsState, id: number): number => s.pairs.findIndex((p) => p.id === id) + 1;

/** A click on the picture: it replaces the picture point being re-placed, else the unfinished pair's picture point, else starts a new pair. */
export function addPicturePoint(s: PointsState, pt: Pix): PointsState {
  if (s.active && s.active.side === "picture") {
    return { ...s, active: null, pairs: s.pairs.map((p) => (p.id === s.active!.id ? { ...p, picture: pt } : p)) };
  }
  const open = s.pairs.find((p) => p.map === null);
  if (open) return { ...s, active: null, pairs: s.pairs.map((p) => (p.id === open.id ? { ...p, picture: pt } : p)) };
  return { pairs: [...s.pairs, { id: s.nextId, picture: pt, map: null }], nextId: s.nextId + 1, active: null };
}
/** A click on the map: it replaces the map point being re-placed, else completes the first pair that still waits for its map point. No pair waiting: nothing changes. */
export function addMapPoint(s: PointsState, ll: LngLat): PointsState {
  if (s.active && s.active.side === "map") {
    return { ...s, active: null, pairs: s.pairs.map((p) => (p.id === s.active!.id ? { ...p, map: ll } : p)) };
  }
  const waiting = s.pairs.find((p) => p.picture !== null && p.map === null);
  if (!waiting) return s;
  return { ...s, pairs: s.pairs.map((p) => (p.id === waiting.id ? { ...p, map: ll } : p)) };
}
export const deletePair = (s: PointsState, id: number): PointsState => ({ ...s, active: s.active?.id === id ? null : s.active, pairs: s.pairs.filter((p) => p.id !== id) });
/** "Move this point": the next click on that side replaces it. */
export const replacePoint = (s: PointsState, id: number, side: Side): PointsState => ({ ...s, active: { id, side } });
export const cancelReplace = (s: PointsState): PointsState => ({ ...s, active: null });
export const clearPoints = (): PointsState => emptyPoints();

/** Which click the guided flow wants next, in words. */
export function nextHint(s: PointsState): string {
  if (s.active) return s.active.side === "picture" ? `Click the new place of point ${numberOf(s, s.active.id)} on the picture.` : `Click the new place of point ${numberOf(s, s.active.id)} on the map.`;
  const waiting = s.pairs.find((p) => p.picture !== null && p.map === null);
  if (waiting) return `Now click the same spot on the map (point ${numberOf(s, waiting.id)}).`;
  return "Click a spot you can recognise on the picture (a crossroads, a building corner, a runway end).";
}
/** How many more pairs are needed, and the advice for the number already there. */
export function readyText(s: PointsState): string {
  const n = pairCount(s);
  if (n < MIN_POINTS) return `${n} of at least ${MIN_POINTS} matched points. Add ${MIN_POINTS - n} more (4 or more is better, spread near the corners of the picture).`;
  if (n === MIN_POINTS) return "3 matched points is the minimum; a fourth lets the fit be checked.";
  return `${n} matched points.`;
}
/** True when the picture points sit in one small part of the picture (less than a quarter of its width or height): the fit is then poor away from them. */
export function spreadWarning(s: PointsState, width: number, height: number): string {
  const pts = completePairs(s).map((p) => p.picture);
  if (pts.length < 3 || !width || !height) return "";
  const xs = pts.map((p) => p.px), ys = pts.map((p) => p.py);
  const spreadX = (Math.max(...xs) - Math.min(...xs)) / width, spreadY = (Math.max(...ys) - Math.min(...ys)) / height;
  return spreadX < 0.25 || spreadY < 0.25 ? "The points are close together. Spread them over the picture, ideally near its corners, or the position will be poor elsewhere." : "";
}

const round = (v: number, d: number) => Number(v.toFixed(d));
/** The JSON the server fits: [{px, py, lon, lat}] in original picture pixels, complete pairs only. */
export function gcpsPayload(s: PointsState): string {
  return JSON.stringify(completePairs(s).map((p) => ({ px: round(p.picture.px, 2), py: round(p.picture.py, 2), lon: round(p.map.lon, 7), lat: round(p.map.lat, 7) })));
}
export const gcpsCount = (json: string): number => { try { const v = JSON.parse(json); return Array.isArray(v) ? v.length : 0; } catch { return 0; } };

// ---------------------------------------------------------------------------------------------------- screen <-> picture
/** screen = picture * scale + (tx, ty), in CSS pixels inside the picture pane. */
export interface View { scale: number; tx: number; ty: number }
export const MIN_SCALE_FACTOR = 0.5;           // relative to the fitted scale
export const MAX_SCALE = 16;                   // screen pixels per picture pixel

export function fitView(paneW: number, paneH: number, picW: number, picH: number): View {
  if (!paneW || !paneH || !picW || !picH) return { scale: 1, tx: 0, ty: 0 };
  const scale = Math.min(paneW / picW, paneH / picH);
  return { scale, tx: (paneW - picW * scale) / 2, ty: (paneH - picH * scale) / 2 };
}
export const screenToPicture = (v: View, sx: number, sy: number): Pix => ({ px: (sx - v.tx) / v.scale, py: (sy - v.ty) / v.scale });
export const pictureToScreen = (v: View, p: Pix): { x: number; y: number } => ({ x: p.px * v.scale + v.tx, y: p.py * v.scale + v.ty });
/** A point inside the picture (with a pixel of slack at the edges), or null when the click was beside it. */
export function insidePicture(p: Pix, picW: number, picH: number): Pix | null {
  return p.px >= -0.5 && p.py >= -0.5 && p.px <= picW + 0.5 && p.py <= picH + 0.5 ? { px: Math.min(picW, Math.max(0, p.px)), py: Math.min(picH, Math.max(0, p.py)) } : null;
}
/** Zoom by `factor` keeping the picture spot under (sx, sy) where it is. The scale stays between half the fitted scale and MAX_SCALE. */
export function zoomAt(v: View, sx: number, sy: number, factor: number, fittedScale: number): View {
  const scale = Math.min(MAX_SCALE, Math.max(fittedScale * MIN_SCALE_FACTOR, v.scale * factor));
  if (scale === v.scale) return v;
  const anchor = screenToPicture(v, sx, sy);
  return { scale, tx: sx - anchor.px * scale, ty: sy - anchor.py * scale };
}
export const panBy = (v: View, dx: number, dy: number): View => ({ ...v, tx: v.tx + dx, ty: v.ty + dy });
/** A pointer that moved less than this many pixels between press and release is a click, not a drag. */
export const CLICK_SLOP = 4;
export const isClick = (dx: number, dy: number): boolean => Math.hypot(dx, dy) < CLICK_SLOP;

// ------------------------------------------------------------------------------------------------------ the server's report
export interface GeorefReport {
  ok?: boolean;
  points: number;
  rmse_m: number;
  rmse_px: number;
  per_point: { n: number; error_m: number; error_px: number }[];
  gsd_m: number;
  rotation_deg: number;
  bounds: [number, number, number, number];
  warnings: string[];
  width: number;
  height: number;
  max_rmse_px: number;
}
/** The number of the worst point of a report, or null with no points. */
export function worstPoint(report: Pick<GeorefReport, "per_point"> | null | undefined): number | null {
  const pts = report?.per_point ?? [];
  if (!pts.length) return null;
  return pts.reduce((a, b) => (b.error_px > a.error_px ? b : a)).n;
}
/** The server names the worst point in a refusal ("... point 3 is the worst. Match it again."): its number, or null. */
export function worstFromMessage(message: string | null | undefined): number | null {
  const m = /point (\d+) is the worst/i.exec(message ?? "");
  return m ? Number(m[1]) : null;
}
export type FitLevel = "good" | "fair" | "poor";
/** good: well inside the limit; fair: inside it but worth a look; poor: at or past it. */
export function fitLevel(report: Pick<GeorefReport, "rmse_px" | "max_rmse_px">): FitLevel {
  const limit = report.max_rmse_px || 3;
  return report.rmse_px <= limit / 3 ? "good" : report.rmse_px <= limit ? "fair" : "poor";
}
export function fitText(r: GeorefReport): string {
  const size = r.gsd_m < 1 ? `${(r.gsd_m * 100).toFixed(0)} cm` : `${r.gsd_m.toFixed(1)} m`;
  return `The points agree to about ${r.rmse_px.toFixed(1)} picture pixels (${r.rmse_m.toFixed(1)} m). One picture pixel is about ${size} on the ground.`;
}
/** What the upload dialog says once points are accepted. */
export function positionFromPointsText(n: number, rmsePx: number): string {
  return `Position from ${n} matched point${n === 1 ? "" : "s"} (about ${rmsePx.toFixed(1)} px error)`;
}
/** A box around a latitude / longitude the person typed, for the map to fly to (about 1.5 km each way). */
export function boxAround(lat: number, lon: number, halfDeg = 0.015): [number, number, number, number] {
  return [lon - halfDeg, lat - halfDeg, lon + halfDeg, lat + halfDeg];
}
