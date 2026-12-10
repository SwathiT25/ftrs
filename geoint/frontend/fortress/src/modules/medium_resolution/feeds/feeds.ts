/** The Data feeds page's client and plain logic (no React): every ingestor (OSM, NAS imagery, annotations, ...) listed, triggered and watched. */
import { call } from "../../../lib/api";
import { ago } from "../../osm/osm";

export interface FeedOption { type: "bool" | "int" | "float" | "str" | "date" | "int_list" | "str_list"; help?: string }
export interface FeedRun { run_id: number; progress?: string | null; progress_pct?: number | null; stage?: string | null; status: string; started_at: string | null; finished_at: string | null; rows_in: number; rows_out: number; error: string | null; cancel_requested?: number }
export interface FeedRequest { request_id: number; feed: string; status: string; state: string; options: Record<string, unknown>; requested_by: string | null; progress?: string | null; progress_pct?: number | null; stage?: string | null; run: (FeedRun & { stages?: { stage: string; status: string; seconds: number; error?: string }[] }) | null; already_active?: boolean }
export interface Feed {
  feed: string; kind: string; title: string; description: string; schedule: string; options: Record<string, FeedOption>; time_limit_s: number;
  configured: boolean; reason: string | null; paused: boolean; next_run: string | null; last_success: string | null; last_run: FeedRun | null; active_request: FeedRequest | null;
}
export interface FeedList { connected: boolean; reason: string | null; feeds: Feed[] }

export const fetchFeeds = () => call<FeedList>("/fortress/feeds");
export const fetchRuns = (feed?: string, limit = 10) => call<{ runs: (FeedRun & { feed: string })[] }>(`/fortress/feeds/runs?limit=${limit}${feed ? `&feed=${encodeURIComponent(feed)}` : ""}`);
export const triggerFeed = (feed: string, options: Record<string, unknown>) =>
  call<FeedRequest>(`/fortress/feeds/${encodeURIComponent(feed)}/run`, { method: "POST", body: JSON.stringify({ options }) });
export const pauseFeed = (feed: string) => call(`/fortress/feeds/${encodeURIComponent(feed)}/pause`, { method: "POST", body: "{}" });
export const resumeFeed = (feed: string) => call(`/fortress/feeds/${encodeURIComponent(feed)}/resume`, { method: "POST", body: "{}" });
export const cancelRun = (runId: number) => call(`/fortress/feeds/runs/${runId}/cancel`, { method: "POST", body: "{}" });
export const cancelRequest = (id: number) => call(`/fortress/feeds/requests/${id}/cancel`, { method: "POST", body: "{}" });

export type Tone = "ok" | "warn" | "bad" | "neutral" | "info";

/** What to show for a feed right now, in plain words. */
export function stateOf(f: Feed): { tone: Tone; text: string } {
  if (!f.configured) return { tone: "warn", text: f.reason ?? "Not set up" };
  const a = f.active_request;
  if (a) return a.state === "queued" ? { tone: "info", text: "Queued: starts within a few seconds" } : { tone: "info", text: a.run?.cancel_requested ? "Stopping…" : "Running now" };
  if (f.paused) return { tone: "warn", text: "Paused: it will not start by itself" };
  const l = f.last_run;
  if (!l) return { tone: "neutral", text: "Has not run yet" };
  if (l.status === "failed") return { tone: "bad", text: `Last run failed ${ago(l.finished_at)}: ${l.error ?? "see the run list"}` };
  if (l.status === "partial") return { tone: "warn", text: `Last run finished with a problem ${ago(l.finished_at)}: ${l.error ?? ""}` };
  if (l.status === "idle") return { tone: "neutral", text: `Nothing to do at the last run (${ago(l.finished_at)}): ${l.error ?? "no input"}` };
  if (l.status === "cancelled") return { tone: "neutral", text: `Last run was stopped ${ago(l.finished_at)}` };
  return { tone: "ok", text: `Last run ${ago(l.finished_at)}: ${l.rows_in} found, ${l.rows_out} delivered` };
}

/** The options to send for a trigger: only what the feed supports; `places` is a comma or line separated list. */
export function optionsFor(f: Feed, o: { dry?: boolean; places?: string }): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  if (o.dry) out.dry_run = true;
  const places = (o.places ?? "").split(/[,\n]/).map((s) => s.trim()).filter(Boolean);
  if (places.length && f.options.places) out.places = places;
  return out;
}

export const supportsPlaces = (f: Feed): boolean => Boolean(f.options.places);

export function whenText(f: Feed): string {
  if (!f.configured) return "-";
  if (f.paused) return "paused";
  if (!f.next_run) return "-";
  if (f.next_run === "on request" || f.next_run === "due now") return f.next_run;
  const t = Date.parse(f.next_run);
  return Number.isFinite(t) && t < Date.parse("9000-01-01") ? new Date(t).toLocaleString() : "on request";
}

export const runLabel = (r: FeedRun): string => {
  const secs = r.started_at && r.finished_at ? Math.max(0, Math.round((Date.parse(r.finished_at) - Date.parse(r.started_at)) / 1000)) : null;
  return `${r.rows_in} found, ${r.rows_out} delivered${secs !== null ? `, ${secs < 90 ? `${secs} s` : `${Math.round(secs / 60)} min`}` : ""}`;
};
