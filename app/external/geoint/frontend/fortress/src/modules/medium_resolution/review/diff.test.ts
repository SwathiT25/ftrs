import assert from "node:assert/strict";
import test from "node:test";
import { diffRows, fmtArea, headline, summarise, type DiffInput } from "./diff";

const square = (x: number, y: number, s = 0.001) => ({ type: "Polygon" as const, coordinates: [[[x, y], [x + s, y], [x + s, y + s], [x, y + s], [x, y]]] });
const shape = (id: string, status: DiffInput["status"], geometry: unknown, original: unknown, label = "Others", originalLabel: string | null = "Others"): DiffInput => ({ id, status, geometry, original, label, originalLabel });

test("each shape lands in exactly one state, and the counts add up", () => {
  const a = square(77, 34), b = square(77.01, 34), c = square(77.02, 34), d = square(77.03, 34);
  const rows = diffRows([
    shape("1", "kept", a, a),
    shape("2", "edited", square(77.01, 34, 0.002), b),
    shape("3", "deleted", null, c),
    shape("4", "added", d, null),
  ]);
  assert.deepEqual(rows.map((r) => r.kind), ["unchanged", "edited", "removed", "added"]);
  const s = summarise(rows);
  assert.deepEqual([s.model, s.unchanged, s.edited, s.removed, s.added], [3, 1, 1, 1, 1]);
  assert.equal(s.untouched, false);
});

test("a stored 'edited' that is really identical is shown as not changed (the geometry decides, not the stored word)", () => {
  const a = square(77, 34);
  assert.equal(diffRows([shape("1", "edited", a, a)])[0].kind, "unchanged");
});

test("a label change alone counts as an edit, with both labels named", () => {
  const a = square(77, 34);
  const r = diffRows([shape("1", "edited", a, a, "Vehicle", "Building")])[0];
  assert.equal(r.kind, "edited");
  assert.equal(r.labelChanged, true);
  assert.equal(r.shapeChanged, false);
  assert.match(r.text, /Label Building → Vehicle/);
});

test("a reshaped polygon shows its area before and after and the percent change", () => {
  const r = diffRows([shape("1", "edited", square(77, 34, 0.002), square(77, 34, 0.001))])[0];
  assert.equal(r.kind, "edited");
  assert.equal(r.shapeChanged, true);
  assert.ok((r.deltaPct ?? 0) > 200 && (r.deltaPct ?? 0) < 500, String(r.deltaPct));
  assert.match(r.text, /Reshaped .* → .*\(\+\d+%\)/);
});

test("area totals compare what the model drew with what the reviewer ends with", () => {
  const a = square(77, 34), c = square(77.02, 34), d = square(77.03, 34);
  const s = summarise(diffRows([shape("1", "kept", a, a), shape("3", "deleted", null, c), shape("4", "added", d, null)]));
  assert.ok(s.areaBefore > 0 && s.areaAfter > 0);
  assert.ok(Math.abs(s.delta) < 1);                       // one shape out, one in, the same size: the totals match
});

test("the headline is plain and says when nothing was touched", () => {
  const a = square(77, 34), b = square(77.01, 34);
  assert.match(headline(summarise(diffRows([shape("1", "kept", a, a), shape("2", "kept", b, b)]))), /all 2 features exactly as the model drew/);
  assert.match(headline(summarise(diffRows([shape("1", "kept", a, a), shape("2", "deleted", null, b), shape("3", "added", b, null)]))), /Of the 2 features the model drew: 1 left as they were, 1 removed\. The reviewer also drew 1 new feature\./);
  assert.match(headline(summarise([])), /drew nothing/);
});

test("areas are written in m² and km²", () => {
  assert.equal(fmtArea(1234), "1,234 m²");
  assert.equal(fmtArea(2_500_000), "2.50 km²");
  assert.equal(fmtArea(null), "—");
});
