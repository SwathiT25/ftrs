import assert from "node:assert/strict";
import { test } from "node:test";
import type { FeatureCollection } from "geojson";
import type { AreaGeometry } from "../types";
import { addPolygon, applyLabelToSelectionOrNew, counts, decisionOf, deleteSelected, hasChanges, initEditor, markNoChange, mergeSelected, redo, resetToModel, restore, select, setActiveLabel, setFeatureLabel, setGeometry, toSampleFeatures, undo } from "./state";
import { GIAS_FEEDBACK_LABELS } from "../labels";

const sq = (x: number, y: number, s = 0.001): AreaGeometry => ({ type: "Polygon", coordinates: [[[x, y], [x + s, y], [x + s, y + s], [x, y + s], [x, y]]] });
const fc = (...g: AreaGeometry[]): FeatureCollection => ({ type: "FeatureCollection", features: g.map((geometry, i) => ({ type: "Feature", id: `f${i}`, properties: { a: i, label: "Road", color: "#ca8a04" }, geometry })) });

test("it starts from what the model drew and an untouched result is 'accepted'", () => {
  const s = initEditor(fc(sq(78, 30), sq(78.01, 30)));
  assert.equal(counts(s).model, 2);
  assert.equal(decisionOf(s), "accepted");
  assert.equal(hasChanges(s), false);
});

test("deleting a model polygon keeps it (restorable); deleting a drawn one removes it", () => {
  let s = initEditor(fc(sq(78, 30)));
  s = deleteSelected(select(s, ["f0"]));
  assert.equal(s.features[0].status, "deleted");
  assert.equal(decisionOf(s), "no_change");
  s = restore(s, "f0");
  assert.equal(s.features[0].status, "kept");
  s = setActiveLabel(s, "road");
  s = addPolygon(s, sq(78.02, 30));
  const drawn = s.features.find((f) => f.origin === "user")!;
  assert.equal(drawn.status, "added");
  s = deleteSelected(s);
  assert.equal(s.features.some((f) => f.origin === "user"), false);
});

test("reshaping marks 'edited' and putting it back marks 'kept' again", () => {
  let s = initEditor(fc(sq(78, 30)));
  s = setGeometry(s, "f0", sq(78, 30, 0.002));
  assert.equal(s.features[0].status, "edited");
  assert.equal(decisionOf(s), "corrected");
  s = setGeometry(s, "f0", sq(78, 30));
  assert.equal(s.features[0].status, "kept");
});

test("a bad shape is refused with a reason and nothing changes", () => {
  const s = initEditor(fc(sq(78, 30)));
  const bow: AreaGeometry = { type: "Polygon", coordinates: [[[0, 0], [1, 1], [1, 0], [0, 1], [0, 0]]] };
  const r = setGeometry(s, "f0", bow);
  assert.match(r.message ?? "", /crosses itself/);
  assert.equal(r.features[0].status, "kept");
  assert.equal(r.past.length, 0);
});

test("undo and redo walk through the history", () => {
  let s = initEditor(fc(sq(78, 30)));
  s = deleteSelected(select(s, ["f0"]));
  s = setActiveLabel(s, "road");
  s = addPolygon(s, sq(78.05, 30));
  assert.equal(counts(s).added, 1);
  s = undo(s);
  assert.equal(counts(s).added, 0);
  s = undo(s);
  assert.equal(s.features[0].status, "kept");
  s = redo(s);
  assert.equal(s.features[0].status, "deleted");
});

test("joining shapes keeps the first and removes the rest", () => {
  let s = initEditor(fc(sq(78, 30), sq(78.0005, 30), sq(79, 30)));
  s = mergeSelected(select(select(s, ["f0"]), ["f1"], true));
  assert.equal(s.features[0].status, "edited");
  assert.equal(s.features[1].status, "deleted");
  assert.equal(s.features[2].status, "kept");
  assert.match(mergeSelected(select(s, ["f2"])).message ?? "", /two or more/);
});

test("'no change' removes everything and reset brings the model back", () => {
  let s = initEditor(fc(sq(78, 30), sq(78.01, 30)));
  s = setActiveLabel(s, "road");
  s = addPolygon(s, sq(78.5, 30));
  s = markNoChange(s);
  assert.equal(decisionOf(s), "no_change");
  assert.equal(s.features.every((f) => f.status === "deleted"), true);
  s = resetToModel(s);
  assert.equal(counts(s).kept, 2);
  assert.equal(decisionOf(s), "accepted");      // the shapes are the model's own again
});

test("what is submitted lists every polygon with what the model drew and what is left", () => {
  let s = initEditor(fc(sq(78, 30), sq(78.01, 30)));
  s = deleteSelected(select(s, ["f1"]));
  s = setActiveLabel(s, "road");
  s = addPolygon(s, sq(78.02, 30));
  const rows = toSampleFeatures(s);
  assert.deepEqual(rows.map((r) => r.status), ["kept", "deleted", "added"]);
  assert.equal(rows[1].geometry, null);
  assert.ok(rows[1].original_geometry);
  assert.equal(rows[2].original_geometry, null);
});

test("feedback uses the four exact GIAS labels and carries the selected color", () => {
  assert.deepEqual(GIAS_FEEDBACK_LABELS.map((label) => [label.id, label.name, label.color]), [
    ["road", "Road", "#ca8a04"],
    ["infrastructure", "Infrastructure", "#b91c1c"],
    ["Military Deployment", "Military Deployment", "#15803d"],
    ["others", "Others", "#1d4ed8"],
  ]);
  let s = initEditor(fc(sq(78, 30)));
  s = setFeatureLabel(s, ["f0"], "Military Deployment");
  s = setActiveLabel(s, "Road");
  s = addPolygon(s, sq(78.02, 30));
  const rows = toSampleFeatures(s);
  assert.equal(rows[0].label, "Military Deployment");
  assert.equal(rows[0].color, "#15803d");
  assert.equal(rows[1].label, "Road");
  assert.equal(rows[1].color, "#ca8a04");
});

test("missing polygon classes default to unlabeled with infra color and remain editable", () => {
  const missing: FeatureCollection = {
    type: "FeatureCollection",
    features: [{ type: "Feature", id: "unknown", properties: { source: "legacy" }, geometry: sq(78, 30) }],
  };
  let s = initEditor(missing);
  assert.equal(s.activeLabelId, null);
  assert.equal(s.features[0].originalLabelId, null);
  assert.equal(toSampleFeatures(s)[0].label, null);
  assert.equal(toSampleFeatures(s)[0].color, "#b91c1c");
  assert.equal(addPolygon(s, sq(78.01, 30)).features.at(-1)?.properties.label, null);
  s = setFeatureLabel(s, ["unknown"], "infrastructure");
  assert.equal(toSampleFeatures(s)[0].label, "Infrastructure");
  assert.equal(toSampleFeatures(s)[0].color, "#b91c1c");
  s = addPolygon(s, sq(78.01, 30));
  assert.equal(toSampleFeatures(s)[1].label, null);
  assert.equal(toSampleFeatures(s)[1].color, "#b91c1c");
});

test("conflicting class metadata is treated as needing a reviewer decision", () => {
  const conflicting: FeatureCollection = {
    type: "FeatureCollection",
    features: [{ type: "Feature", id: "conflict", properties: { label: "Road", color: "#b91c1c" }, geometry: sq(78, 30) }],
  };
  const s = initEditor(conflicting);
  assert.equal(s.features[0].originalLabelId, null);
  assert.equal(toSampleFeatures(s)[0].label, null);
  assert.equal(toSampleFeatures(s)[0].color, "#b91c1c");
});

test("choosing a label with no selection only sets the default for newly drawn shapes", () => {
  let s = initEditor(fc(sq(78, 30), sq(78.01, 30)));
  s = applyLabelToSelectionOrNew(s, "road");
  assert.equal(s.activeLabelId, "road");
  assert.deepEqual(toSampleFeatures(s).map((feature) => [feature.label, feature.status]), [
    ["Road", "kept"],
    ["Road", "kept"],
  ]);
  s = addPolygon(s, sq(78.02, 30));
  assert.deepEqual(toSampleFeatures(s).map((feature) => feature.label), ["Road", "Road", "Road"]);
});

test("labeling a selection changes only those shapes", () => {
  let s = initEditor(fc(sq(78, 30), sq(78.01, 30), sq(78.02, 30)));
  s = select(s, ["f1"]);
  s = applyLabelToSelectionOrNew(s, "infrastructure");
  assert.deepEqual(toSampleFeatures(s).map((feature) => [feature.label, feature.status]), [
    ["Road", "kept"],
    ["Infrastructure", "edited"],
    ["Road", "kept"],
  ]);
  s = select(s, ["f0", "f2"]);
  s = applyLabelToSelectionOrNew(s, "road");
  assert.deepEqual(toSampleFeatures(s).map((feature) => feature.label), ["Road", "Infrastructure", "Road"]);
});

test("a label-only correction is reviewable and reset restores the model label", () => {
  const labeled: FeatureCollection = {
    type: "FeatureCollection",
    features: [{ type: "Feature", id: "f0", properties: { label: "Road", color: "#ca8a04" }, geometry: sq(78, 30) }],
  };
  let s = initEditor(labeled);
  s = setFeatureLabel(s, ["f0"], "Others");
  assert.equal(s.features[0].status, "edited");
  assert.equal(decisionOf(s), "corrected");
  s = resetToModel(s);
  assert.equal(s.features[0].status, "kept");
  assert.equal(toSampleFeatures(s)[0].label, "Road");
});
