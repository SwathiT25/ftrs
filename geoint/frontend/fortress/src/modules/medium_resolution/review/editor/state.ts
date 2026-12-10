import type { FeatureCollection } from "geojson";
import type { AreaGeometry, EditFeature, EditOp, SampleDecision } from "../types";
import { areaSqM, clone, merge, problemWith, sameShape, type Pt } from "./geometry";
import { feedbackLabelById, feedbackLabelForProperties, UNLABELED_FEEDBACK_COLOR } from "../labels";
import { fromEditorFeatures, type DiffInput } from "../diff";

export type Tool = "select" | "draw" | "rect" | "free";
interface Snapshot { features: EditFeature[]; selection: string[] }

/** Everything about one editing session. Pure data: every change below returns a new state, so undo is just keeping the old one. */
export interface EditorState {
  features: EditFeature[];
  selection: string[];
  tool: Tool;
  draft: Pt[];
  past: Snapshot[];
  future: Snapshot[];
  ops: EditOp[];
  counter: number;
  message: string | null;          // the last thing that was refused, in plain words
  activeLabelId: string | null;     // label used for new polygons; null = unlabeled (Infrastructure red)
}

const HISTORY = 100;
const isArea = (g: unknown): g is AreaGeometry => !!g && typeof g === "object" && ["Polygon", "MultiPolygon"].includes((g as { type?: string }).type ?? "");

/** Start from what the model drew. */
export function initEditor(fc: FeatureCollection): EditorState {
  const features: EditFeature[] = [];
  fc.features.forEach((f, i) => {
    if (!isArea(f.geometry)) return;
    const id = f.id != null ? String(f.id) : `m${i}`;
    const label = feedbackLabelForProperties((f.properties ?? {}) as Record<string, unknown>);
    features.push({
      id,
      origin: "model",
      status: "kept",
      geometry: clone(f.geometry),
      original: clone(f.geometry),
      originalLabelId: label?.id ?? null,
      properties: { ...(f.properties ?? {}) },
    });
  });
  return { features, selection: [], tool: "select", draft: [], past: [], future: [], ops: [], counter: 0, message: null, activeLabelId: null };
}

const live = (s: EditorState) => s.features.filter((f) => f.status !== "deleted");
const snap = (s: EditorState): Snapshot => ({ features: clone(s.features), selection: [...s.selection] });
const log = (s: EditorState, op: string, id?: string, detail?: Record<string, unknown>): EditOp[] => [...s.ops, { op, id, at: Date.now(), detail }];
const statusFor = (feature: EditFeature, geometry: AreaGeometry): EditFeature["status"] => {
  if (feature.origin === "user") return "added";
  const labelChanged = (feedbackLabelForProperties(feature.properties)?.id ?? null) !== feature.originalLabelId;
  return labelChanged || !sameShape(geometry, feature.original) ? "edited" : "kept";
};

function commit(s: EditorState, features: EditFeature[], selection: string[], op: string, id?: string, detail?: Record<string, unknown>): EditorState {
  return { ...s, features, selection, past: [...s.past, snap(s)].slice(-HISTORY), future: [], ops: log(s, op, id, detail), message: null };
}

export const refuse = (s: EditorState, message: string): EditorState => ({ ...s, message });
export const setTool = (s: EditorState, tool: Tool): EditorState => ({ ...s, tool, draft: [], message: null });
export const setActiveLabel = (s: EditorState, labelId: string): EditorState => {
  const label = feedbackLabelById(labelId);
  if (!label) return refuse(s, "Choose one of the available GIAS labels.");
  return { ...s, activeLabelId: label.id, message: null };
};

/** Apply one of the closed GIAS labels to selected feedback polygons. */
export function setFeatureLabel(s: EditorState, ids: string[], labelId: string): EditorState {
  const label = feedbackLabelById(labelId);
  if (!label) return refuse(s, "Choose one of the available GIAS labels.");
  const selected = new Set(ids);
  if (!selected.size) return setActiveLabel(s, label.id);
  const features = s.features.map((f) => selected.has(f.id)
    ? { ...f, status: statusFor({ ...f, properties: { ...f.properties, label_id: label.id, label: label.name, color: label.color } }, f.geometry), properties: { ...f.properties, label_id: label.id, label: label.name, color: label.color } }
    : f);
  // Assigning a label to existing shapes must not silently change the default
  // label for shapes drawn later in this review. The default is chosen only
  // when the user changes the label with no selection.
  return commit(s, features, s.selection, "label", ids.join(","), { label: label.name, color: label.color });
}

/** Label only selected shapes; with no selection, set the default for future drawings. */
export function applyLabelToSelectionOrNew(s: EditorState, labelId: string): EditorState {
  return s.selection.length ? setFeatureLabel(s, s.selection, labelId) : setActiveLabel(s, labelId);
}

export function select(s: EditorState, ids: string[], additive = false): EditorState {
  const valid = ids.filter((id) => live(s).some((f) => f.id === id));
  return { ...s, selection: additive ? toggled(s.selection, valid) : valid, message: null };
}
const toggled = (current: string[], ids: string[]): string[] => {
  const next = new Set(current);
  for (const id of ids) {
    if (next.has(id)) next.delete(id);
    else next.add(id);
  }
  return [...next];
};

/** A model polygon becomes "deleted" (and can be restored); a polygon the person drew simply goes. */
export function deleteSelected(s: EditorState): EditorState {
  if (!s.selection.length) return refuse(s, "Click a shape first.");
  const ids = new Set(s.selection);
  const features = s.features.flatMap((f): EditFeature[] => {
    if (!ids.has(f.id)) return [f];
    return f.origin === "user" ? [] : [{ ...f, status: "deleted" }];
  });
  return commit(s, features, [], "delete", s.selection.join(","), { count: ids.size });
}

export function restore(s: EditorState, id: string): EditorState {
  const f = s.features.find((x) => x.id === id);
  if (!f || f.status !== "deleted") return s;
    const status = statusFor(f, f.geometry);
  return commit(s, s.features.map((x) => (x.id === id ? { ...x, status } : x)), [id], "restore", id);
}

/** A new outline for a polygon (a corner moved, added or removed). Back to the model's own outline counts as "kept" again. */
export function setGeometry(s: EditorState, id: string, geometry: AreaGeometry, op = "reshape"): EditorState {
  const problem = problemWith(geometry);
  if (problem) return refuse(s, problem);
  const features = s.features.map((f) => {
    if (f.id !== id) return f;
    const status = statusFor(f, geometry);
    return { ...f, geometry, status } as EditFeature;
  });
  return commit(s, features, [id], op, id);
}

/** Commit a group geometry move as one undoable action. */
export function setGeometries(s: EditorState, geometries: Map<string, AreaGeometry>, op = "move_shapes"): EditorState {
  if (!geometries.size) return s;
  for (const geometry of geometries.values()) {
    const problem = problemWith(geometry);
    if (problem) return refuse(s, problem);
  }
  const features = s.features.map((feature) => {
    const geometry = geometries.get(feature.id);
    return geometry ? { ...feature, geometry, status: statusFor(feature, geometry) } : feature;
  });
  return commit(s, features, [...geometries.keys()], op, [...geometries.keys()].join(","), { count: geometries.size });
}

export function addPolygon(s: EditorState, geometry: AreaGeometry, op = "draw", labelId: string | null = s.activeLabelId): EditorState {
  const problem = problemWith(geometry);
  if (problem) return refuse(s, problem);
  const id = `u${s.counter + 1}`;
  const label = feedbackLabelById(labelId);
  const feature: EditFeature = {
    id,
    origin: "user",
    status: "added",
    geometry,
    original: null,
    originalLabelId: null,
    properties: label
      ? { label_id: label.id, label: label.name, color: label.color }
      : { label_id: null, label: null, color: UNLABELED_FEEDBACK_COLOR },
  };
  return { ...commit(s, [...s.features, feature], [id], op, id, { area_sq_m: Math.round(areaSqM(geometry)) }), counter: s.counter + 1, draft: [], tool: "select" };
}

/** Join the selected shapes into one. The first keeps its place (edited); the others are removed. */
export function mergeSelected(s: EditorState): EditorState {
  const chosen = live(s).filter((f) => s.selection.includes(f.id));
  if (chosen.length < 2) return refuse(s, "Select two or more shapes to join them.");
  const joined = merge(chosen.map((f) => f.geometry));
  if (!joined) return refuse(s, "Those shapes could not be joined.");
  const keep = chosen[0];
  const drop = new Set(chosen.slice(1).map((f) => f.id));
  const features = s.features.flatMap((f): EditFeature[] => {
    if (f.id === keep.id) return [{ ...f, geometry: joined, status: statusFor(f, joined) }];
    if (!drop.has(f.id)) return [f];
    return f.origin === "user" ? [] : [{ ...f, status: "deleted" }];
  });
  return commit(s, features, [keep.id], "merge", keep.id, { joined: chosen.map((f) => f.id) });
}

export function undo(s: EditorState): EditorState {
  const prev = s.past[s.past.length - 1];
  if (!prev) return s;
  return { ...s, features: prev.features, selection: prev.selection, past: s.past.slice(0, -1), future: [snap(s), ...s.future], ops: log(s, "undo"), draft: [], message: null };
}
export function redo(s: EditorState): EditorState {
  const next = s.future[0];
  if (!next) return s;
  return { ...s, features: next.features, selection: next.selection, past: [...s.past, snap(s)], future: s.future.slice(1), ops: log(s, "redo"), draft: [], message: null };
}

/** Back to exactly what the model drew. */
export function resetToModel(s: EditorState): EditorState {
  const features = s.features.filter((f) => f.origin === "model").map((f) => {
    const label = feedbackLabelById(f.originalLabelId);
    const properties = { ...f.properties };
    if (label) Object.assign(properties, { label_id: label.id, label: label.name, color: label.color });
    return { ...f, geometry: clone(f.original as AreaGeometry), status: "kept" as const, properties };
  });
  return commit(s, features, [], "reset");
}

/** Say "nothing changed here": every model polygon is removed. */
export function markNoChange(s: EditorState): EditorState {
  const features = s.features.flatMap((f): EditFeature[] => (f.origin === "user" ? [] : [{ ...f, status: "deleted" }]));
  return commit(s, features, [], "no_change");
}

export function addDraftPoint(s: EditorState, p: Pt): EditorState {
  if (s.tool === "rect" && s.draft.length === 1) return { ...s, draft: [s.draft[0], p] };
  return { ...s, draft: [...s.draft, p], message: null };
}

export interface Counts { model: number; kept: number; edited: number; deleted: number; added: number; areaSqM: number }
export function counts(s: EditorState): Counts {
  const c: Counts = { model: 0, kept: 0, edited: 0, deleted: 0, added: 0, areaSqM: 0 };
  for (const f of s.features) {
    if (f.origin === "model") c.model += 1;
    c[f.status] += 1;
    if (f.status !== "deleted") c.areaSqM += areaSqM(f.geometry);
  }
  return c;
}

export const hasChanges = (s: EditorState): boolean => s.features.some((f) => f.status === "edited" || f.status === "deleted" || f.status === "added");

/** What the submission will say: untouched → accepted; nothing left → no change; otherwise corrected. */
export function decisionOf(s: EditorState): SampleDecision {
  if (!hasChanges(s)) return "accepted";
  return live(s).length === 0 ? "no_change" : "corrected";
}

export function toSampleFeatures(s: EditorState) {
  return s.features.map((f) => {
    const label = feedbackLabelForProperties(f.properties);
    const properties = { ...f.properties };
    if (label) {
      Object.assign(properties, { label_id: label.id, label: label.name, color: label.color });
    } else {
      delete properties.label_id;
      delete properties.label;
      if (f.status !== "deleted") {
        properties.color = UNLABELED_FEEDBACK_COLOR;
      } else {
        delete properties.color;
      }
    }
    return {
      feature_id: f.id, origin: f.origin, status: f.status, geometry: f.status === "deleted" ? null : f.geometry,
      original_geometry: f.origin === "model" ? f.original : null,
      label_id: label?.id ?? null,
      label: label?.name ?? null,
      color: label ? label.color : (f.status === "deleted" ? null : UNLABELED_FEEDBACK_COLOR),
      properties: {
        ...properties,
        // what the model had called it, so the person who validates can see a label change
        ...(f.origin === "model" && f.originalLabelId ? { original_label_id: f.originalLabelId, original_label: feedbackLabelById(f.originalLabelId)?.name ?? null } : {}),
      },
    };
  });
}

/** The same shapes as the comparison sees them: what each one is now, what the model drew, and the label before and after. */
export function toDiffInputs(s: EditorState): DiffInput[] {
  return fromEditorFeatures(s.features.map((f) => ({
    id: f.id, origin: f.origin, status: f.status, geometry: f.geometry, original: f.original,
    labelName: feedbackLabelForProperties(f.properties)?.name ?? null,
    originalLabelName: f.origin === "model" ? feedbackLabelById(f.originalLabelId)?.name ?? null : null,
  })));
}

/**
 * What the map shows while editing: the live shapes (edited and drawn ones marked by their status), plus a thin outline of what the model
 * had drawn for every shape that was reshaped or removed, but only when the person asks to see them (deleted shapes are otherwise gone from the map).
 */
export function toDisplayCollection(s: EditorState, showGhosts: boolean | string = false): FeatureCollection {
  const ghosts: FeatureCollection["features"] = [];
  // `true` shows every deleted/reshaped shape's old outline, a string shows just that one shape's, `false` none.
  for (const f of showGhosts === false ? [] : showGhosts === true ? s.features : s.features.filter((x) => x.id === showGhosts)) {
    if (f.origin !== "model" || !f.original) continue;
    if (f.status === "deleted") ghosts.push({ type: "Feature", id: `${f.id}~removed`, properties: { status: "ghost-removed" }, geometry: f.original });
    else if (f.status === "edited" && !sameShape(f.geometry, f.original)) ghosts.push({ type: "Feature", id: `${f.id}~before`, properties: { status: "ghost-before" }, geometry: f.original });
  }
  const base = toFeatureCollection(s);
  return { type: "FeatureCollection", features: [...base.features, ...ghosts] };
}

export function toFeatureCollection(s: EditorState): FeatureCollection {
  return {
    type: "FeatureCollection",
    features: live(s).map((f) => ({ type: "Feature", id: f.id, properties: { ...f.properties, origin: f.origin, status: f.status }, geometry: f.geometry })),
  };
}
