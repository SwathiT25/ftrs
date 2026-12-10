/** Plain logic for the monitoring tools on the main map: the password rule, where the map flies after a save, the state of an area being drawn on the map, and the blink of the new outline. No React and no map library in here, so all of it is unit-tested. */
import { bboxOfMany, canFinish, type PolygonGeometry, type Pt } from "./areas";

// ------------------------------------------------------------------------------------------------------------- the password
/** A limited person (one whose places are a given list) confirms their password before saving; an unrestricted person and access-off do not need to. */
export function needsPassword(session: { allowedLocationIds: number[] | null } | null | undefined): boolean {
  return Boolean(session) && session!.allowedLocationIds !== null;
}

// ------------------------------------------------------------------------------------------------- where the map flies
export type Box = [number, number, number, number];                 // west, south, east, north
const MIN_SPAN = 0.0008;                                            // about 90 m: a tiny area still gets a sensible view
export function validBox(value: unknown): Box | null {
  if (!Array.isArray(value) || value.length < 4) return null;
  const [w, s, e, n] = value.slice(0, 4).map(Number);
  if (![w, s, e, n].every(Number.isFinite) || w >= e || s >= n || w < -180 || e > 180 || s < -90 || n > 90) return null;
  return [w, s, e, n];
}
/** The box to fly to, widened when it is tiny, as the corner pair MapLibre's fitBounds takes. */
export function fitBounds(value: unknown): [[number, number], [number, number]] | null {
  const box = validBox(value);
  if (!box) return null;
  let [w, s, e, n] = box;
  if (e - w < MIN_SPAN) { const c = (w + e) / 2; w = c - MIN_SPAN / 2; e = c + MIN_SPAN / 2; }
  if (n - s < MIN_SPAN) { const c = (s + n) / 2; s = c - MIN_SPAN / 2; n = c + MIN_SPAN / 2; }
  return [[w, s], [e, n]];
}
/** Where a saved area or an uploaded picture is: the upload response's `bounds`, or the area response's `facts.bounds`. */
export function recordBox(record: { bounds?: unknown; facts?: { bounds?: unknown } | null } | null | undefined): Box | null {
  return validBox(record?.bounds) ?? validBox(record?.facts?.bounds);
}
export function unionBox(boxes: unknown[]): Box | null {
  return bboxOfMany(boxes.map(validBox));
}
export function boxPolygon(box: Box): PolygonGeometry {
  const [w, s, e, n] = box;
  return { type: "Polygon", coordinates: [[[w, n], [e, n], [e, s], [w, s], [w, n]]] };
}

// ------------------------------------------------------------------------------------------------------ drawing on the map
export interface DrawState { points: Pt[]; finished: boolean }
export const drawStart = (): DrawState => ({ points: [], finished: false });
/** A click adds a corner while the outline is open. */
export const drawAdd = (s: DrawState, p: Pt): DrawState => (s.finished ? s : { points: [...s.points, p], finished: false });
/** Undo removes the last corner (and re-opens a finished outline). */
export const drawUndo = (s: DrawState): DrawState => ({ points: s.points.slice(0, -1), finished: false });
/** Finish closes the outline once there are three different corners; with fewer nothing changes. */
export const drawFinish = (s: DrawState): DrawState => (canFinish(s.points) ? { ...s, finished: true } : s);
/** Moving one corner (dragged on the map) keeps the others and the open/closed state. An index that does not exist changes nothing. */
export const drawMove = (s: DrawState, index: number, p: Pt): DrawState => (index < 0 || index >= s.points.length ? s : { ...s, points: s.points.map((q, i) => (i === index ? p : q)) });
/** Clicking within a few pixels of the FIRST corner (with three or more corners) closes the outline, like in any drawing tool. */
export function isCloseClick(first: { x: number; y: number } | null, click: { x: number; y: number }, corners: number, withinPx = 12): boolean {
  return first !== null && corners >= 3 && Math.hypot(first.x - click.x, first.y - click.y) <= withinPx;
}
export function drawHint(s: DrawState): string {
  if (s.finished) return "The outline is closed. Drag a corner to adjust it, or press Back to change it.";
  const n = s.points.length;
  if (n === 0) return "Click the map to place the first corner.";
  if (n < 3) return `${n} corner${n === 1 ? "" : "s"} placed. Keep clicking (3 at least).`;
  return `${n} corners. Click the first corner, double-click, or press Enter to close the outline.`;
}
export interface ClickRec { x: number; y: number; t: number }
/** A double-click delivers two clicks first; the second of them (same spot, right after the first) must not add a corner. */
export function isDoubleClickPart(prev: ClickRec | null, next: ClickRec, withinMs = 400, withinPx = 6): boolean {
  return prev !== null && next.t - prev.t <= withinMs && Math.hypot(next.x - prev.x, next.y - prev.y) <= withinPx;
}

// ------------------------------------------------------------------------------------------------------------- the blink
export const FLASH_OPACITY = [1, 0.15, 1, 0.15, 1, 0];
export const FLASH_STEP_MS = 260;
/** When each opacity step of the blink happens (ms after the start); the last step (0) is where the outline is removed. */
export function flashSchedule(): { at: number; opacity: number }[] {
  return FLASH_OPACITY.map((opacity, i) => ({ at: i * FLASH_STEP_MS, opacity }));
}

// -------------------------------------------------------------------------------------------------------- the drawing card
/** The card sits in the map's box: top right (a little in from the right so the map's own controls stay free), about 360 px wide, full width minus margins on a phone, and scrolls when it is taller than the map. */
export const DRAWING_CARD_CLASS = "absolute end-3 top-3 z-20 flex max-h-[calc(100%-1.5rem)] w-[min(22.5rem,calc(100%-1.5rem))] flex-col overflow-hidden rounded-xl border border-border bg-card text-card-foreground shadow-lg sm:end-14";
