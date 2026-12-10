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
  if (status === 423) return "This edit lock is no longer valid. Reopen the correction to continue editing.";
  if (Array.isArray(detail) && detail.length) {
    const first = detail[0] as { msg?: unknown; loc?: unknown };
    const field = Array.isArray(first.loc) ? String(first.loc[first.loc.length - 1] ?? "").replace(/_/g, " ") : "";
    const msg = typeof first.msg === "string" ? first.msg.replace(/^Value error, /, "") : "";
    if (msg) return field && !/^(body|query)$/.test(field) ? `${field}: ${msg}` : msg;
  }
  return `Request failed (${status})`;
}

/** One JSON call to the backend with the error text an administrator can act on. */
export async function call<T = unknown>(url: string, init?: RequestInit): Promise<T> {
  const isForm = typeof FormData !== "undefined" && init?.body instanceof FormData;
  const res = await fetch(url, { credentials: "same-origin", headers: isForm ? { Accept: "application/json" } : { "Content-Type": "application/json", Accept: "application/json" }, ...init });
  if (res.status === 204) return undefined as T;
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    throw new Error(errorText(res.status, body));
  }
  return body as T;
}
