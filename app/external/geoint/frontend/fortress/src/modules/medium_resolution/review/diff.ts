/**
 * What did the reviewer change, and what did they leave alone?
 *
 * One plain comparison used by the review editor (live, while editing) and by the Validate correction page (afterwards), so both always
 * say the same thing. Every shape the model drew ends in exactly one of four states:
 *   unchanged  the reviewer left it as the model drew it
 *   edited     it was reshaped and/or given another label
 *   removed    the reviewer took it away (the model had drawn it)
 *   added      the reviewer drew it (the model had not)
 */
import { areaSqM, sameShape } from "./editor/geometry";
import type { AreaGeometry } from "./types";

export type ChangeKind = "unchanged" | "edited" | "removed" | "added";

/** What a shape looks like to the comparison, whatever it came from (the live editor or a saved correction). */
export interface DiffInput {
  id: string;
  status: "kept" | "edited" | "deleted" | "added";
  geometry: unknown;
  original: unknown;
  label?: string | null;
  originalLabel?: string | null;
}

export interface DiffRow {
  id: string;
  /** 1-based position, for "Shape 3". */
  number: number;
  kind: ChangeKind;
  shapeChanged: boolean;
  labelChanged: boolean;
  labelBefore: string | null;
  labelAfter: string | null;
  areaBefore: number | null;
  areaAfter: number | null;
  /** After minus before, in m² (a removed shape counts as −its area, an added one as +its area). */
  delta: number;
  deltaPct: number | null;
  /** One plain sentence about this shape. */
  text: string;
}

export interface DiffSummary {
  /** How many shapes the model drew. */
  model: number;
  unchanged: number;
  edited: number;
  removed: number;
  added: number;
  /** Total area of what the model drew, and of what the reviewer ends with. */
  areaBefore: number;
  areaAfter: number;
  delta: number;
  deltaPct: number | null;
  /** True when nothing at all was changed. */
  untouched: boolean;
}

const isArea = (g: unknown): g is AreaGeometry => !!g && typeof g === "object" && ["Polygon", "MultiPolygon"].includes((g as { type?: string }).type ?? "");
const areaOrNull = (g: unknown): number | null => (isArea(g) ? areaSqM(g) : null);

export function fmtArea(m2: number | null | undefined): string {
  if (m2 == null || !Number.isFinite(m2)) return "—";
  return m2 >= 1e6 ? `${(m2 / 1e6).toFixed(2)} km²` : `${Math.round(m2).toLocaleString("en-IN")} m²`;
}

export function fmtDelta(m2: number): string {
  return `${m2 >= 0 ? "+" : "−"}${fmtArea(Math.abs(m2))}`;
}

const pctText = (p: number | null): string => (p == null ? "" : ` (${p >= 0 ? "+" : "−"}${Math.abs(Math.round(p))}%)`);

function sentence(kind: ChangeKind, r: Omit<DiffRow, "text" | "number">): string {
  if (kind === "unchanged") return `Not changed · ${fmtArea(r.areaAfter ?? r.areaBefore)}`;
  if (kind === "removed") return `Removed · the model had drawn ${fmtArea(r.areaBefore)}`;
  if (kind === "added") return `Drawn by the reviewer · ${fmtArea(r.areaAfter)}`;
  const parts: string[] = [];
  if (r.shapeChanged) parts.push(`Reshaped ${fmtArea(r.areaBefore)} → ${fmtArea(r.areaAfter)}${pctText(r.deltaPct)}`);
  if (r.labelChanged) parts.push(`Label ${r.labelBefore ?? "—"} → ${r.labelAfter ?? "—"}`);
  return parts.length ? parts.join(" · ") : `Edited · ${fmtArea(r.areaAfter)}`;
}

/** The state of every shape, in the order given. Works from the geometry and labels, so it does not trust a stored status blindly. */
export function diffRows(shapes: DiffInput[]): DiffRow[] {
  return shapes.map((s, i) => {
    const before = areaOrNull(s.original);
    const gone = s.status === "deleted";
    const after = gone ? null : areaOrNull(s.geometry);
    const fromModel = s.original != null;
    let kind: ChangeKind;
    if (!fromModel || s.status === "added") kind = "added";
    else if (gone) kind = "removed";
    else kind = "unchanged";
    const shapeChanged = kind === "unchanged" && !sameShape(s.geometry as AreaGeometry | null, s.original as AreaGeometry | null);
    const labelChanged = kind === "unchanged" && s.label != null && s.originalLabel != null && s.label !== s.originalLabel;
    if (kind === "unchanged" && (shapeChanged || labelChanged)) kind = "edited";
    const delta = (after ?? 0) - (before ?? 0);
    const deltaPct = kind === "edited" && before ? (delta / before) * 100 : null;
    const base = { id: s.id, kind, shapeChanged, labelChanged, labelBefore: s.originalLabel ?? null, labelAfter: s.label ?? null, areaBefore: before, areaAfter: after, delta, deltaPct };
    return { ...base, number: i + 1, text: sentence(kind, base) };
  });
}

export function summarise(rows: DiffRow[]): DiffSummary {
  const c = { unchanged: 0, edited: 0, removed: 0, added: 0 };
  let areaBefore = 0, areaAfter = 0;
  for (const r of rows) {
    c[r.kind] += 1;
    if (r.kind !== "added") areaBefore += r.areaBefore ?? 0;
    if (r.kind !== "removed") areaAfter += r.areaAfter ?? 0;
  }
  const delta = areaAfter - areaBefore;
  return { model: c.unchanged + c.edited + c.removed, ...c, areaBefore, areaAfter, delta, deltaPct: areaBefore > 0 ? (delta / areaBefore) * 100 : null, untouched: c.edited + c.removed + c.added === 0 };
}

/** The headline in words, for the person who has to decide whether the correction is right. */
export function headline(s: DiffSummary): string {
  if (s.model === 0 && s.added === 0) return "The model drew nothing here and the reviewer left it that way.";
  if (s.untouched) return `The reviewer left all ${s.model} feature${s.model === 1 ? "" : "s"} exactly as the model drew them.`;
  const parts: string[] = [];
  if (s.unchanged) parts.push(`${s.unchanged} left as they were`);
  if (s.edited) parts.push(`${s.edited} reshaped or relabelled`);
  if (s.removed) parts.push(`${s.removed} removed`);
  const model = s.model ? `Of the ${s.model} feature${s.model === 1 ? "" : "s"} the model drew: ${parts.join(", ")}.` : "The model drew nothing.";
  return s.added ? `${model} The reviewer also drew ${s.added} new feature${s.added === 1 ? "" : "s"}.` : model;
}

/** From the editor's live state. */
export function fromEditorFeatures(
  features: Array<{ id: string; origin: "model" | "user"; status: "kept" | "edited" | "deleted" | "added"; geometry: unknown; original: unknown; labelName: string | null; originalLabelName: string | null }>,
): DiffInput[] {
  return features.map((f) => ({ id: f.id, status: f.status, geometry: f.geometry, original: f.origin === "model" ? f.original : null, label: f.labelName, originalLabel: f.originalLabelName }));
}
