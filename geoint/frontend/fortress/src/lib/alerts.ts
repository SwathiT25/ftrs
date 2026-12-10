/**
 * API client for the change-detection alerts (bell icon) feature. Talks to the
 * `/alerts` sidecar router (see backend/geoint_server/geoint_server/app/alerts.py),
 * reverse-proxied same-origin by nginx (see frontend/geoint/docker/nginx.conf's
 * `location /alerts/` block) exactly like the Trend Analysis `/trend` API.
 */

import { errorText } from "./api";
import type { Alert, AlertConfig, AlertLocation, AlertsFilter } from "../types/alerts";
import { OPTIONAL_RESOURCE_HEADER } from "@app/lib/diagnostics";

const API_BASE = "/alerts";

async function parseJsonOrThrow<T>(response: Response): Promise<T> {
  if (!response.ok) {
    throw new Error(errorText(response.status, await response.text().catch(() => "")));
  }
  return (await response.json()) as T;
}

function toQueryString(filter: AlertsFilter): string {
  const params = new URLSearchParams();
  if (filter.location_id !== undefined) params.set("location_id", String(filter.location_id));
  if (filter.kind) params.set("kind", filter.kind);
  if (filter.start_date) params.set("start_date", filter.start_date);
  if (filter.end_date) params.set("end_date", filter.end_date);
  if (filter.min_percent !== undefined) params.set("min_percent", String(filter.min_percent));
  if (filter.unread_only) params.set("unread_only", "true");
  params.set("limit", String(filter.limit ?? 50));
  params.set("offset", String(filter.offset ?? 0));
  return params.toString();
}

export async function fetchAlerts(filter: AlertsFilter = {}): Promise<Alert[]> {
  const response = await fetch(`${API_BASE}/list?${toQueryString(filter)}`);
  return parseJsonOrThrow<Alert[]>(response);
}

export async function fetchAlertsCount(filter: AlertsFilter = {}): Promise<number> {
  const params = toQueryString(filter);
  const response = await fetch(`${API_BASE}/count?${params}`);
  const data = await parseJsonOrThrow<{ count: number }>(response);
  return data.count;
}

export async function fetchAlertLocations(): Promise<AlertLocation[]> {
  const response = await fetch(`${API_BASE}/locations`);
  return parseJsonOrThrow<AlertLocation[]>(response);
}

export async function fetchUnreadCount(kind?: NonNullable<AlertsFilter["kind"]>): Promise<number> {
  // This is a best-effort background badge poll. Marking it optional keeps a
  // short server restart/network outage from becoming a user-facing
  // diagnostic error; opening the alert panel still uses the actionable list
  // request and reports real failures normally.
  const response = await fetch(`${API_BASE}/unread-count${kind ? `?kind=${kind}` : ""}`, {
    cache: "no-store",
    headers: { [OPTIONAL_RESOURCE_HEADER]: "true" },
  });
  // A 401 means the sign-in ended: say so, so the badge poll can stop instead of asking every minute for hours.
  if (response.status === 401) throw Object.assign(new Error("signed_out"), { status: 401 });
  const data = await parseJsonOrThrow<{ count: number }>(response);
  return data.count;
}

export async function markAlertsRead(alertIds?: number[]): Promise<void> {
  const response = await fetch(`${API_BASE}/mark-read`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ alert_ids: alertIds ?? null }),
  });
  await parseJsonOrThrow<{ status: string }>(response);
}

/**
 * URL for one alert row's "Export" action: a zip of the change-area GeoJSON
 * (from the DB), the before/after mosaic imagery (NAS-backed COGs, best-
 * effort), and a summary of the row's own figures (see `alerts.py`'s
 * `export_alert` for what each piece needs and how a missing one is handled).
 * A plain URL rather than a fetched blob so the browser drives the download
 * natively and picks up the filename from the response's
 * `Content-Disposition` header, same pattern as the AI Assistant's
 * `cdOutputZipUrl`.
 */
export function alertExportUrl(alertId: number): string {
  return `${API_BASE}/${alertId}/export`;
}

/**
 * Make a persisted review URL portable across deployments.
 *
 * Older alert rows may contain the public origin of the server that created
 * them. The review route itself is same-origin, so when the alert is opened
 * in the UI we retain only its path/query and use the origin serving the
 * current application. This also keeps links valid after moving the DB to a
 * different host or IP.
 */
export function alertReviewUrl(value: string): string {
  if (typeof window === "undefined" || !value) return value;
  try {
    const target = new URL(value, window.location.href);
    return `${window.location.origin}${target.pathname}${target.search}${target.hash}`;
  } catch {
    return value;
  }
}

/** The scan result an alert link points at (its ``changeRun`` / ``fortressRun`` id), or ``null`` when the link carries none. */
export function changeRunIdOf(deepLink: string | null | undefined): string | null {
  if (!deepLink) return null;
  try {
    const q = new URL(deepLink, "http://x.invalid").searchParams;
    return (q.get("changeRun") ?? q.get("fortressRun"))?.trim() || null;
  } catch {
    return null;
  }
}

export async function fetchAlertConfig(): Promise<AlertConfig> {
  const response = await fetch(`${API_BASE}/config`);
  return parseJsonOrThrow<AlertConfig>(response);
}

export async function updateAlertConfig(config: AlertConfig): Promise<AlertConfig> {
  const response = await fetch(`${API_BASE}/config`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(config),
  });
  return parseJsonOrThrow<AlertConfig>(response);
}

export interface SendAlertsEmailRequest extends AlertsFilter {
  /** Specific alerts the user checked in the table; wins over the filters above when non-empty. */
  alert_ids?: number[];
  /** Optional one-off recipient override; omitted uses the configured to_emails. */
  to_emails?: string[];
  /** Optional one-off Cc recipient override; omitted uses the configured cc_emails. */
  cc_emails?: string[];
}

export interface SendAlertsEmailResult {
  status: string;
  sent_to: string[];
  alert_count: number;
}

/**
 * Emails a digest of alerts to the configured recipients -- the All Alerts
 * panel's "Send email" button. Sends exactly the checked rows when
 * `alert_ids` is given, otherwise whatever the current Region/From date/To
 * date/etc. filters match.
 */
export async function sendAlertsEmail(request: SendAlertsEmailRequest): Promise<SendAlertsEmailResult> {
  const response = await fetch(`${API_BASE}/send-email`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      alert_ids: request.alert_ids,
      location_id: request.location_id,
      start_date: request.start_date,
      end_date: request.end_date,
      min_percent: request.min_percent,
      unread_only: request.unread_only,
      to_emails: request.to_emails,
      cc_emails: request.cc_emails,
    }),
  });
  return parseJsonOrThrow<SendAlertsEmailResult>(response);
}

/** The end-of-day notice "these regions never got imagery" is stored as an alert row with this source; its regions are joined by "; ". */
export const isMissingImageryNotice = (alert: { source?: string | null }): boolean => alert.source === "imagery_missing";
export const missingRegionsOf = (alert: { location_name: string }): string[] => alert.location_name.split("; ").map((n) => n.trim()).filter(Boolean);
/** An OpenStreetMap change alert (one per watched area and rule, raised when a run closes). `location_name` is already its whole title; `changed_area_percent` carries the number of edits. */
export const isOsmChangeAlert = (alert: { source?: string | null }): boolean => alert.source === "osm_change";
/** Alerts that are notices, not picture changes: they have no area, no percent and no before/after review. */
/** An aircraft-count alert (one per place and picture when the count rose): `location_name` is its whole title; `changed_area_percent` carries the number of aircraft. */
export const isAircraftAlert = (alert: { source?: string | null }): boolean => alert.source === "aircraft";
/** A night-light alert (one per place, night and rule: an outage or a surge against the place's own normal): `location_name` is its whole title; `changed_area_percent` carries the size of the move in percent. */
export const isNightLightAlert = (alert: { source?: string | null }): boolean => alert.source === "nightlight";
export const isNoticeAlert = (alert: { source?: string | null }): boolean => isMissingImageryNotice(alert) || isOsmChangeAlert(alert) || isAircraftAlert(alert) || isNightLightAlert(alert);
export const nightLightPageUrl = (deepLink: string | null | undefined): string => (deepLink && deepLink.startsWith("/#/nightlight") ? deepLink.slice(1) : "#/nightlight");
export const aircraftPageUrl = (deepLink: string | null | undefined): string => (deepLink && deepLink.startsWith("/#/aircraft") ? deepLink.slice(1) : "#/aircraft");
export const osmEditCount = (alert: { changed_area_percent: number }): number => Math.round(alert.changed_area_percent);
export const osmPageUrl = (deepLink: string | null | undefined): string => (deepLink && deepLink.startsWith("/#/osm") ? deepLink.slice(1) : "#/osm");
export const missingNoticeTitle = (alert: { location_name: string; after_date: string | null }, date: string): string => {
  const n = missingRegionsOf(alert).length;
  return `Imagery not available for ${n} region${n === 1 ? "" : "s"} on ${date}`;
};

/** Personal alert e-mail: the signed-in person's own address (confirmed with a code), and which workspace's alerts they get. */
export interface MailSubscription { email: string; verified: boolean; imagery: boolean; nightlight: boolean; unrestricted: boolean; code_pending: boolean }
export interface MailState { subscription: MailSubscription | null; available: boolean; code_sent?: boolean }
const json = { "Content-Type": "application/json", Accept: "application/json" };
export const fetchMailState = async (): Promise<MailState> => parseJsonOrThrow<MailState>(await fetch(`${API_BASE}/subscription`, { credentials: "same-origin" }));
export const saveMail = async (email: string, imagery: boolean, nightlight: boolean): Promise<MailState> =>
  parseJsonOrThrow<MailState>(await fetch(`${API_BASE}/subscription`, { method: "PUT", credentials: "same-origin", headers: json, body: JSON.stringify({ email, imagery, nightlight }) }));
export const confirmMail = async (code: string): Promise<MailState> =>
  parseJsonOrThrow<MailState>(await fetch(`${API_BASE}/subscription/confirm`, { method: "POST", credentials: "same-origin", headers: json, body: JSON.stringify({ code }) }));
export const removeMail = async (): Promise<MailState> => parseJsonOrThrow<MailState>(await fetch(`${API_BASE}/subscription`, { method: "DELETE", credentials: "same-origin", headers: json }));
