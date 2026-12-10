import assert from "node:assert/strict";
import { mock, test } from "node:test";
import { errorCode, errorText } from "./api";
import {
  allSelected, areaText, bboxOf, bboxOfMany, canFinish, circleGeometry, commitBody, commitSummary, debouncer, defaultNames, draftCollection, drawnPolygon, factsText, initialSelection,
  limitsText, nameProblem, needsCrs, outlineOfPlace, placeAreaKm2, placeSizeText, placeWhereText, polygonOfPlace, selectionProblem, shapeProblem, shapesCollection, toggleSelection,
  overlapped, usableIndexes, type AreaShape, type Pt,
} from "./areas";

const SQUARE: Pt[] = [[78, 34], [78.01, 34], [78.01, 34.01], [78, 34.01]];
const shape = (index: number, over: Partial<AreaShape> = {}): AreaShape => ({
  index, name: `S${index}`, source: "geojson", geometry: drawnPolygon(SQUARE), facts: { center_lat: 34, center_lon: 78, bounds: [78, 34, 78.01, 34.01], area_m2: 1e6, area_km2: 1, radius_m: 564, vertices: 5, tile_count: 12, zoom: 15 }, error: null, ...over,
});

test("a drawn ring is closed, and it needs three different corners", () => {
  assert.equal(drawnPolygon([[1, 1], [2, 2]]), null);
  assert.equal(drawnPolygon([[1, 1], [1, 1], [2, 2]]), null);
  assert.equal(canFinish([[1, 1], [2, 2]]), false);
  const g = drawnPolygon(SQUARE)!;
  assert.equal(g.type, "Polygon");
  assert.equal(g.coordinates[0].length, 5);
  assert.deepEqual(g.coordinates[0][0], g.coordinates[0][4]);
  assert.equal(canFinish(SQUARE), true);
});

test("draft collection: nothing but dots for one corner, a line for two, a filled polygon from three", () => {
  const kinds = (pts: Pt[], done = false) => draftCollection(pts, done).features.map((f) => f.properties?.kind);
  assert.deepEqual(kinds([[1, 1]]), ["corner"]);
  assert.deepEqual(kinds([[1, 1], [2, 2]]), ["line", "corner", "corner"]);
  assert.deepEqual(kinds(SQUARE), ["fill", "line", "corner", "corner", "corner", "corner"]);
  const closed = draftCollection(SQUARE, true).features.find((f) => f.properties?.kind === "line")!;
  assert.equal((closed.geometry as GeoJSON.LineString).coordinates.length, 5);   // the outline closes when finished
});

test("shapesCollection skips a shape without geometry; bbox helpers", () => {
  const c = shapesCollection([{ id: "a", geometry: drawnPolygon(SQUARE), tone: "good" }, { id: "b", geometry: null, tone: "bad" }]);
  assert.equal(c.features.length, 1);
  assert.deepEqual(bboxOf(drawnPolygon(SQUARE)), [78, 34, 78.01, 34.01]);
  assert.equal(bboxOf(null), null);
  assert.deepEqual(bboxOfMany([[1, 2, 3, 4], null, [0, 5, 6, 7]]), [0, 2, 6, 7]);
  assert.equal(bboxOfMany([null]), null);
});

test("debouncer runs once, after the last call, and can be cancelled", () => {
  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    const seen: number[] = [];
    const d = debouncer((n: number) => seen.push(n), 400);
    d.call(1); mock.timers.tick(300); d.call(2); mock.timers.tick(300); d.call(3);
    assert.deepEqual(seen, []);
    mock.timers.tick(400);
    assert.deepEqual(seen, [3]);
    d.call(4); d.cancel(); mock.timers.tick(1000);
    assert.deepEqual(seen, [3]);
  } finally { mock.timers.reset(); }
});

test("texts: area, facts and the limits from the server", () => {
  assert.equal(areaText(0.0042), "4,200 m²");
  assert.equal(areaText(0.01), "0.01 km²");
  assert.equal(areaText(12.5), "12.5 km²");
  assert.equal(areaText(250.4), "250 km²");
  assert.equal(areaText(null), "-");
  assert.equal(factsText({ area_km2: 2.5, tile_count: 56, vertices: 7 }), "2.50 km², about 56 picture tiles to download, 6 corners");
  assert.equal(factsText({ area_km2: 2.5, tile_count: 1, vertices: 5 }, 1), "2.50 km², about 1 picture tile to download, 1 corner");
  const limits = { max_area_km2: 400, min_area_m2: 10000, max_tiles: 400, max_vertices: 2000, max_places_per_person: 20, max_shapes_per_upload: 200, max_shapes_per_commit: 50 };
  assert.equal(limitsText(limits), "Allowed: 0.01 km² to 400 km², at most 400 picture tiles and 2000 corners. You can have up to 20 places of your own.");
  assert.equal(limitsText(null), "");
});

test("errors keep their code and message: needs_crs, place_limit and a plain string", () => {
  const body = { detail: { code: "needs_crs", message: "a.shp has no coordinate system (.prj file). Tell me the EPSG code (for example EPSG:32643)." } };
  assert.equal(errorCode(body), "needs_crs");
  assert.equal(errorText(422, body), body.detail.message);
  assert.equal(errorCode({ detail: "That password is not correct." }), "");
  assert.equal(errorCode(JSON.stringify({ detail: { code: "place_limit", message: "You already have 20 places; the limit is 20. Remove one you no longer need first." } })), "place_limit");
  assert.equal(errorText(409, { detail: { code: "place_limit", message: "You already have 20 places; the limit is 20. Remove one you no longer need first." } }), "You already have 20 places; the limit is 20. Remove one you no longer need first.");
  assert.equal(errorCode(null), "");
  assert.equal(shapeProblem(new Error("The area is 900.0 km2; the largest allowed is 400 km2.")), "The area is 900.0 km2; the largest allowed is 400 km2.");
  assert.equal(shapeProblem(null), "");
});

test("upload checklist: only usable shapes can be chosen, names must be real and different, and the commit body holds just the chosen ones", () => {
  const shapes = [shape(0), shape(1, { geometry: null, facts: null, error: { code: "too_large", message: "too big" } }), shape(2), shape(3, { error: { code: "needs_crs", message: "x" }, geometry: null, facts: null })];
  assert.deepEqual(usableIndexes(shapes), [0, 2]);
  const sel = initialSelection(shapes);
  assert.deepEqual([...sel], [0, 2]);
  assert.equal(allSelected(sel, shapes), true);
  assert.deepEqual([...toggleSelection(sel, 1, shapes)], [0, 2]);                // an error row cannot be chosen
  assert.deepEqual([...toggleSelection(sel, 2, shapes)], [0]);
  assert.equal(allSelected(new Set([0]), shapes), false);
  assert.equal(needsCrs(shapes), true);
  assert.equal(needsCrs([shape(0)]), false);
  const names = defaultNames(shapes);
  assert.equal(names[0], "S0");
  assert.equal(selectionProblem(shapes, new Set(), names), "Choose at least one area.");
  assert.equal(selectionProblem(shapes, sel, names), "");
  assert.match(selectionProblem(shapes, sel, { ...names, 0: "A" }), /at least 2 letters/);
  assert.match(selectionProblem(shapes, sel, { ...names, 0: "Same", 2: "same " }), /Two chosen areas are called "same"/);
  const body = commitBody(shapes, sel, { ...names, 0: "  North field " }, "pw");
  assert.equal(body.areas.length, 2);
  assert.equal(body.areas[0].location_name, "North field");
  assert.equal(body.password, "pw");
  assert.equal(nameProblem("A"), "Give the area a name (at least 2 letters).");
  assert.equal(nameProblem("Ab"), "");
});

test("commitSummary says what was saved, what failed and when the limit stopped the batch", () => {
  assert.equal(commitSummary({ created: [{ location_id: 1, location_name: "A" }], failed: [] }), "1 area saved.");
  assert.equal(commitSummary({ created: [], failed: [] }), "Nothing was saved.");
  const stopped = commitSummary({ created: [{ location_id: 1, location_name: "A" }, { location_id: 2, location_name: "B" }], failed: [{ name: "C", code: "place_limit", message: "You already have 20 places; the limit is 20." }] });
  assert.match(stopped, /^2 areas saved, 1 not saved\. C: You already have 20 places/);
  assert.match(stopped, /because you are at your limit\.$/);
});

test("a polygon place is drawn as its outline and described as a drawn area; a circle place as a circle with its radius", () => {
  const ring = [[78, 34], [78.02, 34], [78.02, 34.02], [78, 34.02], [78, 34]];
  const poly = { geometry_type: "polygon", aoi_geojson: JSON.stringify({ type: "Feature", properties: {}, geometry: { type: "Polygon", coordinates: [ring] } }), center_lat: 34.01, center_lon: 78.01, radius_m: 1260 };
  assert.deepEqual(polygonOfPlace(poly)?.coordinates[0], ring);
  assert.deepEqual(outlineOfPlace(poly)?.coordinates[0], ring);
  assert.equal(placeSizeText(poly), "Drawn area, about 4.99 km²");
  assert.equal(placeWhereText(poly), "34.0100, 78.0100 · Drawn area, about 4.99 km²");
  assert.ok(Math.abs((placeAreaKm2(poly) ?? 0) - Math.PI * 1.26 ** 2) < 1e-9);
  const circle = { geometry_type: "circle", aoi_geojson: "{}", center_lat: 34, center_lon: 78, radius_m: 3000 };
  assert.equal(polygonOfPlace(circle), null);
  const out = outlineOfPlace(circle)!;
  assert.equal(out.coordinates[0].length, 65);
  assert.equal(placeSizeText(circle), "radius 3.0 km");
  assert.equal(placeWhereText(circle), "34.0000, 78.0000 · radius 3.0 km");
  assert.equal(placeWhereText({ center_lat: null, center_lon: null, radius_m: null }), "-");
  // a polygon place whose outline cannot be read is not silently drawn as a circle
  assert.equal(outlineOfPlace({ geometry_type: "polygon", aoi_geojson: "not json", center_lat: 34, center_lon: 78, radius_m: 100 }), null);
  assert.equal(polygonOfPlace({ geometry_type: "polygon", aoi_geojson: { type: "MultiPolygon", coordinates: [[ring]] }, center_lat: 1, center_lon: 1, radius_m: 1 })?.type, "Polygon");
  assert.equal(placeSizeText({ geometry_type: "polygon", center_lat: 1, center_lon: 1, radius_m: null }), "Drawn area");
});

test("circleGeometry is closed and about the right size", () => {
  const g = circleGeometry(34, 78, 1000);
  const ring = g.coordinates[0];
  assert.deepEqual(ring[0], ring[ring.length - 1]);
  const b = bboxOf(g)!;
  assert.ok(Math.abs((b[3] - b[1]) * 111_320 - 2000) < 5);
});

test("areas that only overlap are found, and the second round sends just those, confirmed", () => {
  const shapes = [
    { index: 0, name: "A", source: "f", geometry: { type: "Polygon", coordinates: [] }, facts: null, error: null },
    { index: 1, name: "B", source: "f", geometry: { type: "Polygon", coordinates: [] }, facts: null, error: null },
  ] as unknown as Parameters<typeof commitBody>[0];
  const first = commitBody(shapes, new Set([0, 1]), { 0: "A", 1: "B" }, "pw");
  assert.deepEqual(first.areas.map((a) => [a.location_name, a.confirm_overlap]), [["A", false], ["B", false]]);
  const result = { created: [], failed: [{ name: "B", code: "overlap", message: "overlaps" }, { name: "A", code: "http_400", message: "x" }] } as unknown as Parameters<typeof overlapped>[0];
  assert.deepEqual(overlapped(result).map((f) => f.name), ["B"]);
  const second = commitBody(shapes, new Set([0, 1]), { 0: "A", 1: "B" }, "pw", new Set(["B"]));
  assert.deepEqual(second.areas.map((a) => [a.location_name, a.confirm_overlap]), [["B", true]]);
});
