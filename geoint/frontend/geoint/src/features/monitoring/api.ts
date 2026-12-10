/** The monitoring tools' own client: one JSON/multipart `call` to the active customer's routes (the manifest's `apiPrefix`), the plain error sentence, and the places the person may see. */
import { getActiveCustomer } from "../../modules/registry";
import { joinApiPath } from "./prefix";

/** The URL of a route under the active customer's apiPrefix (throws MissingApiPrefixError when the customer set none). */
export const apiUrl = (path: string): string => joinApiPath(getActiveCustomer()?.apiPrefix, path);

/** The sentence for a failed call: the server's own message (a plain `detail`, or the first validation error with the field it is about), never raw JSON. */
export function errorText(status: number, raw: unknown): string {
  let body: unknown = raw;
  if (typeof raw === "string") { try { body = JSON.parse(raw); } catch { return raw.trim() && raw.length < 300 ? raw.trim() : `Request failed (${status})`; } }
  const detail = body && typeof body === "object" ? (body as { detail?: unknown }).detail : null;
  if (typeof detail === "string") return detail;
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    const message = (detail as { message?: unknown }).message;
    if (typeof message === "string") return message;
  }
  if (Array.isArray(detail) && detail.length) {
    const first = detail[0] as { msg?: unknown; loc?: unknown };
    const field = Array.isArray(first.loc) ? String(first.loc[first.loc.length - 1] ?? "").replace(/_/g, " ") : "";
    const msg = typeof first.msg === "string" ? first.msg.replace(/^Value error, /, "") : "";
    if (msg) return field && !/^(body|query)$/.test(field) ? `${field}: ${msg}` : msg;
  }
  return `Request failed (${status})`;
}

/** The stable error code of a `{detail: {code, message}}` body (for example "place_limit", "needs_crs"), or "" when there is none. */
export function errorCode(raw: unknown): string {
  let body: unknown = raw;
  if (typeof raw === "string") { try { body = JSON.parse(raw); } catch { return ""; } }
  const detail = body && typeof body === "object" ? (body as { detail?: unknown }).detail : null;
  const code = detail && typeof detail === "object" && !Array.isArray(detail) ? (detail as { code?: unknown }).code : null;
  return typeof code === "string" ? code : "";
}

/** A failed call: the plain sentence as `message`, plus the HTTP status and the server's stable `code` so a screen can react to it. */
export class ApiError extends Error {
  status: number;
  code: string;
  constructor(status: number, message: string, code = "") {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

/** One call to the customer's routes: `path` is relative to its apiPrefix (for example "/imagery/inspect"). */
export async function call<T = unknown>(path: string, init?: RequestInit): Promise<T> {
  const isForm = typeof FormData !== "undefined" && init?.body instanceof FormData;
  const res = await fetch(apiUrl(path), { credentials: "same-origin", headers: isForm ? { Accept: "application/json" } : { "Content-Type": "application/json", Accept: "application/json" }, ...init });
  if (res.status === 204) return undefined as T;
  const body = await res.json().catch(() => null);
  if (!res.ok) throw new ApiError(res.status, errorText(res.status, body), errorCode(body));
  return body as T;
}

/** A place the person may see (the fields the tools need). */
export interface MonitoredPlace {
  location_id: number;
  location_name: string;
  active: boolean;
  source: string | null;
  center_lat?: number | null;
  center_lon?: number | null;
  radius_m?: number | null;
  geometry_type?: string | null;
  aoi_geojson?: unknown;
}
export const fetchPlaces = () => call<MonitoredPlace[]>("/locations?active_only=false");
