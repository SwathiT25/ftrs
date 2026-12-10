import { test } from "node:test";
import assert from "node:assert/strict";
import { optionsFor, runLabel, stateOf, supportsPlaces, whenText, type Feed } from "./feeds";

const feed = (o: Partial<Feed> = {}): Feed => ({
  feed: "imagery_catalog", kind: "scanner", title: "Imagery catalog", description: "", schedule: "manual", options: { quiet: { type: "bool" }, dry_run: { type: "bool" }, places: { type: "str_list" } },
  time_limit_s: 14400, configured: true, reason: null, paused: false, next_run: "on request", last_success: null, last_run: null, active_request: null, ...o,
});
const run = (o: object = {}) => ({ run_id: 3, status: "ok", started_at: "2026-11-23T10:00:00Z", finished_at: "2026-11-23T10:02:00Z", rows_in: 5, rows_out: 5, error: null, ...o });

test("a feed that is not set up says why, before anything else", () => {
  assert.deepEqual(stateOf(feed({ configured: false, reason: "no NASA source yet" })), { tone: "warn", text: "no NASA source yet" });
});

test("a running or queued feed is shown as active, and a stop request says so", () => {
  const req = (state: string, extra = {}) => ({ request_id: 1, feed: "x", status: state, state, options: {}, requested_by: null, run: null, ...extra });
  assert.equal(stateOf(feed({ active_request: req("queued") })).text.startsWith("Queued"), true);
  assert.equal(stateOf(feed({ active_request: req("running", { run: run({ cancel_requested: 0 }) }) })).text, "Running now");
  assert.equal(stateOf(feed({ active_request: req("running", { run: run({ cancel_requested: 1 }) }) })).text, "Stopping…");
});

test("paused, never run, failed, partial, stopped and ok each read differently", () => {
  assert.equal(stateOf(feed({ paused: true })).tone, "warn");
  assert.equal(stateOf(feed()).text, "Has not run yet");
  assert.equal(stateOf(feed({ last_run: run({ status: "failed", error: "boom" }) })).tone, "bad");
  assert.equal(stateOf(feed({ last_run: run({ status: "partial", error: "x" }) })).tone, "warn");
  assert.match(stateOf(feed({ last_run: run({ status: "cancelled" }) })).text, /stopped/);
  assert.match(stateOf(feed({ last_run: run({ status: "idle", error: "nothing to do" }) })).text, /Nothing to do/);
  assert.match(stateOf(feed({ last_run: run() })).text, /5 found, 5 delivered/);
});

test("options carry only what the feed supports, places are split cleanly", () => {
  assert.deepEqual(optionsFor(feed(), { dry: true, places: " A b ,\nC ,, " }), { dry_run: true, places: ["A b", "C"] });
  assert.deepEqual(optionsFor(feed(), {}), {});
  assert.deepEqual(optionsFor(feed({ options: { quiet: { type: "bool" } } }), { places: "A" }), {});          // a feed without a places option never gets one
  assert.equal(supportsPlaces(feed()), true); assert.equal(supportsPlaces(feed({ options: {} })), false);
});

test("next run text copes with manual, due, paused and far-future values", () => {
  assert.equal(whenText(feed()), "on request");
  assert.equal(whenText(feed({ next_run: "9999-12-31T23:59:59.999999+00:00" })), "on request");
  assert.equal(whenText(feed({ next_run: "due now" })), "due now");
  assert.equal(whenText(feed({ paused: true })), "paused");
  assert.equal(whenText(feed({ configured: false })), "-");
  assert.notEqual(whenText(feed({ next_run: "2026-11-24T21:00:00+00:00" })), "-");
});

test("a run is summarised with its duration", () => {
  assert.equal(runLabel(run()), "5 found, 5 delivered, 2 min");
  assert.equal(runLabel(run({ finished_at: "2026-11-23T10:00:30Z" })), "5 found, 5 delivered, 30 s");
  assert.equal(runLabel(run({ finished_at: null })), "5 found, 5 delivered");
});
