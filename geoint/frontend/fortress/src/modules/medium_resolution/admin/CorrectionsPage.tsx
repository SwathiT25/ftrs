import { askConfirm } from "@app/lib/confirm-ask";
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type MouseEvent as ReactMouseEvent, type PointerEvent as ReactPointerEvent, type ReactNode, type SyntheticEvent } from "react";
import { formatDate, formatDateTimeSeconds } from "@app/lib/date-format";
import { fetchMosaicBbox, mosaicImageUrl, type MosaicBbox } from "@app/lib/assistant/cd-outputs-client";
import type { Affine } from "@app/lib/georeference";
import { parseWorldFile } from "@app/lib/world-file";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Input, Select, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@geoint/ui";
import { Check, ChevronLeft, ChevronRight, Download, Eye, EyeOff, Keyboard, Loader2, Pencil, Redo2, Trash2, Undo2, X } from "lucide-react";
import { deleteSavedAnnotations, fetchManifest, getSampleDetail, listAllSamples, restoreSavedAnnotation, SAMPLES_EXPORT_URL, setSampleStatus, updateSavedAnnotations, type SampleDetail, type SampleSummary } from "../review/api";
import type { ReviewKey, ReviewManifest } from "../review/types";
import { diffRows, fmtArea, fmtDelta, headline, summarise, type ChangeKind, type DiffRow } from "../review/diff";
import { FEEDBACK_STATUS_COLORS, feedbackLabelForProperties, GIAS_FEEDBACK_LABELS, UNLABELED_FEEDBACK_COLOR } from "../review/labels";
import { useNarrow } from "../../../lib/useNarrow";
import { useSessionImage } from "../../../lib/useSessionImage";
import { useEditLock } from "../review/useEditLock";
import { LabelColorKey } from "../review/LabelColorKey";
import { Badge, Card, ErrorNote, Field, PageHeader, TableScroll, useAction, useLoad, useNotice } from "@app/admin/ui";
import { downloadExcel } from "@app/admin/export";

const WORD: Record<string, string> = { accepted: "Correct as drawn", corrected: "Corrected", no_change: "No change" };
const TONE: Record<string, "ok" | "warn" | "info"> = { accepted: "ok", corrected: "warn", no_change: "info" };
const km = (m2: number | null) => (m2 == null ? "—" : m2 >= 1e6 ? `${(m2 / 1e6).toFixed(2)} km²` : `${Math.round(m2).toLocaleString("en-IN")} m²`);
const pct = (v: number | null) => (v == null ? "—" : `${Math.round(v * 100)}%`);

type Position = [number, number];
type EditableGeometry = { type: "Polygon"; coordinates: Position[][] } | { type: "MultiPolygon"; coordinates: Position[][][] };
type PreviewKind = "unchanged" | "before" | "edited" | "removed" | "added";
type PreviewItem = { rings: Position[][]; kind: PreviewKind; featureId: string; labelColor: string | null; selected?: boolean };
const PREVIEW_STYLE: Record<PreviewKind, { stroke: string; fill: string; opacity: number; dash?: string; width: number }> = {
  unchanged: { stroke: FEEDBACK_STATUS_COLORS.unchanged, fill: UNLABELED_FEEDBACK_COLOR, opacity: 0.2, width: 0.95 },
  before: { stroke: FEEDBACK_STATUS_COLORS.edited, fill: FEEDBACK_STATUS_COLORS.edited, opacity: 0, width: 0.95 },
  edited: { stroke: FEEDBACK_STATUS_COLORS.edited, fill: UNLABELED_FEEDBACK_COLOR, opacity: 0.2, width: 0.95 },
  removed: { stroke: FEEDBACK_STATUS_COLORS.removed, fill: FEEDBACK_STATUS_COLORS.removed, opacity: 0.12, width: 0.95 },
  added: { stroke: FEEDBACK_STATUS_COLORS.added, fill: FEEDBACK_STATUS_COLORS.added, opacity: 0.2, width: 0.95 },
};
/** Which overlay kinds belong to which kind of change (a reshaped shape draws its old and new outline). */
const KIND_OF: Record<ChangeKind, PreviewKind[]> = { unchanged: ["unchanged"], edited: ["before", "edited"], removed: ["removed"], added: ["added"] };
const CHANGE_WORD: Record<ChangeKind, string> = { unchanged: "Unchanged", edited: "Edited", removed: "Removed", added: "Added" };
const CHANGE_TONE: Record<ChangeKind, string> = {
  unchanged: "border-green-500/40 bg-green-500/10 text-green-300",
  edited: "border-amber-500/40 bg-amber-500/10 text-amber-300",
  removed: "border-red-800/60 bg-red-950/40 text-red-200",
  added: "border-green-900/60 bg-green-950/40 text-green-200",
};
const CHANGE_HELP: Record<ChangeKind, string> = {
  unchanged: "Left as the model drew it", edited: "Reshaped or relabelled", removed: "The model drew it, the reviewer took it out", added: "Drawn by the reviewer",
};

function reviewKeyFor(sample: Pick<SampleSummary, "change_run_id" | "file_id">): ReviewKey | null {
  if (sample.change_run_id) return { kind: "run", changeRunId: sample.change_run_id };
  if (sample.file_id) return { kind: "output", fileId: sample.file_id };
  return null;
}

function validRing(value: unknown): Position[] {
  if (!Array.isArray(value)) return [];
  return value.filter((point): point is Position => Array.isArray(point) && typeof point[0] === "number" && typeof point[1] === "number");
}

/** Pull polygon rings from saved GeoJSON without adding a second map runtime to the admin dialog. */
function polygonRings(value: unknown): Position[][] {
  if (!value || typeof value !== "object") return [];
  const geometry = value as Record<string, unknown>;
  const type = typeof geometry.type === "string" ? geometry.type : "";
  if (type === "Feature") return polygonRings(geometry.geometry);
  if (type === "FeatureCollection") return Array.isArray(geometry.features) ? geometry.features.flatMap(polygonRings) : [];
  if (type === "GeometryCollection") return Array.isArray(geometry.geometries) ? geometry.geometries.flatMap(polygonRings) : [];
  if (type === "Polygon") return Array.isArray(geometry.coordinates) ? geometry.coordinates.map(validRing).filter((ring) => ring.length >= 3) : [];
  if (type === "MultiPolygon") {
    return Array.isArray(geometry.coordinates)
      ? geometry.coordinates.flatMap((polygon) => Array.isArray(polygon) ? polygon.map(validRing).filter((ring) => ring.length >= 3) : [])
      : [];
  }
  return [];
}

function detailRows(detail: SampleDetail): DiffRow[] {
  return diffRows(detail.features.map((f) => ({
    id: f.feature_id, status: f.status, geometry: f.geometry, original: f.origin === "user" ? null : f.original_geometry,
    label: f.label ?? (typeof f.properties.label === "string" ? f.properties.label : null),
    originalLabel: typeof f.properties.original_label === "string" ? f.properties.original_label : null,
  })));
}

type AdminAnnotationEdit = { actor: string | null; at: string | null };
function adminAnnotationEdits(ops: unknown[], features: SampleDetail["features"] = []): Map<string, AdminAnnotationEdit> {
  const touched = new Map<string, AdminAnnotationEdit>();
  for (const value of ops) {
    if (!value || typeof value !== "object") continue;
    const op = value as Record<string, unknown>;
    if (typeof op.op !== "string" || !op.op.startsWith("admin_")) continue;
    const edit = {
      actor: typeof op.actor === "string" ? op.actor : null,
      at: typeof op.at === "string" ? op.at : null,
    };
    for (const key of ["feature_ids", "created_feature_ids"]) {
      const ids = op[key];
      if (!Array.isArray(ids)) continue;
      for (const id of ids) if (typeof id === "string" && id) touched.set(id, edit);
    }
  }
  const edits = new Map<string, AdminAnnotationEdit>();
  for (const feature of features) {
    const previous = touched.get(feature.feature_id);
    const changed = typeof feature.admin_updated === "boolean"
      ? feature.admin_updated
      : Boolean(previous && feature.status !== "kept");
    if (!changed) continue;
    edits.set(feature.feature_id, {
      actor: feature.admin_updated_by ?? previous?.actor ?? null,
      at: feature.admin_updated_at ?? previous?.at ?? null,
    });
  }
  return edits;
}

function correctionItems(detail: SampleDetail, rows: DiffRow[], geometryEditing: { featureId: string; geometry: EditableGeometry } | null = null): PreviewItem[] {
  const kindOf = new Map(rows.map((r) => [r.id, r.kind]));
  return detail.features.flatMap((feature) => {
    const kind = kindOf.get(feature.feature_id) ?? "unchanged";
    const original = polygonRings(feature.original_geometry);
    const saved = polygonRings(geometryEditing?.featureId === feature.feature_id ? geometryEditing.geometry : feature.geometry);
    const result: PreviewItem[] = [];
    const id = feature.feature_id;
    const labelColor = feedbackLabelForProperties({ ...feature.properties, label: feature.label ?? feature.properties.label, color: feature.color ?? feature.properties.color })?.color ?? null;
    if (kind === "unchanged") { const r = saved.length ? saved : original; if (r.length) result.push({ rings: r, kind: "unchanged", featureId: id, labelColor }); }
    else if (kind === "removed") { const r = original.length ? original : saved; if (r.length) result.push({ rings: r, kind: "removed", featureId: id, labelColor: null }); }
    else if (kind === "added") { if (saved.length) result.push({ rings: saved, kind: "added", featureId: id, labelColor }); }
    else {
      if (original.length) result.push({ rings: original, kind: "before", featureId: id, labelColor: null });
      if (saved.length) result.push({ rings: saved, kind: "edited", featureId: id, labelColor });
    }
    return result;
  });
}

type ViewState = { scale: number; x: number; y: number };
type ImageState = "loading" | "ready" | "error" | "missing";
type ImageDimensions = { width: number; height: number };
type ImageGeoReference = { fractional?: boolean; project: (point: Position, width: number, height: number) => Position; unproject: (point: Position, width: number, height: number) => Position };
type AdjustmentKey = "brightness" | "contrast" | "gamma" | "sharpen";
type ImageAdjustments = { brightness: number; contrast: number; gamma: number; sharpen: number; clahe: boolean };
const DEFAULT_IMAGE_ADJUSTMENTS: ImageAdjustments = { brightness: 0, contrast: 0, gamma: 1, sharpen: 0, clahe: false };
const DEFAULT_VIEW: ViewState = { scale: 1, x: 0, y: 0 };
const MAX_IMAGE_ZOOM = 8;

function imageFilter(adjustments: ImageAdjustments): string | undefined {
  const brightness = Math.max(0, 1 + adjustments.brightness / 100);
  const contrast = Math.max(0, 1 + adjustments.contrast / 100);
  const gammaLift = 1 + (adjustments.gamma - 1) * 0.2;
  const sharpenContrast = 1 + adjustments.sharpen * 0.035;
  const claheContrast = adjustments.clahe ? 1.12 : 1;
  const filter = `brightness(${(brightness * gammaLift).toFixed(3)}) contrast(${(contrast * sharpenContrast * claheContrast).toFixed(3)}) saturate(${adjustments.clahe ? "1.08" : "1"})`;
  return filter === "brightness(1.000) contrast(1.000) saturate(1)" ? undefined : filter;
}

function clampView(view: ViewState, rect?: DOMRect): ViewState {
  if (!rect) return view;
  const maxX = Math.max(0, (view.scale - 1) * rect.width * 0.5);
  const maxY = Math.max(0, (view.scale - 1) * rect.height * 0.5);
  return { ...view, x: Math.max(-maxX, Math.min(maxX, view.x)), y: Math.max(-maxY, Math.min(maxY, view.y)) };
}

function zoomView(view: ViewState, direction: 1 | -1, rect?: DOMRect, point?: { x: number; y: number }): ViewState {
  const scale = Math.max(1, Math.min(MAX_IMAGE_ZOOM, view.scale * (direction > 0 ? 1.2 : 1 / 1.2)));
  if (scale === view.scale) return view;
  if (!rect || !point) return clampView({ scale, x: scale === 1 ? 0 : view.x, y: scale === 1 ? 0 : view.y }, rect);
  // Keep the geographic point beneath the pointer fixed while both panes zoom.
  const qx = point.x - rect.width / 2;
  const qy = point.y - rect.height / 2;
  const ratio = scale / view.scale;
  return clampView({ scale, x: qx - ratio * (qx - view.x), y: qy - ratio * (qy - view.y) }, rect);
}

function scaleViewAtPoint(view: ViewState, scale: number, rect: DOMRect, point: { x: number; y: number }): ViewState {
  const nextScale = Math.max(1, Math.min(MAX_IMAGE_ZOOM, scale));
  if (nextScale === view.scale) return view;
  const qx = point.x - rect.width / 2;
  const qy = point.y - rect.height / 2;
  const ratio = nextScale / view.scale;
  return clampView({ scale: nextScale, x: qx - ratio * (qx - view.x), y: qy - ratio * (qy - view.y) }, rect);
}

function inverseAffineReference(affine: Affine): ImageGeoReference | null {
  const determinant = affine.a * affine.e - affine.b * affine.d;
  if (!Number.isFinite(determinant) || Math.abs(determinant) < 1e-15) return null;
  return {
    project: ([longitude, latitude]) => {
      const dx = longitude - affine.c;
      const dy = latitude - affine.f;
      return [
        (affine.e * dx - affine.b * dy) / determinant,
        (-affine.d * dx + affine.a * dy) / determinant,
      ];
    },
    unproject: ([x, y]) => [affine.a * x + affine.b * y + affine.c, affine.d * x + affine.e * y + affine.f],
  };
}

function mosaicReference(bbox: MosaicBbox): ImageGeoReference | null {
  const corners = bbox.corners?.length === 4 ? bbox.corners : [
    [bbox.west, bbox.north],
    [bbox.east, bbox.north],
    [bbox.east, bbox.south],
    [bbox.west, bbox.south],
  ];
  const [topLeft, topRight, , bottomLeft] = corners;
  const ax = topRight[0] - topLeft[0];
  const ay = topRight[1] - topLeft[1];
  const bx = bottomLeft[0] - topLeft[0];
  const by = bottomLeft[1] - topLeft[1];
  const determinant = ax * by - bx * ay;
  if (![bbox.west, bbox.south, bbox.east, bbox.north, ax, ay, bx, by, determinant].every(Number.isFinite) || Math.abs(determinant) < 1e-15) return null;
  return {
    fractional: true,                                      // the answer is a share of the picture's width / height, so a smaller copy of the picture maps exactly the same way
    project: ([longitude, latitude], width, height) => {
      const dx = longitude - topLeft[0];
      const dy = latitude - topLeft[1];
      const u = (by * dx - bx * dy) / determinant;
      const v = (-ay * dx + ax * dy) / determinant;
      return [u * width, v * height];
    },
    unproject: ([x, y], width, height) => {
      const u = x / width; const v = y / height;
      return [topLeft[0] + u * ax + v * bx, topLeft[1] + u * ay + v * by];
    },
  };
}

async function loadImageGeoReference(ref: ReviewManifest["imagery"]["before"]): Promise<ImageGeoReference | null> {
  if (ref.mosaic_id != null) {
    try {
      return mosaicReference(await fetchMosaicBbox(ref.mosaic_id));
    } catch {
      // Fall through to the artifact footprint when catalogue bbox is unavailable.
    }
  }
  if (ref.world_file_url) {
    try {
      const response = await fetch(ref.world_file_url);
      if (response.ok) {
        const affine = parseWorldFile(await response.text());
        if (affine) {
          const reference = inverseAffineReference(affine);
          if (reference) return reference;
        }
      }
    } catch {
      // Fall through
    }
  }
  return null;
}

function pathForImageRings(rings: Position[][], reference: ImageGeoReference, dimensions: ImageDimensions): string {
  return rings.map((ring) => {
    const projected = ring.map((point) => reference.project(point, dimensions.width, dimensions.height));
    if (projected.some(([x, y]) => !Number.isFinite(x) || !Number.isFinite(y))) return "";
    return `${projected.map(([x, y], index) => `${index ? "L" : "M"}${x.toFixed(2)} ${y.toFixed(2)}`).join(" ")} Z`;
  }).filter(Boolean).join(" ");
}

type PixelRect = { minX: number; minY: number; maxX: number; maxY: number };
function imagePointAtClient(clientX: number, clientY: number, rect: DOMRect, view: ViewState, dimensions: ImageDimensions): Position {
  const x = (clientX - rect.left - rect.width / 2 - view.x) / view.scale + rect.width / 2;
  const y = (clientY - rect.top - rect.height / 2 - view.y) / view.scale + rect.height / 2;
  const imageRatio = dimensions.width / dimensions.height;
  const boxRatio = rect.width / rect.height;
  const drawWidth = boxRatio > imageRatio ? rect.height * imageRatio : rect.width;
  const drawHeight = boxRatio > imageRatio ? rect.height : rect.width / imageRatio;
  return [((x - (rect.width - drawWidth) / 2) / drawWidth) * dimensions.width, ((y - (rect.height - drawHeight) / 2) / drawHeight) * dimensions.height];
}

function pointInRing([x, y]: Position, ring: Position[]): boolean {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i]; const [xj, yj] = ring[j];
    if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / ((yj - yi) || Number.EPSILON) + xi) inside = !inside;
  }
  return inside;
}

function fitAnnotationView(item: PreviewItem, reference: ImageGeoReference, dimensions: ImageDimensions, rect: DOMRect, current: ViewState): ViewState {
  const points = item.rings.flatMap((ring) => ring.map((point) => reference.project(point, dimensions.width, dimensions.height)))
    .filter(([x, y]) => Number.isFinite(x) && Number.isFinite(y));
  if (!points.length) return current;
  let minX = Infinity; let maxX = -Infinity; let minY = Infinity; let maxY = -Infinity;
  for (const [x, y] of points) { minX = Math.min(minX, x); maxX = Math.max(maxX, x); minY = Math.min(minY, y); maxY = Math.max(maxY, y); }
  const imageRatio = dimensions.width / dimensions.height;
  const boxRatio = rect.width / rect.height;
  const drawWidth = boxRatio > imageRatio ? rect.height * imageRatio : rect.width;
  const drawHeight = boxRatio > imageRatio ? rect.height : rect.width / imageRatio;
  const widthOnScreen = Math.max(2, (maxX - minX) * drawWidth / dimensions.width);
  const heightOnScreen = Math.max(2, (maxY - minY) * drawHeight / dimensions.height);
  const fitScale = Math.min(rect.width * 0.58 / widthOnScreen, rect.height * 0.58 / heightOnScreen);
  const scale = Math.max(1, Math.min(MAX_IMAGE_ZOOM, Math.max(current.scale * 1.25, fitScale)));
  const centerX = (minX + maxX) / 2; const centerY = (minY + maxY) / 2;
  return clampView({
    scale,
    x: -scale * (centerX - dimensions.width / 2) * drawWidth / dimensions.width,
    y: -scale * (centerY - dimensions.height / 2) * drawHeight / dimensions.height,
  }, rect);
}

function annotationAtClientPoint(items: PreviewItem[], reference: ImageGeoReference, dimensions: ImageDimensions, rect: DOMRect, view: ViewState, clientX: number, clientY: number): PreviewItem | null {
  const point = imagePointAtClient(clientX, clientY, rect, view, dimensions);
  const imageRatio = dimensions.width / dimensions.height;
  const boxRatio = rect.width / rect.height;
  const drawWidth = boxRatio > imageRatio ? rect.height * imageRatio : rect.width;
  const drawHeight = boxRatio > imageRatio ? rect.height : rect.width / imageRatio;
  const scaleX = drawWidth / dimensions.width * view.scale;
  const scaleY = drawHeight / dimensions.height * view.scale;
  let closest: { item: PreviewItem; distance: number } | null = null;
  for (const item of items) {
    const rings = item.rings.map((ring) => ring.map((coordinate) => reference.project(coordinate, dimensions.width, dimensions.height)));
    if (!rings.length || rings.some((ring) => ring.length < 3)) continue;
    const inside = pointInRing(point, rings[0]) && !rings.slice(1).some((ring) => pointInRing(point, ring));
    let distance = inside ? 0 : Infinity;
    if (!inside) {
      for (const ring of rings) {
        for (let index = 0; index < ring.length; index++) {
          const near = closestOnSegment(point, ring[index], ring[(index + 1) % ring.length]).point;
          distance = Math.min(distance, Math.hypot((point[0] - near[0]) * scaleX, (point[1] - near[1]) * scaleY));
        }
      }
    }
    if (distance <= 12 && (!closest || distance < closest.distance)) closest = { item, distance };
  }
  return closest?.item ?? null;
}

function segmentsCross(a: Position, b: Position, c: Position, d: Position): boolean {
  const orient = (p: Position, q: Position, r: Position) => (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]);
  const abC = orient(a, b, c); const abD = orient(a, b, d); const cdA = orient(c, d, a); const cdB = orient(c, d, b);
  const onSegment = (p: Position, q: Position, r: Position) => q[0] >= Math.min(p[0], r[0]) && q[0] <= Math.max(p[0], r[0]) && q[1] >= Math.min(p[1], r[1]) && q[1] <= Math.max(p[1], r[1]);
  const epsilon = 1e-9;
  if (((abC > epsilon && abD < -epsilon) || (abC < -epsilon && abD > epsilon)) && ((cdA > epsilon && cdB < -epsilon) || (cdA < -epsilon && cdB > epsilon))) return true;
  return (Math.abs(abC) <= epsilon && onSegment(a, c, b)) || (Math.abs(abD) <= epsilon && onSegment(a, d, b)) ||
    (Math.abs(cdA) <= epsilon && onSegment(c, a, d)) || (Math.abs(cdB) <= epsilon && onSegment(c, b, d));
}

function ringsIntersectRect(rings: Position[][], rect: PixelRect): boolean {
  const corners: Position[] = [[rect.minX, rect.minY], [rect.maxX, rect.minY], [rect.maxX, rect.maxY], [rect.minX, rect.maxY]];
  const edges: Array<[Position, Position]> = corners.map((point, index) => [point, corners[(index + 1) % corners.length]]);
  return rings.some((ring) => {
    if (ring.some(([x, y]) => x >= rect.minX && x <= rect.maxX && y >= rect.minY && y <= rect.maxY)) return true;
    if (ring.length >= 3 && corners.some((point) => pointInRing(point, ring))) return true;
    return ring.some((point, index) => edges.some(([start, end]) => segmentsCross(point, ring[(index + 1) % ring.length], start, end)));
  });
}

function editableGeometry(raw: unknown): EditableGeometry | null {
  if (!raw || typeof raw !== "object") return null;
  const value = raw as { type?: unknown; coordinates?: unknown };
  const rings = (input: unknown): Position[][] | null => {
    if (!Array.isArray(input)) return null;
    const result = input.map(validRing);
    return result.every((ring) => ring.length >= 4) ? result : null;
  };
  if (value.type === "Polygon") {
    const parsed = rings(value.coordinates);
    return parsed ? { type: "Polygon", coordinates: parsed } : null;
  }
  if (value.type === "MultiPolygon" && Array.isArray(value.coordinates)) {
    const parsed = value.coordinates.map(rings);
    return parsed.every((polygon): polygon is Position[][] => polygon !== null) ? { type: "MultiPolygon", coordinates: parsed } : null;
  }
  return null;
}

function geometryRings(geometry: EditableGeometry): Array<{ path: number[]; ring: Position[] }> {
  return geometry.type === "Polygon"
    ? geometry.coordinates.map((ring, index) => ({ path: [index], ring }))
    : geometry.coordinates.flatMap((polygon, polygonIndex) => polygon.map((ring, ringIndex) => ({ path: [polygonIndex, ringIndex], ring })));
}

function updateGeometryVertex(geometry: EditableGeometry, path: number[], index: number, point: Position): EditableGeometry {
  const coordinates = structuredClone(geometry.coordinates) as Position[][] | Position[][][];
  const ring = geometry.type === "Polygon" ? (coordinates as Position[][])[path[0]] : (coordinates as Position[][][])[path[0]][path[1]];
  const openLength = ring.length - 1;
  const at = Math.max(0, Math.min(openLength - 1, index));
  ring[at] = point;
  if (at === 0) ring[ring.length - 1] = point;
  return { ...geometry, coordinates } as EditableGeometry;
}

function insertGeometryVertex(geometry: EditableGeometry, path: number[], index: number, point: Position): EditableGeometry {
  const coordinates = structuredClone(geometry.coordinates) as Position[][] | Position[][][];
  const ring = geometry.type === "Polygon" ? (coordinates as Position[][])[path[0]] : (coordinates as Position[][][])[path[0]][path[1]];
  const open = ring.slice(0, -1);
  open.splice(Math.max(0, Math.min(open.length, index)), 0, point);
  open.push(open[0]);
  if (geometry.type === "Polygon") (coordinates as Position[][])[path[0]] = open;
  else (coordinates as Position[][][])[path[0]][path[1]] = open;
  return { ...geometry, coordinates } as EditableGeometry;
}

function removeGeometryVertex(geometry: EditableGeometry, path: number[], index: number): EditableGeometry | null {
  const coordinates = structuredClone(geometry.coordinates) as Position[][] | Position[][][];
  const ring = geometry.type === "Polygon" ? (coordinates as Position[][])[path[0]] : (coordinates as Position[][][])[path[0]][path[1]];
  const open = ring.slice(0, -1);
  if (open.length <= 3) return null;
  open.splice(Math.max(0, Math.min(open.length - 1, index)), 1);
  open.push(open[0]);
  if (geometry.type === "Polygon") (coordinates as Position[][])[path[0]] = open;
  else (coordinates as Position[][][])[path[0]][path[1]] = open;
  return { ...geometry, coordinates } as EditableGeometry;
}

function translateAdminGeometry(geometry: EditableGeometry, dx: number, dy: number): EditableGeometry {
  const shift = (point: Position): Position => [point[0] + dx, point[1] + dy];
  return geometry.type === "Polygon"
    ? { type: "Polygon", coordinates: geometry.coordinates.map((ring) => ring.map(shift)) }
    : { type: "MultiPolygon", coordinates: geometry.coordinates.map((polygon) => polygon.map((ring) => ring.map(shift))) };
}

function imagePointToClient(x: number, y: number, rect: DOMRect, view: ViewState, dimensions: ImageDimensions): Position {
  const imageRatio = dimensions.width / dimensions.height;
  const boxRatio = rect.width / rect.height;
  const drawWidth = boxRatio > imageRatio ? rect.height * imageRatio : rect.width;
  const drawHeight = boxRatio > imageRatio ? rect.height : rect.width / imageRatio;
  const localX = (rect.width - drawWidth) / 2 + x / dimensions.width * drawWidth;
  const localY = (rect.height - drawHeight) / 2 + y / dimensions.height * drawHeight;
  return [rect.left + rect.width / 2 + view.x + view.scale * (localX - rect.width / 2), rect.top + rect.height / 2 + view.y + view.scale * (localY - rect.height / 2)];
}

function closestOnSegment(point: Position, start: Position, end: Position): { point: Position; distance: number } {
  const dx = end[0] - start[0]; const dy = end[1] - start[1];
  const t = Math.max(0, Math.min(1, ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / (dx * dx + dy * dy || 1)));
  const closest: Position = [start[0] + t * dx, start[1] + t * dy];
  return { point: closest, distance: Math.hypot(point[0] - closest[0], point[1] - closest[1]) };
}

function CorrectionImageOverlay({ items, reference, dimensions, focusId }: { items: PreviewItem[]; reference: ImageGeoReference | null; dimensions: ImageDimensions | null; focusId: string | null }) {
  if (!reference || !dimensions || !items.length) return null;
  return (
    <svg viewBox={`0 0 ${dimensions.width} ${dimensions.height}`} preserveAspectRatio="xMidYMid meet" className="pointer-events-none absolute inset-0 h-full w-full" role="img" aria-label="Correction geometry over the satellite image">
      {items.map((item) => {
        const style = PREVIEW_STYLE[item.kind];
        const d = pathForImageRings(item.rings, reference, dimensions);
        const on = focusId === item.featureId;
        return d ? (
          <path key={`${item.featureId}-${item.kind}`} d={d} fill={item.labelColor ?? style.fill} fillOpacity={on ? Math.max(style.opacity, 0.24) : style.opacity} stroke={on ? "#ffffff" : item.labelColor ?? style.stroke} strokeWidth={on ? 1.15 : style.width} strokeLinecap="round" strokeLinejoin="round" vectorEffect="non-scaling-stroke" />
        ) : null;
      })}
    </svg>
  );
}

const ADJUSTMENTS: Array<{ key: AdjustmentKey; label: string; symbol: string; min: number; max: number; step: number }> = [
  { key: "brightness", label: "Brightness", symbol: "☀", min: -100, max: 100, step: 1 },
  { key: "contrast", label: "Contrast", symbol: "◐", min: -100, max: 100, step: 1 },
  { key: "gamma", label: "Gamma", symbol: "γ", min: 0.5, max: 2.5, step: 0.1 },
  { key: "sharpen", label: "Sharpen", symbol: "✦", min: 0, max: 5, step: 0.5 },
];

function ImageAdjustmentToolbar({ date, value, onChange, annotationsVisible, onToggleAnnotations }: { date: string | null; value: ImageAdjustments; onChange: (next: ImageAdjustments) => void; annotationsVisible: boolean; onToggleAnnotations: () => void }) {
  const [open, setOpen] = useState<AdjustmentKey | null>(null);
  const update = (key: AdjustmentKey, raw: string) => onChange({ ...value, [key]: Number(raw) });
  return (
    <div className="relative flex min-w-0 flex-1 items-center gap-1 overflow-visible" aria-label="Image tools">
      {ADJUSTMENTS.map((adjustment) => (
        <div key={adjustment.key} className="relative shrink-0">
          <button type="button" className={`inline-flex h-5 min-w-6 items-center justify-center rounded border px-1.5 text-[11px] leading-none transition-colors ${open === adjustment.key ? "border-[#7fb0f0] bg-[#16437a] text-white" : "border-[#22315a] bg-[#132f57] text-slate-100 hover:bg-[#1b4172]"}`} title={adjustment.label} aria-label={adjustment.label} aria-expanded={open === adjustment.key} onClick={() => setOpen(open === adjustment.key ? null : adjustment.key)}>{adjustment.symbol}</button>
          {open === adjustment.key && (
            <div className="absolute left-0 top-6 z-40 w-40 rounded-md border border-[#22315a] bg-[#132f57] p-2 text-[11px] text-slate-100 shadow-xl" onClick={(event) => event.stopPropagation()}>
              <div className="mb-1 flex items-center justify-between gap-2 text-[#8fa3c8]"><span>{adjustment.label}</span><span className="tabular-nums text-slate-100">{adjustment.key === "gamma" ? value[adjustment.key].toFixed(1) : value[adjustment.key]}</span></div>
              <input className="h-4 w-full accent-[#7fb0f0]" type="range" min={adjustment.min} max={adjustment.max} step={adjustment.step} value={value[adjustment.key]} aria-label={adjustment.label} onChange={(event) => update(adjustment.key, event.target.value)} />
              <div className="mt-0.5 flex justify-between text-[10px] text-[#8fa3c8]"><span>{adjustment.min}</span><span>{adjustment.key === "gamma" ? "1.0" : "0"}</span><span>{adjustment.max}</span></div>
            </div>
          )}
        </div>
      ))}
      <button type="button" className={`h-5 shrink-0 rounded border px-1.5 text-[10px] font-medium leading-none transition-colors ${value.clahe ? "border-[#7fb0f0] bg-[#16437a] text-white" : "border-[#22315a] bg-[#132f57] text-slate-100 hover:bg-[#1b4172]"}`} title="CLAHE contrast enhancement" aria-pressed={value.clahe} onClick={() => onChange({ ...value, clahe: !value.clahe })}>CLAHE</button>
      <span className="pointer-events-none absolute left-1/2 top-1/2 z-10 max-w-[34%] -translate-x-1/2 -translate-y-1/2 truncate rounded border border-[#31517b] bg-[#0d1a30]/95 px-2 py-0.5 text-center text-[11px] font-semibold tabular-nums text-slate-100 shadow-sm" title={`Image acquisition date: ${formatDate(date, "Date unavailable")}`}>{formatDate(date, "Date unavailable")}</span>
      <button type="button" className={`inline-flex h-5 w-6 shrink-0 items-center justify-center rounded border ${annotationsVisible ? "border-[#7fb0f0] bg-[#16437a] text-white" : "border-[#22315a] bg-[#132f57] text-slate-200 hover:bg-[#1b4172]"}`} title={`${annotationsVisible ? "Hide" : "Show"} annotations on this image`} aria-label={`${annotationsVisible ? "Hide" : "Show"} annotations on ${formatDate(date, "image")}`} aria-pressed={annotationsVisible} onClick={onToggleAnnotations}>{annotationsVisible ? <Eye className="h-3.5 w-3.5" aria-hidden="true" /> : <EyeOff className="h-3.5 w-3.5" aria-hidden="true" />}</button>
      <button type="button" className="ms-auto inline-flex h-5 w-6 shrink-0 items-center justify-center rounded border border-[#22315a] bg-[#132f57] text-slate-100 hover:bg-[#1b4172]" title="Reset image adjustments" aria-label="Reset image adjustments" onClick={() => { setOpen(null); onChange(DEFAULT_IMAGE_ADJUSTMENTS); }}>↺</button>
    </div>
  );
}

function LinkedImagePane({ label, date, url, state, view, dimensions, overlayItems, focusId, geoReference, showOverlay, onToggleOverlay, onBoxSelect, onFocusAnnotation, onSetView, geometryEditing, onGeometryPreview, onGeometryCommit, drawMode = false, drawPoints = [], onDrawPoint = () => {}, drawColor, adjustments, onAdjustmentsChange, onLoad, onError, onWheel, onPointerDown, onPointerMove, onPointerUp, onDoubleClick }: {
  label: string; date: string | null; url: string | null; state: ImageState; view: ViewState;
  dimensions: ImageDimensions | null; overlayItems: PreviewItem[]; focusId: string | null; geoReference: ImageGeoReference | null; showOverlay: boolean; onToggleOverlay: () => void; onBoxSelect: (featureIds: string[]) => void;
  onFocusAnnotation: (featureId: string) => void; onSetView: (view: ViewState) => void;
  geometryEditing: { featureId: string; geometry: EditableGeometry } | null; onGeometryPreview: (geometry: EditableGeometry) => void; onGeometryCommit: (geometry: EditableGeometry) => void;
  drawMode?: boolean; drawPoints?: Position[]; onDrawPoint?: (point: Position) => void; drawColor?: string;
  adjustments: ImageAdjustments; onAdjustmentsChange: (next: ImageAdjustments) => void;
  onLoad: (event: SyntheticEvent<HTMLImageElement>) => void; onError: () => void; onWheel: (event: WheelEvent, element: HTMLDivElement) => void;
  onPointerDown: (event: ReactPointerEvent<HTMLDivElement>) => void; onPointerMove: (event: ReactPointerEvent<HTMLDivElement>) => void;
  onPointerUp: (event: ReactPointerEvent<HTMLDivElement>) => void; onDoubleClick: (event: ReactMouseEvent<HTMLDivElement>) => void;
}) {
  const src = useSessionImage(url, onError);
  const paneRef = useRef<HTMLDivElement | null>(null);
  const onWheelRef = useRef(onWheel);
  onWheelRef.current = onWheel;
  useEffect(() => {
    const element = paneRef.current;
    if (!element) return undefined;
    const handleWheel = (event: WheelEvent) => onWheelRef.current(event, element);
    element.addEventListener("wheel", handleWheel, { passive: false });
    return () => element.removeEventListener("wheel", handleWheel);
  }, []);
  const [selectionBox, setSelectionBox] = useState<{ x: number; y: number; width: number; height: number } | null>(null);
  const boxDrag = useRef<{ pointerId: number; startX: number; startY: number; clientX: number; clientY: number } | null>(null);
  const editDrag = useRef<{ pointerId: number; kind: "vertex" | "edge" | "polygon"; geometry: EditableGeometry; path: number[]; index: number; startClient: Position; startGeo: Position; moved: boolean; last: EditableGeometry } | null>(null);
  const [activeVertex, setActiveVertex] = useState<{ path: number[]; index: number } | null>(null);
  const [hoveredVertex, setHoveredVertex] = useState<{ path: number[]; index: number } | null>(null);
  useEffect(() => { setActiveVertex(null); setHoveredVertex(null); editDrag.current = null; }, [geometryEditing?.featureId]);
  const vertexHitRadius = Math.min(9, Math.max(4.5, 6 + 1.5 * Math.log2(Math.max(0.5, view.scale))));
  const edgeHitRadius = Math.max(4, vertexHitRadius - 2);
  const panePointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button === 0 && drawMode && showOverlay && dimensions && geoReference) {
      event.preventDefault(); event.stopPropagation(); event.currentTarget.focus();
      const rect = event.currentTarget.getBoundingClientRect();
      const point = imagePointAtClient(event.clientX, event.clientY, rect, view, dimensions);
      onDrawPoint(geoReference.unproject(point, dimensions.width, dimensions.height));
      return;
    }
    if (event.button === 0 && event.shiftKey) {
      event.preventDefault(); event.stopPropagation();
      event.currentTarget.setPointerCapture(event.pointerId);
      const rect = event.currentTarget.getBoundingClientRect();
      const x = event.clientX - rect.left; const y = event.clientY - rect.top;
      boxDrag.current = { pointerId: event.pointerId, startX: x, startY: y, clientX: event.clientX, clientY: event.clientY };
      setSelectionBox({ x, y, width: 0, height: 0 });
      return;
    }
    const editing = geometryEditing;
    if (event.button === 0 && showOverlay && editing && dimensions && geoReference) {
      const rect = event.currentTarget.getBoundingClientRect();
      const imagePoint = imagePointAtClient(event.clientX, event.clientY, rect, view, dimensions);
      const rings = geometryRings(editing.geometry).map(({ path, ring }) => ({ path, points: ring.slice(0, -1).map((point) => geoReference.project(point, dimensions.width, dimensions.height)) }));
      let nearestVertex: { path: number[]; index: number; distance: number } | null = null;
      let nearestEdge: { path: number[]; index: number; distance: number } | null = null;
      for (const { path, points } of rings) {
        for (let index = 0; index < points.length; index++) {
          const [x, y] = imagePointToClient(points[index][0], points[index][1], rect, view, dimensions);
          const distance = Math.hypot(event.clientX - x, event.clientY - y);
          if (distance < vertexHitRadius && (!nearestVertex || distance < nearestVertex.distance)) nearestVertex = { path, index, distance };
          const next = points[(index + 1) % points.length];
          const a = imagePointToClient(points[index][0], points[index][1], rect, view, dimensions);
          const b = imagePointToClient(next[0], next[1], rect, view, dimensions);
          const projected = closestOnSegment([event.clientX, event.clientY], a, b);
          if (projected.distance < edgeHitRadius && (!nearestEdge || projected.distance < nearestEdge.distance)) nearestEdge = { path, index, distance: projected.distance };
        }
      }
      if (nearestVertex || nearestEdge) {
        event.preventDefault(); event.stopPropagation(); event.currentTarget.focus(); event.currentTarget.setPointerCapture(event.pointerId);
        const chosen = nearestVertex ?? nearestEdge!;
        const startGeo = geoReference.unproject(imagePoint, dimensions.width, dimensions.height);
        editDrag.current = { pointerId: event.pointerId, kind: nearestVertex ? "vertex" : "edge", geometry: editing.geometry, path: chosen.path, index: chosen.index, startClient: [event.clientX, event.clientY], startGeo, moved: false, last: editing.geometry };
        if (nearestVertex) setActiveVertex({ path: chosen.path, index: chosen.index });
        return;
      }
      const inside = rings.some(({ path, points }) => path[path.length - 1] === 0 && pointInRing(imagePoint, points));
      if (inside) {
        event.preventDefault(); event.stopPropagation(); event.currentTarget.focus(); event.currentTarget.setPointerCapture(event.pointerId);
        editDrag.current = { pointerId: event.pointerId, kind: "polygon", geometry: editing.geometry, path: [], index: -1, startClient: [event.clientX, event.clientY], startGeo: geoReference.unproject(imagePoint, dimensions.width, dimensions.height), moved: false, last: editing.geometry };
        setActiveVertex(null);
        return;
      }
    }
    onPointerDown(event);
  };
  const handleDoubleClick = (event: ReactMouseEvent<HTMLDivElement>) => {
    if (!drawMode && !geometryEditing && showOverlay && dimensions && geoReference) {
      const rect = event.currentTarget.getBoundingClientRect();
      const hit = annotationAtClientPoint(overlayItems, geoReference, dimensions, rect, view, event.clientX, event.clientY);
      if (hit) {
        event.preventDefault(); event.stopPropagation();
        onFocusAnnotation(hit.featureId);
        onSetView(fitAnnotationView(hit, geoReference, dimensions, rect, view));
        return;
      }
    }
    if (drawMode) { event.preventDefault(); event.stopPropagation(); }
    else onDoubleClick(event);
  };
  const panePointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (editDrag.current?.pointerId === event.pointerId && dimensions && geoReference) {
      event.preventDefault(); event.stopPropagation();
      const drag = editDrag.current;
      const distance = Math.hypot(event.clientX - drag.startClient[0], event.clientY - drag.startClient[1]);
      if (distance < 2) return;
      const rect = event.currentTarget.getBoundingClientRect();
      const point = geoReference.unproject(imagePointAtClient(event.clientX, event.clientY, rect, view, dimensions), dimensions.width, dimensions.height);
      const geometry = drag.kind === "vertex"
        ? updateGeometryVertex(drag.geometry, drag.path, drag.index, point)
        : drag.kind === "polygon" ? translateAdminGeometry(drag.geometry, point[0] - drag.startGeo[0], point[1] - drag.startGeo[1]) : drag.geometry;
      drag.moved = true;
      drag.last = geometry;
      onGeometryPreview(geometry);
      return;
    }
    if (boxDrag.current?.pointerId === event.pointerId) {
      event.preventDefault(); event.stopPropagation();
      const rect = event.currentTarget.getBoundingClientRect();
      const x = event.clientX - rect.left; const y = event.clientY - rect.top;
      setSelectionBox({ x: Math.min(boxDrag.current.startX, x), y: Math.min(boxDrag.current.startY, y), width: Math.abs(x - boxDrag.current.startX), height: Math.abs(y - boxDrag.current.startY) });
      return;
    }
    if (geometryEditing && showOverlay && dimensions && geoReference) {
      const rect = event.currentTarget.getBoundingClientRect();
      const rings = geometryRings(geometryEditing.geometry);
      let nearest: { path: number[]; index: number; distance: number } | null = null;
      for (const { path, ring } of rings) {
        for (let index = 0; index < ring.length - 1; index++) {
          const point = geoReference.project(ring[index], dimensions.width, dimensions.height);
          const [x, y] = imagePointToClient(point[0], point[1], rect, view, dimensions);
          const distance = Math.hypot(event.clientX - x, event.clientY - y);
          if (distance < vertexHitRadius && (!nearest || distance < nearest.distance)) nearest = { path, index, distance };
        }
      }
      setHoveredVertex((current) => current?.index === nearest?.index && current?.path.join(".") === nearest?.path.join(".") ? current : nearest);
    } else if (hoveredVertex) setHoveredVertex(null);
    onPointerMove(event);
  };
  const finishBox = (event: ReactPointerEvent<HTMLDivElement>, cancelled = false) => {
    if (editDrag.current?.pointerId === event.pointerId) {
      event.preventDefault(); event.stopPropagation();
      const drag = editDrag.current; editDrag.current = null;
      if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);
      if (cancelled || !dimensions || !geoReference) { onGeometryPreview(drag.geometry); return; }
      if (drag.kind === "edge" && Math.hypot(event.clientX - drag.startClient[0], event.clientY - drag.startClient[1]) < 4) {
        const rect = event.currentTarget.getBoundingClientRect();
        const point = geoReference.unproject(imagePointAtClient(event.clientX, event.clientY, rect, view, dimensions), dimensions.width, dimensions.height);
        const inserted = insertGeometryVertex(drag.geometry, drag.path, drag.index + 1, point);
        onGeometryPreview(inserted); onGeometryCommit(inserted); setActiveVertex({ path: drag.path, index: drag.index + 1 });
      } else if (drag.kind !== "edge" && drag.moved) {
        onGeometryPreview(drag.last); onGeometryCommit(drag.last);
      } else onGeometryPreview(drag.geometry);
      return;
    }
    if (boxDrag.current?.pointerId !== event.pointerId) { onPointerUp(event); return; }
    event.preventDefault(); event.stopPropagation();
    const drag = boxDrag.current; boxDrag.current = null; setSelectionBox(null);
    if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);
    if (cancelled || !dimensions || !geoReference || !drag) return;
    const rect = event.currentTarget.getBoundingClientRect();
    const a = imagePointAtClient(drag.clientX, drag.clientY, rect, view, dimensions);
    const b = imagePointAtClient(event.clientX, event.clientY, rect, view, dimensions);
    const selectionRect = { minX: Math.min(a[0], b[0]), minY: Math.min(a[1], b[1]), maxX: Math.max(a[0], b[0]), maxY: Math.max(a[1], b[1]) };
    const selected = new Set<string>();
    for (const item of overlayItems) {
      const projected = item.rings.map((ring) => ring.map((point) => geoReference.project(point, dimensions.width, dimensions.height)));
      if (ringsIntersectRect(projected, selectionRect)) selected.add(item.featureId);
    }
    onBoxSelect([...selected]);
  };
  const paneKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape" && geometryEditing) { setActiveVertex(null); onGeometryPreview(geometryEditing.geometry); return; }
    if ((event.key === "Delete" || event.key === "Backspace") && geometryEditing && activeVertex) {
      event.preventDefault();
      const next = removeGeometryVertex(geometryEditing.geometry, activeVertex.path, activeVertex.index);
      if (!next) return;
      onGeometryPreview(next); onGeometryCommit(next); setActiveVertex(null);
    }
  };
  return (
    <div className="relative flex min-h-0 min-w-0 flex-1 flex-col border-b border-[#22315a] last:border-b-0 md:border-b-0 md:border-e md:last:border-e-0">
      <div className="relative z-30 flex h-7 shrink-0 items-center gap-2 overflow-visible bg-[#132f57] px-2">
        <div className="shrink-0 text-[11px] font-semibold uppercase tracking-[0.12em] text-[#7fb0f0]" title={formatDate(date, "—")}>{label}</div>
        <ImageAdjustmentToolbar date={date} value={adjustments} onChange={onAdjustmentsChange} annotationsVisible={showOverlay} onToggleAnnotations={onToggleOverlay} />
        <select className="h-5 w-[8.5rem] shrink-0 rounded border border-[#22315a] bg-[#111a30] px-1.5 text-[11px] text-slate-100 outline-none focus:border-[#7fb0f0]" aria-label={`${label} image source`} defaultValue="annotation">
          <option value="annotation">Annotation image</option>
        </select>
      </div>
      <div ref={paneRef} data-image-pane role="img" aria-label={`${label} satellite image`} style={{ touchAction: "none" }} tabIndex={geometryEditing || drawMode ? 0 : -1} onKeyDown={paneKeyDown} className={`relative h-full min-h-64 ${drawMode ? "cursor-crosshair" : geometryEditing ? "cursor-crosshair" : "cursor-grab active:cursor-grabbing"} touch-none overscroll-contain overflow-hidden bg-slate-950 ${geometryEditing ? "outline-none focus-visible:ring-2 focus-visible:ring-yellow-300" : ""}`} onPointerDown={panePointerDown} onPointerMove={panePointerMove} onPointerLeave={() => setHoveredVertex(null)} onPointerUp={finishBox} onPointerCancel={(event) => finishBox(event, true)} onDoubleClick={handleDoubleClick}>
        {url && <div className="absolute inset-0" style={{ transform: `translate3d(${view.x}px, ${view.y}px, 0) scale(${view.scale})`, transformOrigin: "center center" }}>
          {src && <img src={src} alt="" draggable={false} onLoad={onLoad} onError={onError} style={{ filter: imageFilter(adjustments) }} className={`h-full w-full select-none object-contain transition-opacity ${state === "ready" ? "opacity-100" : "opacity-0"}`} />}
          {showOverlay && <CorrectionImageOverlay items={overlayItems} reference={geoReference} dimensions={dimensions} focusId={focusId} />}
          {showOverlay && geometryEditing && dimensions && geoReference && <svg viewBox={`0 0 ${dimensions.width} ${dimensions.height}`} preserveAspectRatio="xMidYMid meet" className="pointer-events-none absolute inset-0 h-full w-full" aria-hidden="true">
            {geometryRings(geometryEditing.geometry).flatMap(({ path, ring }) => ring.slice(0, -1).map((point, index) => {
              const [x, y] = geoReference.project(point, dimensions.width, dimensions.height);
              const isActive = activeVertex?.index === index && activeVertex.path.join(".") === path.join(".");
              const isHovered = hoveredVertex?.index === index && hoveredVertex.path.join(".") === path.join(".");
              const highlighted = isActive || isHovered;
              return <circle key={`${path.join(".")}-${index}`} cx={x} cy={y} r={(isActive ? 3.5 : isHovered ? 3.1 : 2.35) / view.scale} fill={isActive ? "#38bdf8" : isHovered ? "#bae6fd" : "#facc15"} stroke="#0f172a" strokeWidth={highlighted ? 0.9 : 0.7} vectorEffect="non-scaling-stroke" />;
            }))}
          </svg>}
          {showOverlay && drawMode && dimensions && geoReference && <svg viewBox={`0 0 ${dimensions.width} ${dimensions.height}`} preserveAspectRatio="xMidYMid meet" className="pointer-events-none absolute inset-0 h-full w-full" aria-hidden="true">
            {drawPoints.length > 0 && (() => {
              const points = drawPoints.map((point) => geoReference.project(point, dimensions.width, dimensions.height));
              const line = points.map(([x, y]) => `${x},${y}`).join(" ");
              const closed = points.length >= 3 ? `${line} ${points[0][0]},${points[0][1]}` : line;
              const strokeColor = drawColor || UNLABELED_FEEDBACK_COLOR;
              return <>
                {points.length >= 3 && <polygon points={closed} fill={strokeColor} fillOpacity="0.2" stroke={strokeColor} strokeWidth="0.95" vectorEffect="non-scaling-stroke" />}
                {points.length === 2 && <polyline points={line} fill="none" stroke={strokeColor} strokeWidth="0.95" vectorEffect="non-scaling-stroke" />}
                {points.map(([x, y], index) => <circle key={index} cx={x} cy={y} r={2.2 / view.scale} fill={strokeColor} stroke="#0f172a" strokeWidth="0.6" vectorEffect="non-scaling-stroke" />)}
              </>;
            })()}
          </svg>}
        </div>}
        {selectionBox && <div aria-hidden="true" className="pointer-events-none absolute z-20 border border-yellow-300 bg-yellow-300/15" style={{ left: selectionBox.x, top: selectionBox.y, width: selectionBox.width, height: selectionBox.height }} />}
        {url && state === "loading" && <div className="absolute inset-0 flex items-center justify-center gap-2 text-xs text-slate-300"><Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />Loading image…</div>}
        {url && state === "error" && <div className="absolute inset-0 flex items-center justify-center p-4 text-center text-xs text-slate-300">This image could not be loaded.</div>}
        {!url && <div className="absolute inset-0 flex items-center justify-center p-4 text-center text-xs text-slate-400">Original imagery is unavailable for this result.</div>}
      </div>
    </div>
  );
}

/** The imagery with its overlay, and next to it what the reviewer changed and what they left alone. */
type CorrectionCompareProps = {
  manifest: ReviewManifest | null;
  detail: SampleDetail;
  selectedFeatureIds?: string[];
  onSelectionClear?: () => void;
  onBoxSelection?: (featureIds: string[]) => void;
  onAnnotationFocus?: (featureId: string) => void;
  geometryEditing?: { featureId: string; geometry: EditableGeometry } | null;
  onGeometryCommit?: (geometry: EditableGeometry) => void;
  drawMode?: boolean;
  drawPoints?: Position[];
  onDrawPoint?: (point: Position) => void;
  drawColor?: string;
  adminPanel?: ReactNode;
  groupsDisabled?: boolean;
  onGroupChange?: (group: "active" | "all" | ChangeKind) => void;
  viewGroupValue?: "active" | "all" | ChangeKind;
};

function CorrectionCompare({ manifest, detail, selectedFeatureIds = [], onSelectionClear, onBoxSelection, onAnnotationFocus, geometryEditing = null, onGeometryCommit, drawMode = false, drawPoints = [], onDrawPoint, drawColor, adminPanel, groupsDisabled = false, onGroupChange, viewGroupValue }: CorrectionCompareProps) {
  const rows = useMemo(() => detailRows(detail), [detail]);
  const sum = useMemo(() => summarise(rows), [rows]);
  const [localViewGroup, setLocalViewGroup] = useState<"active" | "all" | ChangeKind>("active");
  const viewGroup = viewGroupValue ?? localViewGroup;
  const [focusId, setFocusId] = useState<string | null>(null);
  useEffect(() => { setLocalViewGroup("active"); setFocusId(null); }, [detail.sample_id]);
  const items = useMemo(() => {
    const selected = new Set(selectedFeatureIds);
    return correctionItems(detail, rows, geometryEditing).map((item) => ({ ...item, selected: selected.has(item.featureId) }));
  }, [detail, rows, selectedFeatureIds, geometryEditing]);
  const subject = detail.kind === "cloud" ? `${detail.side === "before" ? "Past" : "Present"} cloud mask` : "detected change";
  const kinds: ChangeKind[] = ["unchanged", "edited", "removed", "added"];
  const activeKinds: ChangeKind[] = ["unchanged", "edited", "added"];
  const activeRows = rows.filter((row) => row.kind !== "removed");
  const visibleRows = (viewGroup === "all" ? rows : viewGroup === "active" ? activeRows : rows.filter((row) => row.kind === viewGroup))
    .slice()
    .sort((a, b) => kinds.indexOf(a.kind) - kinds.indexOf(b.kind));
  const visibleIds = new Set(visibleRows.map((row) => row.id));
  const focusedShapeId = selectedFeatureIds.length === 1 ? selectedFeatureIds[0] : focusId;
  const visibleItems = items.filter((item) => visibleIds.has(item.featureId) && (!focusedShapeId || item.featureId === focusedShapeId));
  const legend = viewGroup === "all" ? kinds.filter((kind) => sum[kind] > 0)
    : viewGroup === "active" ? activeKinds.filter((kind) => sum[kind] > 0)
    : sum[viewGroup] > 0 ? [viewGroup] : [];
  const chooseGroup = (group: "active" | "all" | ChangeKind) => { if (groupsDisabled) return; if (viewGroupValue === undefined) setLocalViewGroup(group); setFocusId(null); onSelectionClear?.(); onGroupChange?.(group); };
  const featureOf = new Map(detail.features.map((f) => [f.feature_id, f]));
  const Row = ({ r }: { r: DiffRow }) => {
    const f = featureOf.get(r.id);
    const label = f?.label ?? String(f?.properties.label ?? "");
    const color = f?.color ?? String(f?.properties.color ?? UNLABELED_FEEDBACK_COLOR);
    const on = focusId === r.id;
    return (
      <li>
        <button type="button" onClick={() => setFocusId(on ? null : r.id)} aria-pressed={on} data-testid="change-row" className={`flex w-full items-center gap-2 rounded border px-2 py-1.5 text-start text-xs transition duration-150 ${on ? "scale-[1.01] border-yellow-400 bg-yellow-400/10 shadow-md ring-1 ring-yellow-300/40" : "border-[#22315a] bg-[#0d1424] hover:-translate-y-px hover:border-[#3a4f8a] hover:shadow-sm"}`}>
          <span className={`shrink-0 rounded border px-1.5 py-0.5 text-[10px] ${CHANGE_TONE[r.kind]}`}>{CHANGE_WORD[r.kind]}</span>
          <span className="min-w-0 flex-1 truncate text-slate-300" title={r.id}>Shape {r.number} · {r.text}</span>
          <span className="inline-flex shrink-0 items-center gap-1 rounded border border-[#22315a] px-1.5 py-0.5 text-[10px] text-slate-300"><i className="h-2 w-2 rounded-full" style={{ backgroundColor: color }} />{label || "Unlabeled"}</span>
        </button>
      </li>
    );
  };
  const viewTitle = viewGroup === "active" ? "Active shapes" : viewGroup === "all" ? "All shapes" : `${CHANGE_WORD[viewGroup]} shapes`;
  return (
    <>
      {manifest ? <OriginalImagery manifest={manifest} detail={detail} overlayItems={visibleItems} focusId={focusId} legend={legend} onBoxSelection={onBoxSelection ?? (() => {})} onAnnotationFocus={(id) => { setFocusId(id); onAnnotationFocus?.(id); }} geometryEditing={geometryEditing} onGeometryCommit={onGeometryCommit ?? (() => {})} drawMode={drawMode} drawPoints={drawPoints} onDrawPoint={onDrawPoint ?? (() => {})} drawColor={drawColor} /> : null}
      <section className="rounded-md border border-[#22315a] bg-[#111a30]" data-testid="correction-compare">
        <header className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-t-md px-3 py-2.5">
          <span className="font-semibold text-slate-100">What changed, and what did not</span>
          <span className="min-w-0 flex-1 text-xs text-slate-300">{sum.model} model → {sum.unchanged + sum.edited + sum.added} final · {sum.unchanged} unchanged · {sum.edited} edited · {sum.removed} removed · {sum.added} added</span>
        </header>
        <div className="space-y-3 border-t border-[#22315a] p-3">
          <p className="text-xs text-slate-300">{headline(sum)}</p>
          <p className="text-xs text-[#8fa3c8]">Compared with the model’s {subject}. Choose a group to filter the shape list and focus its outlines.</p>
          <div role="radiogroup" aria-label="Filter shapes by review status" className="grid grid-cols-2 gap-2 sm:grid-cols-6">
            <label className="cursor-pointer">
              <input type="radio" name={`shape-group-${detail.sample_id}`} value="active" checked={viewGroup === "active"} onChange={() => chooseGroup("active")} disabled={groupsDisabled} data-testid="count-active" className="peer sr-only" />
              <span title="Show final, active annotations." className={`block rounded border p-2 text-start transition duration-150 hover:-translate-y-0.5 hover:shadow-md peer-focus-visible:ring-2 peer-focus-visible:ring-sky-300 ${viewGroup === "active" ? "border-sky-400 bg-sky-500/10 text-sky-100 ring-1 ring-sky-400/40" : "border-[#22315a] bg-[#0d1424] text-slate-300"}`}>
                <span className="block text-lg font-semibold tabular-nums">{activeRows.length}</span><span className="block text-[11px] opacity-90">Active shapes</span><span className="block text-[10px] opacity-70">Final result</span>
              </span>
            </label>
            <label className="cursor-pointer">
              <input type="radio" name={`shape-group-${detail.sample_id}`} value="all" checked={viewGroup === "all"} onChange={() => chooseGroup("all")} disabled={groupsDisabled || !rows.length} data-testid="count-all" className="peer sr-only" />
              <span title="Show active and removed shapes." className={`block rounded border p-2 text-start transition duration-150 hover:-translate-y-0.5 hover:shadow-md peer-focus-visible:ring-2 peer-focus-visible:ring-sky-300 ${viewGroup === "all" ? "border-sky-400 bg-sky-500/10 text-sky-100 ring-1 ring-sky-400/40" : "border-[#22315a] bg-[#0d1424] text-slate-300"}`}>
                <span className="block text-lg font-semibold tabular-nums">{rows.length}</span><span className="block text-[11px] opacity-90">All shapes</span><span className="block text-[10px] opacity-70">Including removed</span>
              </span>
            </label>
            {kinds.map((k) => {
              const group = rows.filter((row) => row.kind === k);
              return (
                <label key={k} className={`min-w-0 ${group.length ? "cursor-pointer" : "cursor-not-allowed"}`}>
                  <input type="radio" name={`shape-group-${detail.sample_id}`} value={k} checked={viewGroup === k} onChange={() => chooseGroup(k)} disabled={groupsDisabled || !group.length} data-testid={`count-${k}`} className="peer sr-only" />
                  <span title={`Show only ${CHANGE_WORD[k].toLowerCase()} shapes.`} className={`block rounded border p-2 text-start transition duration-150 hover:-translate-y-0.5 hover:shadow-md peer-focus-visible:ring-2 peer-focus-visible:ring-sky-300 ${CHANGE_TONE[k]} ${viewGroup === k ? "scale-[1.02] ring-2 ring-sky-300/60" : ""} ${!group.length ? "opacity-50" : ""}`}>
                    <span className="block text-lg font-semibold tabular-nums">{sum[k]}</span><span className="block text-[11px] opacity-90">{CHANGE_WORD[k]}</span><span className="block text-[10px] opacity-70">{CHANGE_HELP[k]}</span>
                  </span>
                </label>
              );
            })}
          </div>
          <section className="rounded border border-[#22315a] bg-[#0d1424] px-2.5 py-2" aria-label="Area and overlap details">
            <h3 className="text-[11px] font-medium text-[#8fa3c8]">Area and overlap</h3>
            <p className="mt-1 text-xs text-slate-300" data-testid="area-change">Model {fmtArea(sum.areaBefore)} → final {fmtArea(sum.areaAfter)} ({fmtDelta(sum.delta)}{sum.deltaPct != null ? `, ${sum.deltaPct >= 0 ? "+" : "−"}${Math.abs(Math.round(sum.deltaPct))}%` : ""}) · overlap with model {pct(detail.iou_model_vs_final ?? null)}</p>
          </section>
          {adminPanel ? adminPanel : (
            <section className="rounded border border-[#22315a] bg-[#0d1424] p-2" aria-label={viewTitle}>
              <div className="mb-1.5 flex items-center justify-between gap-2">
                <h3 className="text-xs font-semibold text-slate-100">{viewTitle} <span className="font-normal text-slate-400">· {visibleRows.length}</span></h3>
                {(focusedShapeId || focusId) && <button type="button" onClick={() => { setFocusId(null); onSelectionClear?.(); }} className="rounded px-2 py-1 text-[10px] text-sky-300 hover:bg-sky-400/10">Show group</button>}
              </div>
              {visibleRows.length ? <ul className="max-h-52 space-y-1 overflow-y-auto" aria-label={`${viewTitle} list`}>{visibleRows.map((row) => <Row key={row.id} r={row} />)}</ul>
                : <p className="text-xs text-slate-400">No shapes in this group. Choose All shapes to inspect the removed history.</p>}
            </section>
          )}
          {sum.untouched && rows.length > 0 && <p className="rounded border border-green-500/40 bg-green-500/10 px-2 py-1.5 text-xs text-green-300">Nothing changed; the reviewer confirmed the model’s outlines.</p>}
          {detail.decision === "no_change" && <p className="rounded border border-sky-500/40 bg-sky-500/10 px-2 py-1.5 text-xs text-sky-300">The reviewer says there is nothing to see here{sum.removed ? `; all ${sum.removed} model shapes were removed` : ""}.</p>}
          {rows.length === 0 && <p className="text-xs text-[#8fa3c8]">No shapes were saved with this correction.</p>}
        </div>
      </section>
    </>
  );
}

/** How big the first, quick copy of a catalogue picture is (longer side). The full picture loads behind it and replaces it when it is ready. */
const PREVIEW_MAX = 1280;

/**
 * Show a smaller copy of a picture at once and swap to the full one when it has loaded and decoded. Marking and editing work on a share of the picture's width and
 * height, so they line up on the copy exactly as on the full picture; nothing is lost, the editor just has something to show sooner. Pictures that cannot be shown
 * that way (no smaller copy, or a world-file position in full-picture pixels) are loaded in full straight away.
 */
function useProgressiveUrl(fullUrl: string | null | undefined, previewUrl: string | null, allowPreview: boolean): string | null {
  const [fullReady, setFullReady] = useState(false);
  useEffect(() => {
    setFullReady(false);
    if (!fullUrl || !previewUrl) return undefined;
    let live = true;
    // The quick copy first, then the full picture behind it: starting both together would let the big download starve the small one on a slow connection.
    const quick = new Image();
    const loadFull = () => {
      if (!live) return;
      const full = new Image();
      full.src = fullUrl;
      void full.decode().then(() => { if (live) setFullReady(true); }).catch(() => { if (live) setFullReady(true); });
    };
    quick.onload = loadFull;
    quick.onerror = loadFull;
    quick.src = previewUrl;
    return () => { live = false; quick.onload = null; quick.onerror = null; };
  }, [fullUrl, previewUrl]);
  if (!fullUrl) return null;
  return previewUrl && allowPreview && !fullReady ? previewUrl : fullUrl;
}

function OriginalImagery({ manifest, detail, overlayItems, focusId, legend, onBoxSelection, onAnnotationFocus, geometryEditing, onGeometryCommit, drawMode, drawPoints, onDrawPoint, drawColor }: { manifest: ReviewManifest; detail: SampleDetail; overlayItems: PreviewItem[]; focusId: string | null; legend: ChangeKind[]; onBoxSelection: (featureIds: string[]) => void; onAnnotationFocus: (featureId: string) => void; geometryEditing: { featureId: string; geometry: EditableGeometry } | null; onGeometryCommit: (geometry: EditableGeometry) => void; drawMode: boolean; drawPoints: Position[]; onDrawPoint: (point: Position) => void; drawColor?: string }) {
  const before = manifest.imagery.before;
  const after = manifest.imagery.after;
  const beforeFullUrl = before.mosaic_id != null ? mosaicImageUrl(before.mosaic_id) : before.image_url;
  const afterFullUrl = after.mosaic_id != null ? mosaicImageUrl(after.mosaic_id) : after.image_url;
  const overlaySide: "before" | "after" = detail.kind === "cloud" && detail.side ? detail.side : "after";
  const [view, setView] = useState<ViewState>(DEFAULT_VIEW);
  const [beforeAdjustments, setBeforeAdjustments] = useState<ImageAdjustments>(DEFAULT_IMAGE_ADJUSTMENTS);
  const [afterAdjustments, setAfterAdjustments] = useState<ImageAdjustments>(DEFAULT_IMAGE_ADJUSTMENTS);
  const [beforeAnnotationsVisible, setBeforeAnnotationsVisible] = useState(overlaySide === "before");
  const [afterAnnotationsVisible, setAfterAnnotationsVisible] = useState(overlaySide === "after");
  const [liveGeometry, setLiveGeometry] = useState<EditableGeometry | null>(null);
  const activeGeometry = liveGeometry ?? geometryEditing?.geometry ?? null;
  const imageGeometryEditing = geometryEditing && activeGeometry ? { featureId: geometryEditing.featureId, geometry: activeGeometry } : null;
  const previewGeometry = (geometry: EditableGeometry) => setLiveGeometry(geometry);
  const commitGeometry = (geometry: EditableGeometry) => { setLiveGeometry(null); onGeometryCommit(geometry); };
  useEffect(() => { setLiveGeometry(null); }, [detail.sample_id, geometryEditing?.featureId]);
  useEffect(() => { if (drawMode) setAfterAnnotationsVisible(true); }, [drawMode]);
  const [beforeState, setBeforeState] = useState<ImageState>(beforeFullUrl ? "loading" : "missing");
  const [afterState, setAfterState] = useState<ImageState>(afterFullUrl ? "loading" : "missing");
  const [beforeDimensions, setBeforeDimensions] = useState<ImageDimensions | null>(null);
  const [afterDimensions, setAfterDimensions] = useState<ImageDimensions | null>(null);
  const [beforeReference, setBeforeReference] = useState<ImageGeoReference | null>(null);
  const [afterReference, setAfterReference] = useState<ImageGeoReference | null>(null);
  const beforeUrl = useProgressiveUrl(beforeFullUrl, before.mosaic_id != null ? `${mosaicImageUrl(before.mosaic_id)}?max=${PREVIEW_MAX}` : null, beforeReference?.fractional !== false);
  const afterUrl = useProgressiveUrl(afterFullUrl, after.mosaic_id != null ? `${mosaicImageUrl(after.mosaic_id)}?max=${PREVIEW_MAX}` : null, afterReference?.fractional !== false);
  const drag = useRef<{ x: number; y: number; view: ViewState } | null>(null);
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const pinch = useRef<{ distance: number; view: ViewState } | null>(null);
  useEffect(() => {
    setView(DEFAULT_VIEW);
    setBeforeAdjustments(DEFAULT_IMAGE_ADJUSTMENTS);
    setAfterAdjustments(DEFAULT_IMAGE_ADJUSTMENTS);
    setBeforeAnnotationsVisible(overlaySide === "before");
    setAfterAnnotationsVisible(overlaySide === "after");
    setBeforeState(beforeFullUrl ? "loading" : "missing");
    setAfterState(afterFullUrl ? "loading" : "missing");
    setBeforeDimensions(null);
    setAfterDimensions(null);
    setBeforeReference(null);
    setAfterReference(null);
    let live = true;
    void Promise.all([loadImageGeoReference(before), loadImageGeoReference(after)]).then(([beforeGeo, afterGeo]) => {
      if (!live) return;
      setBeforeReference(beforeGeo);
      setAfterReference(afterGeo);
    });
    return () => { live = false; };
  }, [detail.sample_id, overlaySide, beforeFullUrl, before.world_file_url, before.mosaic_id, afterFullUrl, after.world_file_url, after.mosaic_id]);

  const onWheel = (event: WheelEvent, element: HTMLDivElement) => {
    event.preventDefault();
    event.stopPropagation();
    const rect = element.getBoundingClientRect();
    setView((current) => zoomView(current, event.deltaY < 0 ? 1 : -1, rect, { x: event.clientX - rect.left, y: event.clientY - rect.top }));
  };
  const onPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    pointers.current.set(event.pointerId, { x: event.clientX, y: event.clientY });
    event.currentTarget.setPointerCapture(event.pointerId);
    if (pointers.current.size >= 2) {
      const points = Array.from(pointers.current.values());
      const distance = Math.hypot(points[1].x - points[0].x, points[1].y - points[0].y);
      pinch.current = { distance: Math.max(distance, 1), view };
      drag.current = null;
      return;
    }
    drag.current = { x: event.clientX, y: event.clientY, view };
  };
  const onPointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (pointers.current.has(event.pointerId)) pointers.current.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (pinch.current && pointers.current.size >= 2) {
      const points = Array.from(pointers.current.values());
      const distance = Math.max(Math.hypot(points[1].x - points[0].x, points[1].y - points[0].y), 1);
      const center = { x: (points[0].x + points[1].x) / 2, y: (points[0].y + points[1].y) / 2 };
      const rect = event.currentTarget.getBoundingClientRect();
      setView(scaleViewAtPoint(pinch.current.view, pinch.current.view.scale * distance / pinch.current.distance, rect, { x: center.x - rect.left, y: center.y - rect.top }));
      return;
    }
    if (!drag.current) return;
    const rect = event.currentTarget.getBoundingClientRect();
    setView(clampView({ ...drag.current.view, x: drag.current.view.x + event.clientX - drag.current.x, y: drag.current.view.y + event.clientY - drag.current.y }, rect));
  };
  const onPointerUp = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);
    pointers.current.delete(event.pointerId);
    if (pointers.current.size < 2) pinch.current = null;
    drag.current = null;
  };
  const onDoubleClick = (event: ReactMouseEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    const rect = event.currentTarget.getBoundingClientRect();
    setView((current) => zoomView(current, 1, rect, { x: event.clientX - rect.left, y: event.clientY - rect.top }));
  };
  const setDimensions = (side: "before" | "after", event: SyntheticEvent<HTMLImageElement>) => {
    const image = event.currentTarget;
    const dimensions = image.naturalWidth > 0 && image.naturalHeight > 0 ? { width: image.naturalWidth, height: image.naturalHeight } : null;
    if (side === "before") setBeforeDimensions(dimensions);
    else setAfterDimensions(dimensions);
  };

  return (
    <section style={{ touchAction: "none", overscrollBehavior: "contain" }} className="overflow-hidden rounded-md border border-[#22315a] bg-[#0d1424]" aria-labelledby="correction-imagery-title">
      <h3 id="correction-imagery-title" className="sr-only">Linked before and after imagery comparison</h3>
      <div className="flex min-h-64 flex-col overflow-hidden rounded-md bg-[#0a1120] md:h-[clamp(16rem,44vh,34rem)] md:flex-row">
        <LinkedImagePane label="Past" date={before.date} url={beforeUrl} state={beforeState} view={view} dimensions={beforeDimensions} overlayItems={beforeAnnotationsVisible ? overlayItems : []} focusId={focusId} geoReference={beforeReference} showOverlay={beforeAnnotationsVisible} onToggleOverlay={() => setBeforeAnnotationsVisible((visible) => !visible)} onBoxSelect={onBoxSelection} onFocusAnnotation={onAnnotationFocus} onSetView={setView} geometryEditing={beforeAnnotationsVisible ? imageGeometryEditing : null} onGeometryPreview={previewGeometry} onGeometryCommit={commitGeometry} adjustments={beforeAdjustments} onAdjustmentsChange={setBeforeAdjustments} onLoad={(event) => { setBeforeState("ready"); setDimensions("before", event); }} onError={() => setBeforeState("error")} onWheel={onWheel} onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onDoubleClick={onDoubleClick} />
        <LinkedImagePane label="Present" date={after.date} url={afterUrl} state={afterState} view={view} dimensions={afterDimensions} overlayItems={afterAnnotationsVisible ? overlayItems : []} focusId={focusId} geoReference={afterReference} showOverlay={afterAnnotationsVisible} onToggleOverlay={() => setAfterAnnotationsVisible((visible) => !visible)} onBoxSelect={onBoxSelection} onFocusAnnotation={onAnnotationFocus} onSetView={setView} geometryEditing={afterAnnotationsVisible ? imageGeometryEditing : null} onGeometryPreview={previewGeometry} onGeometryCommit={commitGeometry} drawMode={drawMode} drawPoints={drawPoints} onDrawPoint={onDrawPoint} drawColor={drawColor} adjustments={afterAdjustments} onAdjustmentsChange={setAfterAdjustments} onLoad={(event) => { setAfterState("ready"); setDimensions("after", event); }} onError={() => setAfterState("error")} onWheel={onWheel} onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onDoubleClick={onDoubleClick} />
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[#22315a] bg-[#111a30] px-2.5 py-1.5 text-[11px] text-[#8fa3c8]">
        <span>Linked view · {Math.round(view.scale * 100)}% · scroll to zoom · drag to pan · Shift-drag to select annotations</span>
        <span className="flex flex-wrap items-center gap-3" aria-label="Correction overlay legend">{legend.map((k) => <span key={k} className="flex items-center gap-1"><i className="h-2 w-4 border-t-2" style={{ borderColor: PREVIEW_STYLE[KIND_OF[k][KIND_OF[k].length - 1]].stroke, borderTopStyle: k === "removed" ? "dashed" : "solid" }} />{CHANGE_WORD[k]}</span>)}{legend.includes("edited") && <span className="flex items-center gap-1"><i className="h-2 w-4 border-t border-dashed border-amber-400" />Before edit</span>}</span>
      </div>
    </section>
  );
}

/** What people corrected on change results: who, where, what they changed. These are the samples for teaching the model. */
export default function CorrectionsPage() {
  const [username, setUsername] = useState("");
  const [decision, setDecision] = useState("");
  const [applied, setApplied] = useState({ username: "", decision: "" });
  const data = useLoad(() => listAllSamples({ username: applied.username.trim() || undefined, decision: applied.decision || undefined, limit: 500 }), [applied.username, applied.decision]);
  const notice = useNotice();
  const act = useAction();
  const narrow = useNarrow();
  const items: SampleSummary[] = data.data?.items ?? [];
  const by = data.data?.by_decision ?? {};
  const [reviewing, setReviewing] = useState<SampleSummary | null>(null);
  const adminEditLock = useEditLock(reviewing ? { sample_id: reviewing.sample_id } : null, true);
  const [detail, setDetail] = useState<SampleDetail | null>(null);
  const [detailBusy, setDetailBusy] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [manifest, setManifest] = useState<ReviewManifest | null>(null);
  const [imageryBusy, setImageryBusy] = useState(false);
  const [imageryError, setImageryError] = useState<string | null>(null);
  const [selectedAdminFeatureIds, setSelectedAdminFeatureIds] = useState<string[]>([]);
  const [adminAnnotationFilter, setAdminAnnotationFilter] = useState<"active" | "all" | ChangeKind>("active");
  const [adminAnnotationSearch, setAdminAnnotationSearch] = useState("");
  const adminSelectionAnchor = useRef<string | null>(null);
  const [geometryEditingId, setGeometryEditingId] = useState<string | null>(null);
  const [geometryDraft, setGeometryDraft] = useState<EditableGeometry | null>(null);
  const [geometryPast, setGeometryPast] = useState<EditableGeometry[]>([]);
  const [geometryFuture, setGeometryFuture] = useState<EditableGeometry[]>([]);
  const [annotationDrawMode, setAnnotationDrawMode] = useState(false);
  const [annotationDrawPoints, setAnnotationDrawPoints] = useState<Position[]>([]);
  const [newAnnotationLabel, setNewAnnotationLabel] = useState<string>("");

  // Lock browser-level pinch zoom only while this review dialog is open. The
  // image panes still receive pointer events and implement their own linked
  // pinch zoom, so the page stays fixed while the imagery remains inspectable.
  useEffect(() => {
    if (!reviewing) return undefined;
    const viewport = document.querySelector<HTMLMetaElement>('meta[name="viewport"]');
    if (!viewport) return undefined;
    const previous = viewport.content;
    const base = previous.replace(/\s*,?\s*maximum-scale=[^,]+/gi, "").replace(/\s*,?\s*user-scalable=[^,]+/gi, "").replace(/,+\s*$/, "");
    viewport.content = `${base}, maximum-scale=1, user-scalable=no`;
    return () => { viewport.content = previous; };
  }, [Boolean(reviewing)]);

  useEffect(() => {
    let live = true;
    setDetail(null);
    setDetailError(null);
    setManifest(null);
    setImageryError(null);
    const key = reviewing ? reviewKeyFor(reviewing) : null;
    setImageryBusy(Boolean(key));
    if (!reviewing) { setImageryBusy(false); return () => { live = false; }; }
    setDetailBusy(true);
    void getSampleDetail(reviewing.sample_id).then((value) => {
      if (live) setDetail(value);
    }).catch((error: unknown) => {
      if (live) setDetailError(error instanceof Error ? error.message : "Could not load the correction details.");
    }).finally(() => {
      if (live) setDetailBusy(false);
    });
    if (key) {
      void fetchManifest(key).then((value) => {
        if (live) setManifest(value);
      }).catch((error: unknown) => {
        if (live) setImageryError(error instanceof Error ? error.message : "Could not load the original imagery.");
      }).finally(() => {
        if (live) setImageryBusy(false);
      });
    } else {
      setImageryBusy(false);
    }
    return () => { live = false; };
  }, [reviewing?.sample_id]);

  useEffect(() => {
    setSelectedAdminFeatureIds([]); setGeometryEditingId(null); setGeometryDraft(null); setGeometryPast([]); setGeometryFuture([]);
    adminSelectionAnchor.current = null;
    setAnnotationDrawMode(false); setAnnotationDrawPoints([]); setNewAnnotationLabel("");
    setAdminAnnotationFilter("active"); setAdminAnnotationSearch("");
  }, [reviewing?.sample_id]);

  const selectAdminAnnotation = (featureId: string, event: ReactMouseEvent<HTMLElement>, toggleSingle = false, selectionScope?: string[]) => {
    if (!detail) return;
    const ids = selectionScope ?? detail.features.filter((feature) => feature.status !== "deleted").map((feature) => feature.feature_id);
    const index = ids.indexOf(featureId);
    if (index < 0) return;
    const anchor = adminSelectionAnchor.current;
    const anchorIndex = anchor ? ids.indexOf(anchor) : -1;
    if (event.shiftKey && anchorIndex >= 0) {
      const range = ids.slice(Math.min(index, anchorIndex), Math.max(index, anchorIndex) + 1);
      setSelectedAdminFeatureIds((current) => event.ctrlKey || event.metaKey ? [...new Set([...current, ...range])] : range);
      return;
    }
    if (event.ctrlKey || event.metaKey || toggleSingle) {
      setSelectedAdminFeatureIds((current) => current.includes(featureId) ? current.filter((id) => id !== featureId) : [...current, featureId]);
    } else {
      setSelectedAdminFeatureIds([featureId]);
    }
    adminSelectionAnchor.current = featureId;
  };

  const saveAdminLabel = async (featureId: string, labelId: string) => {
    if (!detail || !adminEditLock.canEdit) return;
    const feature = detail.features.find((item) => item.feature_id === featureId);
    if (!feature || feature.status === "deleted") return;
    const result = await act.run(() => updateSavedAnnotations(detail.sample_id, [{ feature_id: featureId, label_id: labelId }], adminEditLock.token));
    if (!result.ok) return;
    notice.show("Annotation label updated. The correction is back in “To check”.");
    try { setDetail(await getSampleDetail(detail.sample_id)); } catch { /* The successful response remains available; reopening reloads it. */ }
    data.reload();
  };

  const deleteAdminSelection = async (featureIds = selectedAdminFeatureIds) => {
    if (!detail || !featureIds.length) return;
    const count = featureIds.length;
    if (count > 1 && !(await askConfirm({ title: "Delete the selected annotations?", message: `Delete ${count} selected annotations?`, confirmLabel: "Delete" }))) return;
    const result = await act.run(() => deleteSavedAnnotations(detail.sample_id, featureIds, adminEditLock.token));
    if (!result.ok) return;
    notice.show(`${result.value.deleted_count} annotation${result.value.deleted_count === 1 ? "" : "s"} removed from this correction. It is back to “To check”.`);
    setSelectedAdminFeatureIds([]);
    adminSelectionAnchor.current = null;
    try { setDetail(await getSampleDetail(detail.sample_id)); } catch { /* Keep the successful response visible; the next open reloads the sample. */ }
    data.reload();
  };

  const restoreAdminAnnotation = async (featureId: string) => {
    if (!detail || !adminEditLock.canEdit) return;
    const result = await act.run(() => restoreSavedAnnotation(detail.sample_id, featureId, adminEditLock.token));
    if (!result.ok) return;
    notice.show("Annotation restored to the correction. Review it, then approve when ready.");
    setAdminAnnotationFilter("active");
    setAdminAnnotationSearch("");
    setSelectedAdminFeatureIds([featureId]);
    adminSelectionAnchor.current = featureId;
    try { setDetail(await getSampleDetail(detail.sample_id)); } catch { /* The restore succeeded; reopening reloads its canonical geometry. */ }
    data.reload();
  };

  const selectAllAdminFeatures = (visibleIds?: string[]) => {
    if (!detail) return;
    const ids = visibleIds ?? detail.features.filter((feature) => feature.status !== "deleted").map((feature) => feature.feature_id);
    setSelectedAdminFeatureIds(ids);
    adminSelectionAnchor.current = ids[0] ?? null;
  };

  const beginGeometryEdit = (featureId = selectedAdminFeatureIds.length === 1 ? selectedAdminFeatureIds[0] : null) => {
    if (!detail || !featureId || !adminEditLock.canEdit) return;
    const feature = detail.features.find((item) => item.feature_id === featureId);
    const geometry = editableGeometry(feature?.geometry);
    if (!feature || feature.status === "deleted" || !geometry) { notice.show("This annotation geometry cannot be edited."); return; }
    setSelectedAdminFeatureIds([featureId]);
    adminSelectionAnchor.current = featureId;
    setGeometryEditingId(feature.feature_id); setGeometryDraft(geometry); setGeometryPast([]); setGeometryFuture([]);
  };

  const commitGeometry = (geometry: EditableGeometry) => {
    if (!geometryDraft) return;
    setGeometryPast((history) => [...history.slice(-99), geometryDraft]);
    setGeometryFuture([]); setGeometryDraft(geometry);
  };

  const undoGeometry = () => {
    if (!geometryDraft || !geometryPast.length) return;
    setGeometryFuture((future) => [geometryDraft, ...future]);
    setGeometryDraft(geometryPast[geometryPast.length - 1]); setGeometryPast((history) => history.slice(0, -1));
  };

  const redoGeometry = () => {
    if (!geometryDraft || !geometryFuture.length) return;
    setGeometryPast((history) => [...history, geometryDraft]);
    setGeometryDraft(geometryFuture[0]); setGeometryFuture((future) => future.slice(1));
  };

  const saveGeometry = async () => {
    if (!detail || !geometryEditingId || !geometryDraft) return;
    const result = await act.run(() => updateSavedAnnotations(detail.sample_id, [{ feature_id: geometryEditingId, geometry: geometryDraft }], adminEditLock.token));
    if (!result.ok) return;
    notice.show("Geometry saved. The correction is back in “To check”.");
    try { setDetail(await getSampleDetail(detail.sample_id)); } catch { /* The save succeeded; reopening reloads the canonical geometry. */ }
    setGeometryEditingId(null); setGeometryDraft(null); setGeometryPast([]); setGeometryFuture([]);
    data.reload();
  };

  const cancelGeometry = () => { setGeometryEditingId(null); setGeometryDraft(null); setGeometryPast([]); setGeometryFuture([]); };

  const startAnnotationDraw = () => {
    if (!adminEditLock.canEdit || !manifest || geometryEditingId) return;
    setSelectedAdminFeatureIds([]); setAnnotationDrawPoints([]); setAnnotationDrawMode(true);
  };
  const cancelAnnotationDraw = () => { setAnnotationDrawMode(false); setAnnotationDrawPoints([]); };
  const saveNewAnnotation = async () => {
    if (!detail || !adminEditLock.canEdit || annotationDrawPoints.length < 3) return;
    const geometry: EditableGeometry = { type: "Polygon", coordinates: [[...annotationDrawPoints, annotationDrawPoints[0]]] };
    const result = await act.run(() => updateSavedAnnotations(detail.sample_id, [], adminEditLock.token, [{ geometry, label_id: newAnnotationLabel || undefined }]));
    if (!result.ok) return;
    notice.show("New annotation added. The correction is back in “To check”.");
    setAnnotationDrawMode(false); setAnnotationDrawPoints([]);
    setSelectedAdminFeatureIds(result.value.feature_ids);
    try { setDetail(await getSampleDetail(detail.sample_id)); } catch { /* The successful response remains available; reopening reloads it. */ }
    data.reload();
  };

  const mark = async (id: string, status: "approved" | "rejected") => {
    const r = await act.run(() => setSampleStatus(id, status, adminEditLock.token));
    if (r.ok) {
      notice.show(status === "approved" ? "Correction accepted." : "Correction rejected as not usable.");
      setReviewing(null);
      setDetail(null);
      data.reload();
    }
  };

  const reviewIndex = reviewing ? items.findIndex((item) => item.sample_id === reviewing.sample_id) : -1;
  const adminAnnotationRows = (detail?.features ?? []).map((feature, index) => ({ feature, number: index + 1 }));
  const adminAnnotationKinds = new Map(detail ? detailRows(detail).map((row) => [row.id, row.kind]) : []);
  const adminEdits = useMemo(() => adminAnnotationEdits(detail?.ops ?? [], detail?.features ?? []), [detail?.ops, detail?.features]);
  const visibleAdminAnnotationRows = adminAnnotationRows.filter(({ feature, number }) => {
    const removed = feature.status === "deleted";
    if (adminAnnotationFilter === "active" && removed) return false;
    if (adminAnnotationFilter !== "active" && adminAnnotationFilter !== "all" && adminAnnotationKinds.get(feature.feature_id) !== adminAnnotationFilter) return false;
    const label = String(feature.label ?? feature.properties.label ?? "Others");
    const query = adminAnnotationSearch.trim().toLocaleLowerCase();
    return !query || `annotation ${number} ${feature.feature_id} ${label} ${removed ? "removed deleted" : feature.status}`.toLocaleLowerCase().includes(query);
  });
  const adminChangedRows = adminAnnotationFilter === "active" ? visibleAdminAnnotationRows.filter(({ feature }) => adminEdits.has(feature.feature_id)) : [];
  const otherActiveRows = adminAnnotationFilter === "active" ? visibleAdminAnnotationRows.filter(({ feature }) => !adminEdits.has(feature.feature_id)) : [];
  const selectableAdminFeatureIds = visibleAdminAnnotationRows.filter(({ feature }) => feature.status !== "deleted").map(({ feature }) => feature.feature_id);
  const adminAnnotationHeading = adminAnnotationFilter === "active" ? "Active annotations" : adminAnnotationFilter === "all" ? "All annotations" : `${CHANGE_WORD[adminAnnotationFilter]} annotations`;
  const moveReview = (direction: -1 | 1) => {
    const nextIndex = reviewIndex + direction;
    if (nextIndex >= 0 && nextIndex < items.length && !act.busy) setReviewing(items[nextIndex]);
  };

  const renderAdminAnnotationRow = ({ feature, number }: (typeof adminAnnotationRows)[number]): ReactNode => {
    const removed = feature.status === "deleted";
    const label = feedbackLabelForProperties({ ...feature.properties, label: feature.label ?? feature.properties.label, color: feature.color ?? feature.properties.color });
    const selected = selectedAdminFeatureIds.includes(feature.feature_id);
    const adminEdit = adminEdits.get(feature.feature_id);
    const actor = adminEdit?.actor?.replace(/^user:/, "") ?? "an administrator";
    const timestamp = adminEdit?.at ? formatDateTimeSeconds(adminEdit.at) : "";
    const labelName = label?.name ?? "Unlabeled";
    const labelColor = label?.color ?? UNLABELED_FEEDBACK_COLOR;
    return <li id={`annotation-${feature.feature_id}`} key={feature.feature_id} className={`flex flex-wrap items-center gap-2 rounded border px-2 py-1.5 transition ${selected ? "border-amber-400 bg-amber-500/10 ring-1 ring-amber-300/30" : removed ? "border-red-900/50 bg-red-950/20 text-muted-foreground" : adminEdit ? "border-sky-800/60 bg-sky-950/15 hover:border-sky-600/70" : "bg-background/60 hover:border-[#3a4f8a]"}`}>
      {!removed && <input type="checkbox" aria-label={`Select annotation ${number}`} checked={selected} disabled={!adminEditLock.canEdit || act.busy || Boolean(geometryEditingId) || annotationDrawMode} onClick={(event) => { event.preventDefault(); selectAdminAnnotation(feature.feature_id, event, true, selectableAdminFeatureIds); }} readOnly className="h-4 w-4 shrink-0 accent-primary" />}
      <button type="button" aria-pressed={selected} title={removed ? "This annotation was removed; restore it to edit it again." : "Click to select; Ctrl/⌘-click toggles; Shift-click selects a range"} disabled={removed || !adminEditLock.canEdit || act.busy || Boolean(geometryEditingId) || annotationDrawMode} onClick={(event) => selectAdminAnnotation(feature.feature_id, event, false, selectableAdminFeatureIds)} className="min-w-0 flex-1 truncate text-start disabled:cursor-default">Annotation {number}</button>
      {removed ? <Badge tone="bad">Removed</Badge> : feature.status === "edited" ? <Badge tone="warn">Edited</Badge> : feature.status === "added" ? <Badge tone="ok">Added</Badge> : <Badge tone="neutral">Active</Badge>}
      {adminEdit && <span title={`Updated by ${actor}${timestamp ? ` · ${timestamp}` : ""}`}><Badge tone="info">Admin updated</Badge></span>}
      <span className="inline-flex shrink-0 items-center gap-1.5 rounded border bg-background/70 px-2 py-1 text-xs" title={`Label: ${labelName}`}>
        <i className="h-2.5 w-2.5 rounded-full ring-1 ring-black/25" style={{ backgroundColor: labelColor }} aria-hidden="true" />
        <span className="sr-only">{labelName}</span>
        {removed && <span>{labelName}</span>}
      </span>
      {!removed && <Select aria-label={`Label for annotation ${number}`} value={label?.id ?? "others"} disabled={!adminEditLock.canEdit || act.busy || Boolean(geometryEditingId) || annotationDrawMode} onChange={(event) => void saveAdminLabel(feature.feature_id, event.target.value)}>
        {GIAS_FEEDBACK_LABELS.map((option) => <option key={option.id} value={option.id}>{option.name}</option>)}
      </Select>}
      {!removed && <>
        <Button type="button" size="sm" variant="outline" className="h-7" disabled={!adminEditLock.canEdit || act.busy || Boolean(geometryEditingId) || annotationDrawMode} onClick={() => beginGeometryEdit(feature.feature_id)}><Pencil className="me-1 h-3.5 w-3.5" aria-hidden="true" />Edit</Button>
        <Button type="button" size="icon" variant="ghost" className="h-7 w-7 text-destructive" aria-label={`Delete annotation ${number}`} title={`Delete annotation ${number}`} disabled={!adminEditLock.canEdit || act.busy || Boolean(geometryEditingId) || annotationDrawMode} onClick={() => void deleteAdminSelection([feature.feature_id])}><Trash2 className="h-3.5 w-3.5" aria-hidden="true" /></Button>
      </>}
      {removed && <Button type="button" size="sm" variant="outline" className="h-7" disabled={!adminEditLock.canEdit || act.busy || (!feature.geometry && !feature.original_geometry)} title={!feature.geometry && !feature.original_geometry ? "This older removal has no saved geometry to restore." : "Restore this annotation to the correction"} onClick={() => void restoreAdminAnnotation(feature.feature_id)}>Restore</Button>}
    </li>;
  };

  // Keep the validation workflow fast for people reviewing many samples. Text
  // fields and buttons retain their normal browser shortcuts; Y/N and the
  // arrow keys only apply while the dialog itself is being inspected.
  useEffect(() => {
    if (!reviewing) return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target;
      if (target instanceof HTMLElement && target.closest("input, textarea, select, button, [contenteditable='true']")) return;
      if (event.key === "ArrowLeft") { event.preventDefault(); moveReview(-1); }
      else if (event.key === "ArrowRight") { event.preventDefault(); moveReview(1); }
      else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z" && geometryEditingId) { event.preventDefault(); event.shiftKey ? redoGeometry() : undoGeometry(); }
      else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "y" && geometryEditingId) { event.preventDefault(); redoGeometry(); }
      else if (event.key.toLowerCase() === "y" && detail && !detailBusy && adminEditLock.canEdit) { event.preventDefault(); void mark(detail.sample_id, "approved"); }
      else if (event.key.toLowerCase() === "n" && detail && !detailBusy && adminEditLock.canEdit) { event.preventDefault(); void mark(detail.sample_id, "rejected"); }
      else if ((event.key === "Delete" || event.key === "Backspace") && selectedAdminFeatureIds.length && !geometryEditingId && adminEditLock.canEdit) { event.preventDefault(); void deleteAdminSelection(); }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [reviewing?.sample_id, reviewIndex, detail?.sample_id, detailBusy, act.busy, adminEditLock.canEdit, selectedAdminFeatureIds, geometryEditingId, geometryPast, geometryFuture, geometryDraft]);

  const adminAnnotationsPanel = detail ? (
    <section className="space-y-2 rounded-lg border bg-background/50 p-3" aria-label="Review and edit annotations">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="me-auto font-semibold">{adminAnnotationHeading}</h3>
        {!geometryEditingId && !annotationDrawMode && <Button type="button" size="sm" variant="outline" className="h-7" onClick={startAnnotationDraw} disabled={!adminEditLock.canEdit || act.busy || !manifest?.imagery.after.image_url}><Pencil className="me-1 h-3.5 w-3.5" aria-hidden="true" />Add annotation</Button>}
        {geometryEditingId && geometryDraft && <>
          <span className="text-xs text-yellow-300">Drag vertices or the shape. Click an edge to add a corner; select a corner and press Delete to remove it.</span>
          <Button type="button" size="sm" variant="outline" className="h-7" onClick={undoGeometry} disabled={!geometryPast.length}><Undo2 className="me-1 h-3.5 w-3.5" aria-hidden="true" />Undo</Button>
          <Button type="button" size="sm" variant="outline" className="h-7" onClick={redoGeometry} disabled={!geometryFuture.length}><Redo2 className="me-1 h-3.5 w-3.5" aria-hidden="true" />Redo</Button>
          <Button type="button" size="sm" variant="default" className="h-7" onClick={() => void saveGeometry()} disabled={!adminEditLock.canEdit || act.busy || !geometryPast.length}><Check className="me-1 h-3.5 w-3.5" aria-hidden="true" />Save geometry</Button>
          <Button type="button" size="sm" variant="ghost" className="h-7" onClick={cancelGeometry} disabled={act.busy}>Cancel</Button>
        </>}
        {!geometryEditingId && !annotationDrawMode && selectableAdminFeatureIds.length > 0 && selectedAdminFeatureIds.length < selectableAdminFeatureIds.length && <Button type="button" size="sm" variant="ghost" className="h-7" onClick={() => selectAllAdminFeatures(selectableAdminFeatureIds)} disabled={!adminEditLock.canEdit || act.busy}>Select all visible</Button>}
        {selectedAdminFeatureIds.length > 0 && <>
          <span className="text-xs text-muted-foreground">{selectedAdminFeatureIds.length} selected</span>
          <Button type="button" size="sm" variant="ghost" className="h-7" onClick={() => { setSelectedAdminFeatureIds([]); adminSelectionAnchor.current = null; }} disabled={Boolean(geometryEditingId) || annotationDrawMode}>Deselect</Button>
          <Button type="button" size="sm" variant="destructive" className="h-7" onClick={() => void deleteAdminSelection()} disabled={!adminEditLock.canEdit || act.busy || Boolean(geometryEditingId) || annotationDrawMode}><Trash2 className="me-1 h-3.5 w-3.5" aria-hidden="true" />Delete selected</Button>
        </>}
      </div>
      <LabelColorKey />
      {annotationDrawMode && <div className="flex flex-wrap items-center gap-2 rounded-md border border-emerald-500/30 bg-emerald-500/5 p-2" role="status">
        <span className="me-auto text-xs">Click the <strong>After</strong> image to add polygon corners ({annotationDrawPoints.length} placed).</span>
        <Select aria-label="New annotation label" value={newAnnotationLabel} disabled={!adminEditLock.canEdit || act.busy} onChange={(event) => setNewAnnotationLabel(event.target.value)}>
          <option value="">No label (unlabeled)</option>
          {GIAS_FEEDBACK_LABELS.map((label) => <option key={label.id} value={label.id}>{label.name}</option>)}
        </Select>
        <Button type="button" size="sm" variant="outline" className="h-7" onClick={() => setAnnotationDrawPoints((points) => points.slice(0, -1))} disabled={!annotationDrawPoints.length || act.busy}>Undo corner</Button>
        <Button type="button" size="sm" variant="default" className="h-7" onClick={() => void saveNewAnnotation()} disabled={!adminEditLock.canEdit || act.busy || annotationDrawPoints.length < 3}><Check className="me-1 h-3.5 w-3.5" aria-hidden="true" />Save annotation</Button>
        <Button type="button" size="sm" variant="ghost" className="h-7" onClick={cancelAnnotationDraw} disabled={act.busy}>Cancel</Button>
      </div>}
      {visibleAdminAnnotationRows.length > 12 || adminAnnotationSearch ? <Input aria-label="Find an annotation" value={adminAnnotationSearch} onChange={(event) => setAdminAnnotationSearch(event.target.value)} placeholder="Find by number, label or ID" className="h-8 w-full" /> : null}
      <ul className="max-h-72 space-y-1 overflow-y-auto" aria-label={adminAnnotationHeading}>
        {adminAnnotationFilter === "active" && adminChangedRows.length > 0 ? <>
          <li className="flex items-center justify-between gap-2 rounded bg-sky-950/90 px-2 py-1.5 text-xs text-sky-100" aria-label="Annotations changed during admin review">
            <span className="font-semibold">Changed by admin</span><span className="tabular-nums text-sky-200">{adminChangedRows.length}</span>
          </li>
          {adminChangedRows.map(renderAdminAnnotationRow)}
          {otherActiveRows.length > 0 && <li className="flex items-center justify-between gap-2 rounded bg-background/95 px-2 py-1.5 text-xs text-muted-foreground"><span className="font-semibold">Other active annotations</span><span className="tabular-nums">{otherActiveRows.length}</span></li>}
          {otherActiveRows.map(renderAdminAnnotationRow)}
        </> : visibleAdminAnnotationRows.map(renderAdminAnnotationRow)}
      </ul>
      {visibleAdminAnnotationRows.length === 0 && <p className="rounded-md border border-dashed p-3 text-center text-xs text-muted-foreground">{adminAnnotationSearch ? "No annotations match your search." : adminAnnotationFilter === "removed" ? "No removed annotations to restore." : adminAnnotationFilter === "active" ? "No active annotations." : adminAnnotationFilter === "all" ? "No annotations were saved with this correction." : `No ${CHANGE_WORD[adminAnnotationFilter].toLowerCase()} annotations.`}</p>}
    </section>
  ) : null;

  const exportRows = () => downloadExcel("geoint-corrections", [
    { key: "created_at", label: "Submitted at" }, { key: "username", label: "Person" }, { key: "location_name", label: "Location" },
    { key: "before_date", label: "Before date" }, { key: "after_date", label: "After date" }, { key: "decision", label: "Decision" },
    { key: "n_kept", label: "Kept" }, { key: "n_edited", label: "Edited" }, { key: "n_deleted", label: "Removed" }, { key: "n_added", label: "Added" },
    { key: "note", label: "Note" }, { key: "review_status", label: "Review status" }, { key: "reviewed_by", label: "Reviewed by" }, { key: "reviewed_at", label: "Reviewed at" },
  ], items.map((s) => ({ ...s, created_at: s.created_at ? formatDateTimeSeconds(s.created_at) : "", before_date: formatDate(s.before_date, ""), after_date: formatDate(s.after_date, ""), reviewed_at: s.reviewed_at ? formatDateTimeSeconds(s.reviewed_at) : "" })));

  return (
    <div className="space-y-4">
      <PageHeader title="Corrections" description="What people changed on change-detection results: who corrected what, and where. Review the exact edit before approving it as a trusted sample." actions={<div className="flex flex-wrap gap-2"><Button type="button" variant="outline" onClick={exportRows} disabled={!items.length}><Download className="me-1 h-4 w-4" aria-hidden="true" />Excel</Button><Button variant="ghost" asChild><a href={SAMPLES_EXPORT_URL}>JSON Lines</a></Button></div>} />
      {notice.node}
      <ErrorNote error={act.error ?? data.error} onRetry={data.reload} />
      <div className="grid grid-cols-3 gap-2 sm:gap-3" aria-label="Totals">
        {(["accepted", "corrected", "no_change"] as const).map((k) => (
          <Card key={k} className="p-3"><div className="text-2xl font-semibold tabular-nums">{by[k] ?? 0}</div><div className="text-sm text-muted-foreground">{WORD[k]}</div></Card>
        ))}
      </div>
      <form className="flex flex-wrap items-end gap-3" onSubmit={(e) => { e.preventDefault(); setApplied({ username, decision }); }}>
        <Field label="Person">{(id) => <Input id={id} className="w-48" placeholder="username" value={username} onChange={(e) => setUsername(e.target.value)} />}</Field>
        <Field label="Kind">{(id) => <Select id={id} value={decision} onChange={(e) => setDecision(e.target.value)}><option value="">All</option><option value="corrected">Corrected</option><option value="accepted">Correct as drawn</option><option value="no_change">No change</option></Select>}</Field>
        <Button type="submit">Show</Button>
      </form>
      {items.length > 0 && narrow ? (
        <ul className="space-y-2" aria-label="Corrections">
          {items.map((s) => (
            <li key={s.sample_id} className="space-y-1.5 rounded-lg border bg-card p-3 text-sm">
              <div className="flex flex-wrap items-center gap-2"><Badge tone={TONE[s.decision] ?? "info"}>{WORD[s.decision] ?? s.decision}</Badge>
                {s.review_status === "approved" ? <Badge tone="ok">Approved</Badge> : s.review_status === "rejected" ? <Badge tone="bad">Not usable</Badge> : <Badge tone="neutral">To check</Badge>}
                <span className="ms-auto text-xs text-muted-foreground">{s.created_at ? formatDateTimeSeconds(s.created_at) : "—"}</span></div>
              <div className="break-words font-medium">{s.location_name ?? "—"}</div>
              <div className="break-words text-xs text-muted-foreground">{s.username ?? "—"} · {formatDate(s.before_date, "?")} → {formatDate(s.after_date, "?")}</div>
              <div className="text-xs">{s.n_kept} kept · {s.n_edited} reshaped · {s.n_deleted} removed · {s.n_added} drawn · {km(s.model_area_sq_m)} → {km(s.final_area_sq_m)} · overlap {pct(s.iou_model_vs_final)}</div>
              {s.note ? <div className="break-words text-xs text-muted-foreground">“{s.note}”</div> : null}
              {s.reviewed_at && <div className="text-xs text-muted-foreground">Reviewed by {s.reviewed_by ?? "—"} at {formatDateTimeSeconds(s.reviewed_at)}</div>}
              <Button size="sm" variant={s.review_status === "submitted" ? "default" : "outline"} onClick={() => setReviewing(s)}><Eye className="me-1 h-4 w-4" aria-hidden="true" />{s.review_status === "submitted" ? "Review" : "Review again"}</Button>
            </li>
          ))}
        </ul>
      ) : null}
      {items.length === 0 ? <p className="text-sm text-muted-foreground">{data.loading ? "Loading…" : "Nothing has been submitted yet. People send corrections from the review beside the map (Edit → Save my review)."}</p> : (
        <Card className="p-0 overflow-hidden shadow-sm">
          <div className="relative max-h-[clamp(20rem,65vh,44rem)] overflow-auto rounded-xl border border-border bg-card">
            <Table>
              <TableHeader className="sticky top-0 z-20 bg-muted/95 backdrop-blur shadow-sm">
                <TableRow>
                  <TableHead className="min-w-[13rem]">Place & dates</TableHead>
                  <TableHead className="min-w-[8rem]">Person</TableHead>
                  <TableHead className="min-w-[6rem]">Kind</TableHead>
                  <TableHead className="min-w-[14rem]">What changed & area</TableHead>
                  <TableHead className="min-w-[9rem]">Status</TableHead>
                  <TableHead className="sticky right-0 z-20 bg-muted/95 backdrop-blur text-right shadow-[-8px_0_12px_-4px_rgba(0,0,0,0.15)]"><span className="sr-only">Actions</span></TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {items.map((s) => (
                  <TableRow key={s.sample_id} className="group hover:bg-muted/40">
                    <TableCell className="max-w-[16rem]">
                      <div className="font-medium text-foreground truncate" title={s.location_name ?? ""}>{s.location_name ?? "—"}</div>
                      <div className="text-xs text-muted-foreground">{formatDate(s.before_date, "?")} → {formatDate(s.after_date, "?")}</div>
                      <div className="text-[11px] text-muted-foreground/75 mt-0.5">{s.created_at ? formatDateTimeSeconds(s.created_at) : "—"} · {s.source_kind === "assistant" ? "assistant" : s.source_kind === "alert" ? "alert" : "other"}</div>
                    </TableCell>
                    <TableCell className="max-w-[10rem] truncate font-medium text-xs" title={s.username ?? ""}>{s.username ?? "—"}</TableCell>
                    <TableCell><Badge tone={TONE[s.decision] ?? "info"}>{WORD[s.decision] ?? s.decision}</Badge></TableCell>
                    <TableCell className="text-xs space-y-0.5">
                      <div className="text-foreground">{s.n_kept} kept · {s.n_edited} reshaped · {s.n_deleted} removed · {s.n_added} drawn</div>
                      <div className="text-muted-foreground">{km(s.model_area_sq_m)} → {km(s.final_area_sq_m)} · <span title="Model overlap">{pct(s.iou_model_vs_final)} overlap</span></div>
                      {s.note ? <div className="truncate text-muted-foreground/90 italic max-w-xs" title={s.note}>“{s.note}”</div> : null}
                    </TableCell>
                    <TableCell className="whitespace-nowrap">
                      {s.review_status === "approved" ? <Badge tone="ok">Approved</Badge> : s.review_status === "rejected" ? <Badge tone="bad">Not usable</Badge> : <Badge tone="neutral">To check</Badge>}
                      <div className="mt-1 text-[11px] text-muted-foreground">{s.reviewed_at ? `${s.reviewed_by ?? "—"} · ${formatDate(s.reviewed_at)}` : "Awaiting review"}</div>
                    </TableCell>
                    <TableCell className="sticky right-0 z-10 bg-card/95 backdrop-blur group-hover:bg-muted/70 transition-colors text-right whitespace-nowrap shadow-[-8px_0_12px_-4px_rgba(0,0,0,0.15)]">
                      <Button size="sm" variant={s.review_status === "submitted" ? "default" : "outline"} onClick={() => setReviewing(s)}><Eye className="me-1 h-3.5 w-3.5" />{s.review_status === "submitted" ? "Review" : "Review again"}</Button>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        </Card>
      )}
      <Dialog open={Boolean(reviewing)} onOpenChange={(open) => { if (!open && !act.busy) { setReviewing(null); setDetail(null); } }}>
        <DialogContent style={{ touchAction: "pan-y" }} bodyClassName="flex min-h-0 flex-1 flex-col gap-0 overflow-hidden bg-[#0d1424] p-0" className="h-[min(94dvh,calc(100dvh-1.5rem))] max-h-[min(94dvh,calc(100dvh-1.5rem))] w-[min(96vw,calc(100vw-1.5rem))] max-w-[1500px] border-[#22315a] bg-[#0d1424] text-slate-100 flex flex-col">
          <DialogHeader className="shrink-0 border-b p-3 sm:p-4">
            <div className="flex flex-wrap items-start justify-between gap-3 pe-6">
              <div>
                <DialogTitle>Validate correction</DialogTitle>
                <DialogDescription>Compare the original imagery with the overlay, then choose Yes or No.</DialogDescription>
              </div>
              {reviewing && items.length > 1 && <div className="flex items-center gap-1" aria-label="Correction navigation">
                <Button type="button" size="icon" variant="outline" className="h-8 w-8" disabled={reviewIndex <= 0 || act.busy} onClick={() => moveReview(-1)} aria-label="Previous correction" title="Previous correction (Left arrow)"><ChevronLeft className="h-4 w-4" /></Button>
                <span className="min-w-16 text-center text-xs tabular-nums text-muted-foreground">{reviewIndex >= 0 ? `${reviewIndex + 1} / ${items.length}` : "—"}</span>
                <Button type="button" size="icon" variant="outline" className="h-8 w-8" disabled={reviewIndex < 0 || reviewIndex >= items.length - 1 || act.busy} onClick={() => moveReview(1)} aria-label="Next correction" title="Next correction (Right arrow)"><ChevronRight className="h-4 w-4" /></Button>
              </div>}
            </div>
          </DialogHeader>
          <div className="min-h-0 flex-1 space-y-3 sm:space-y-4 overflow-y-auto overscroll-contain p-2.5 sm:p-4">
          {detailBusy && <p className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />Loading the saved correction…</p>}
          {detailError && <p role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 p-2 text-sm text-destructive">{detailError}</p>}
          {detail && (
            <div className="space-y-3 sm:space-y-4 text-sm">
              <div className="grid gap-2 rounded-lg border bg-muted/20 p-2.5 sm:p-3 text-xs sm:grid-cols-4">
                <div><span className="text-muted-foreground">Submitted by</span><div className="font-medium truncate" title={detail.username ?? ""}>{detail.username ?? "—"}</div></div>
                <div><span className="text-muted-foreground">Submitted at</span><div className="font-medium">{detail.created_at ? formatDateTimeSeconds(detail.created_at) : "—"}</div></div>
                <div><span className="text-muted-foreground">Place</span><div className="font-medium truncate" title={detail.location_name ?? ""}>{detail.location_name ?? "—"}</div></div>
                <div><span className="text-muted-foreground">Dates</span><div className="font-medium">{formatDate(detail.before_date, "?")} → {formatDate(detail.after_date, "?")}</div></div>
              </div>
              <div className="flex flex-wrap items-center gap-2 rounded-lg border bg-background/70 px-3 py-2 text-xs">
                {detail.review_status === "approved" ? <Badge tone="ok">Approved</Badge> : detail.review_status === "rejected" ? <Badge tone="bad">Not usable</Badge> : <Badge tone="neutral">Awaiting decision</Badge>}
                <span className="text-muted-foreground">Validate the submitted polygons against the imagery and the model outline.</span>
                <span className="ms-auto inline-flex items-center gap-1 text-muted-foreground"><Keyboard className="h-3.5 w-3.5" aria-hidden="true" />Y = Yes · N = No</span>
              </div>
              {adminEditLock.state === "readonly" && <div role="status" className="flex flex-wrap items-center gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-800 dark:text-amber-200">
                <span className="me-auto">{adminEditLock.ownerSameAccount ? <>This correction is open for editing in another session of your account.</> : <>This correction is being edited by <strong>{adminEditLock.owner}</strong>.</>} You can inspect it in read-only mode.</span>
                {adminEditLock.ownerSameAccount && <Button type="button" size="sm" variant="outline" className="h-7" onClick={() => void adminEditLock.retry()}>Edit in this tab</Button>}
              </div>}
              {adminEditLock.state === "acquiring" && <p role="status" className="rounded-lg border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">Checking the correction’s editing lock…</p>}
              {adminEditLock.state === "unavailable" && <div role="alert" className="flex flex-wrap items-center gap-2 rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive"><span className="me-auto">{adminEditLock.message ?? "The editing lock could not be confirmed. Changes are disabled."}</span><Button type="button" size="sm" variant="outline" className="h-7" onClick={() => void adminEditLock.retry()}>Retry lock</Button></div>}
              {imageryBusy && <p className="flex items-center gap-2 text-xs text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />Loading the original before and after images…</p>}
              {imageryError && <p role="alert" className="rounded-md border border-amber-500/40 bg-amber-500/10 p-2 text-xs text-amber-700 dark:text-amber-300">The correction is available, but the original imagery could not be loaded: {imageryError}</p>}
              {!manifest && !imageryBusy && <div className="rounded-lg border border-dashed p-3 text-xs text-muted-foreground">The original before/after imagery is not available for this saved result.</div>}
              <CorrectionCompare manifest={manifest} detail={detail} selectedFeatureIds={selectedAdminFeatureIds} onSelectionClear={() => { setSelectedAdminFeatureIds([]); adminSelectionAnchor.current = null; }} onAnnotationFocus={(id) => { setSelectedAdminFeatureIds([id]); adminSelectionAnchor.current = id; }} onGroupChange={(group) => { setAdminAnnotationFilter(group); setAdminAnnotationSearch(""); }} viewGroupValue={adminAnnotationFilter} onBoxSelection={(ids) => setSelectedAdminFeatureIds((current) => [...new Set([...current, ...ids.filter((id) => detail.features.find((feature) => feature.feature_id === id)?.status !== "deleted")])])} geometryEditing={geometryEditingId && geometryDraft ? { featureId: geometryEditingId, geometry: geometryDraft } : null} onGeometryCommit={commitGeometry} drawMode={annotationDrawMode} drawPoints={annotationDrawPoints} onDrawPoint={(point) => setAnnotationDrawPoints((points) => [...points, point])} drawColor={newAnnotationLabel ? (GIAS_FEEDBACK_LABELS.find((l) => l.id === newAnnotationLabel)?.color ?? UNLABELED_FEEDBACK_COLOR) : UNLABELED_FEEDBACK_COLOR} adminPanel={adminAnnotationsPanel} groupsDisabled={Boolean(geometryEditingId) || annotationDrawMode || act.busy} />
              {detail.note && <div className="rounded-md border border-[#22315a] bg-[#111a30] px-3 py-2 text-xs text-slate-300">Reviewer note: “{detail.note}”</div>}
            </div>
          )}
          </div>
          {detail && (
            <div className="shrink-0 space-y-2 border-t border-[#22315a] bg-[#0d1424] p-2.5 sm:px-4 sm:py-2.5 text-sm">
              <div className="rounded-lg border-2 border-primary/20 bg-primary/[0.04] p-2.5">
                <div className="flex flex-wrap items-start justify-between gap-1.5">
                  <div><div className="font-semibold text-xs sm:text-sm">Validation decision</div><p className="mt-0.5 text-[11px] sm:text-xs text-muted-foreground">Is this correction accurate enough to keep as a trusted result?</p></div>
                  <span className="rounded-full border bg-background px-2 py-0.5 text-[10px] font-medium text-muted-foreground">Choose one</span>
                </div>
                <div className="mt-2 grid gap-2 sm:grid-cols-2">
                  <Button type="button" variant="outline" className="h-9 justify-center border-emerald-500/60 bg-emerald-500/10 text-xs sm:text-sm text-emerald-700 hover:bg-emerald-500/20 dark:text-emerald-300" disabled={!adminEditLock.canEdit || act.busy || detailBusy} onClick={() => void mark(detail.sample_id, "approved")}><Check className="me-2 h-4 w-4" aria-hidden="true" />Yes — approve correction</Button>
                  <Button type="button" variant="outline" className="h-9 justify-center border-red-500/60 bg-red-500/10 text-xs sm:text-sm text-red-700 hover:bg-red-500/20 dark:text-red-300" disabled={!adminEditLock.canEdit || act.busy || detailBusy} onClick={() => void mark(detail.sample_id, "rejected")}><X className="me-2 h-4 w-4" aria-hidden="true" />No — mark not usable</Button>
                </div>
              </div>
              <div className="flex flex-wrap justify-end gap-2">
                {(detail.review_status === "approved" || detail.review_status === "rejected") && <Button type="button" size="sm" variant="outline" className="h-8 text-xs" disabled={!adminEditLock.canEdit || act.busy} onClick={() => void (async () => { const r = await act.run(() => setSampleStatus(detail.sample_id, "submitted", adminEditLock.token)); if (r.ok) { notice.show("Put back to \"To check\"."); setDetail({ ...detail, review_status: "submitted" }); data.reload(); } })()}>Back to “To check”</Button>}
                <Button type="button" size="sm" variant="outline" className="h-8 text-xs" disabled={act.busy} onClick={() => { setReviewing(null); setDetail(null); }}>Close</Button>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
