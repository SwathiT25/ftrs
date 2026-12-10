/**
 * Global `fetch` guard installed while a module's access domain is active.
 *
 * Existing code (Fortress, alerts, assistant, plugins ...) calls `fetch("/fortress/...")` directly. Instead of editing
 * every call site, the guard adds the CSRF header to *same-origin unsafe* requests and reports a lost session on a 401.
 * It never touches cross-origin requests (the token must not leave the origin) and never reads or logs bodies.
 */
import { getCsrfToken } from "./client";
import { getFrameToken } from "./frame-session";

const UNSAFE = new Set(["POST", "PUT", "PATCH", "DELETE"]);
const RETRY_WAITS = [1500, 3000, 6000];

let installed = false;
let original: typeof fetch | null = null;
let onSessionLost: (() => void) | null = null;
let refreshCsrf: (() => Promise<boolean>) | null = null;

function isSameOrigin(input: RequestInfo | URL): boolean {
  try {
    const raw = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    const url = new URL(raw, window.location.href);
    return url.origin === window.location.origin;
  } catch {
    return false;
  }
}

function methodOf(input: RequestInfo | URL, init?: RequestInit): string {
  if (init?.method) return init.method.toUpperCase();
  if (typeof Request !== "undefined" && input instanceof Request) return input.method.toUpperCase();
  return "GET";
}

// The server's own paths (the same set nginx proxies). A link to one of these needs the session, which in the cookie-less framed mode is only a header.
const API_PATH = /^\/(sidecar|rag|trend|alerts|fortress)\//;

function filenameFrom(response: Response, fallback: string): string {
  const m = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(response.headers.get("Content-Disposition") ?? "");
  try { return m ? decodeURIComponent(m[1]) : fallback; } catch { return m ? m[1] : fallback; }
}

/**
 * A plain `<a href>` cannot send the session header, so in the cookie-less framed mode a download link to the server would be refused (401).
 * Such a click is caught here and the file is fetched with the header (the guarded `fetch`), then saved. Every other click is left alone.
 */
function installDownloadGuard(): void {
  if (typeof document === "undefined") return;
  document.addEventListener("click", (event) => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || !getFrameToken()) return;
    const a = (event.target as Element | null)?.closest?.("a[href]") as HTMLAnchorElement | null;
    if (!a || a.origin !== window.location.origin || !API_PATH.test(a.pathname)) return;
    event.preventDefault();
    const fallback = a.getAttribute("download") || a.pathname.split("/").pop() || "download";
    void window.fetch(a.href).then(async (response) => {
      if (!response.ok) throw new Error(String(response.status));
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url; link.download = filenameFrom(response, fallback);
      document.body.appendChild(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
    }).catch(() => { void import("../lib/confirm-ask").then((m) => m.askConfirm({ title: "The download could not be started", message: "Please try again.", noCancel: true })); });
  }, true);
}

export function installAuthFetch(handlers: { onSessionLost: () => void; refreshCsrf?: () => Promise<boolean> }): void {
  onSessionLost = handlers.onSessionLost;
  refreshCsrf = handlers.refreshCsrf ?? null;
  if (installed || typeof window === "undefined") return;
  installed = true;
  installDownloadGuard();
  original = window.fetch.bind(window);
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const real = original as typeof fetch;
    if (!isSameOrigin(input)) return real(input, init);
    let nextInit = init;
    const csrf = getCsrfToken();
    const held = getFrameToken();           // a framed GeoInt without cookies: the same session, carried in a header
    if ((csrf && UNSAFE.has(methodOf(input, init))) || held) {
      const headers = new Headers(init?.headers ?? (typeof Request !== "undefined" && input instanceof Request ? input.headers : undefined));
      if (csrf && UNSAFE.has(methodOf(input, init)) && !headers.has("X-GeoInt-CSRF")) headers.set("X-GeoInt-CSRF", csrf);
      if (held && !headers.has("X-GeoInt-Session")) headers.set("X-GeoInt-Session", held);
      nextInit = { ...init, headers };
    }
    let response = await real(input, nextInit);
    // The application is restarting (nginx answers 502/503 for a moment): wait and ask again quietly instead of showing an error.
    // Only harmless reads, at most three more times (1.5 s, 3 s, 6 s).
    const method = methodOf(input, init);
    for (const wait of RETRY_WAITS) {
      if (!(method === "GET" || method === "HEAD") || (response.status !== 502 && response.status !== 503)) break;
      await new Promise((r) => setTimeout(r, wait));
      response = await real(input, nextInit);
    }
    // The page holds an older CSRF token than the session (another tab signed in again): fetch the current one and send the write once more.
    if (response.status === 403 && UNSAFE.has(method) && refreshCsrf) {
      const detail = await response.clone().json().then((b: { detail?: string }) => b?.detail).catch(() => undefined);
      if (detail === "csrf_failed" && (await refreshCsrf())) {
        const fresh = getCsrfToken();
        const headers = new Headers(nextInit?.headers);
        if (fresh) headers.set("X-GeoInt-CSRF", fresh);
        response = await real(input, { ...nextInit, headers });
      }
    }
    if (response.status === 401) {
      // Only an *authentication* 401 ends the session; a step-up 401 is handled by the access client.
      response
        .clone()
        .json()
        .then((body: { detail?: string }) => {
          if (body?.detail === "authentication_required") onSessionLost?.();
        })
        .catch(() => undefined);
    }
    return response;
  };
}

export function uninstallAuthFetch(): void {
  if (installed && original) window.fetch = original;
  installed = false;
  original = null;
  onSessionLost = null;
  refreshCsrf = null;
}
