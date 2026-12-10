import assert from "node:assert/strict";
import { test } from "node:test";
import { analysisFileUrl, boundsText, changeText, dateProblem, expiryText, formatBytes, nextStep, overlayKind, problemText, quotaText, resolutionText, splitFiles, type InspectResult, type InspectedPicture } from "./uploads";
import { errorText } from "./api";
import { setActiveCustomer } from "../../modules/registry";

const pic = (over: Partial<InspectedPicture> = {}): InspectedPicture => ({
  name: "a.tif", located: true, source: "geotiff", crs: "EPSG:4326", needs_crs: false, width: 10, height: 10, bounds: [1, 2, 3, 4], gsd_m: 5, date_guess: "2026-11-12",
  message: "", warnings: [], has_world_file: false, has_prj: false, error: null, ...over,
});
const res = (pictures: InspectedPicture[], over: Partial<InspectResult> = {}): InspectResult => ({
  pictures, all_located: pictures.every((p) => p.located), any_located: pictures.some((p) => p.located), needs_crs: pictures.some((p) => p.needs_crs), next: "upload", ...over,
});

test("nextStep: a located picture goes to upload, an unlocated one to georeferencing, a world file in metres asks for the coordinate system", () => {
  assert.equal(nextStep(null), "choose_files");
  assert.equal(nextStep(res([])), "choose_files");
  assert.equal(nextStep(res([pic()])), "upload");
  assert.equal(nextStep(res([pic({ located: false, source: "none" })])), "georeference");
  assert.equal(nextStep(res([pic({ located: false, needs_crs: true })])), "choose_crs");
});

test("nextStep: an error on a picture or more than one picture is a problem, said in plain words", () => {
  const bad = res([pic({ located: false, error: { code: "unreadable", message: "a.tif could not be read as a picture." } })]);
  assert.equal(nextStep(bad), "problem");
  assert.equal(problemText(bad), "a.tif: a.tif could not be read as a picture.");
  const two = res([pic(), pic({ name: "b.tif" })]);
  assert.equal(nextStep(two), "problem");
  assert.match(problemText(two), /one picture at a time/i);
  assert.equal(problemText(res([pic()])), "");
});

test("splitFiles: counts pictures and sidecar files and names what is not accepted", () => {
  assert.deepEqual(splitFiles([{ name: "A.PNG" }, { name: "A.pgw" }, { name: "A.prj" }]), { pictures: 1, sidecars: 2, unknown: [] });
  assert.deepEqual(splitFiles([{ name: "x.gif" }, { name: "notes.txt" }]), { pictures: 0, sidecars: 0, unknown: ["x.gif", "notes.txt"] });
});

test("errorText: the backend's {code, message} detail and a plain password detail both read as one sentence", () => {
  assert.equal(errorText(409, { detail: { code: "date_taken", message: "Dingxin already has a picture for 2026-11-12." } }), "Dingxin already has a picture for 2026-11-12.");
  assert.equal(errorText(403, { detail: "That password is not correct." }), "That password is not correct.");
  assert.equal(errorText(429, { detail: "Too many wrong passwords. Try again later." }), "Too many wrong passwords. Try again later.");
});

test("formatBytes and quotaText", () => {
  assert.equal(formatBytes(0), "0 B");
  assert.equal(formatBytes(1536), "1.50 KB");
  assert.equal(formatBytes(5 * 1024 * 1024), "5.00 MB");
  assert.equal(formatBytes(3 * 1024 ** 3), "3.00 GB");
  assert.equal(formatBytes(-1), "-");
  assert.equal(formatBytes(null), "-");
  assert.equal(quotaText(1024 * 1024, 5000 * 1024 * 1024), "1.00 MB of 4.88 GB used (0%)");
  assert.equal(quotaText(10, 0), "10 B used");
});

test("expiryText: reads the server's UTC time without a zone and says how long is left", () => {
  const now = Date.parse("2026-11-12T10:00:00Z");
  assert.equal(expiryText(null, now), "");
  assert.equal(expiryText("garbage", now), "");
  assert.equal(expiryText("2026-11-12 09:59:00", now), "expired");
  assert.equal(expiryText("2026-11-12T10:30:00", now), "expires in 30 min");
  assert.equal(expiryText("2026-11-12T15:00:00.123456", now), "expires in 5 h");
  assert.equal(expiryText("2026-11-17T10:00:00", now), "kept for 5 more days");
  assert.equal(expiryText("2026-11-17T10:00:00Z", now), "kept for 5 more days");
});

test("dateProblem: required, real, not in the future, not before 2000", () => {
  const today = new Date("2026-11-13T12:00:00Z");
  assert.equal(dateProblem("", today), "Give the date the picture was taken.");
  assert.equal(dateProblem("12/11/2026", today), "Use the form YYYY-MM-DD.");
  assert.equal(dateProblem("2026-02-30", today), "That is not a real date.");
  assert.equal(dateProblem("2026-11-14", today), "The picture date is in the future.");
  assert.equal(dateProblem("1999-12-31", today), "The picture date is before 2000.");
  assert.equal(dateProblem("2026-11-13", today), "");
  assert.equal(dateProblem("2026-11-12", today), "");
});

test("small text helpers", () => {
  assert.equal(boundsText([78, 34, 79, 35]), "34.0000, 78.0000  to  35.0000, 79.0000");
  assert.equal(boundsText(null), "-");
  assert.equal(resolutionText(0.5), "50 cm per pixel");
  assert.equal(resolutionText(4.77), "4.8 m per pixel");
  assert.equal(resolutionText(null), "-");
});

test("changeText and overlayKind for a finished, a running and a failed comparison", () => {
  assert.equal(changeText({ status: "running", stats: {}, error: null }), "Comparing…");
  assert.equal(changeText({ status: "failed", stats: {}, error: "model service is down" }), "model service is down");
  assert.equal(changeText({ status: "failed", stats: {}, error: null }), "The comparison failed.");
  assert.equal(changeText({ status: "completed", stats: { change_percentage: 2.5, feature_count: 1 }, error: null }), "2.50% of the picture changed · 1 changed area");
  assert.equal(changeText({ status: "completed", stats: { change_percentage: 2.5, feature_count: 4 }, error: null }), "2.50% of the picture changed · 4 changed areas");
  assert.equal(overlayKind({ stats: { files: { before: "x", mask: "m" } } }), "mask");
  assert.equal(overlayKind({ stats: { files: { before: "x", overlay: "o", mask: "m" } } }), "overlay");
  assert.equal(overlayKind({ stats: {} }), null);
});

test("analysisFileUrl: under the customer's apiPrefix, with an odd id or kind kept inside the path", () => {
  setActiveCustomer({ id: "t", version: "1", apiPrefix: "/monitor" });
  try {
    assert.equal(analysisFileUrl("abc-123", "overlay"), "/monitor/analysis/abc-123/files/overlay");
    assert.equal(analysisFileUrl("a/b", "../x"), "/monitor/analysis/a%2Fb/files/..%2Fx");
  } finally {
    setActiveCustomer(null);
  }
  assert.throws(() => analysisFileUrl("abc", "overlay"), /apiPrefix/);                 // no customer, no prefix: no guess
});
