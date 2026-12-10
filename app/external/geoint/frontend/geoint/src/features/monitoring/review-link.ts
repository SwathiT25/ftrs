/** Open a before/after review on the map from an Administration page, and find the way back.

The review layers and the map controller live in the map screen's JavaScript
realm. A full navigation with `?changeRun=` lets the map's deep-link loader
open the result once the map is ready, with the before/after imagery loaded.
The page you left is remembered so you can return to that exact page.
*/
const RETURN_KEY = "geoint.returnToAdmin";

export function openReviewOnMap(changeRunId: string): void {
  const from = window.location.pathname + window.location.search;
  if (from === "/admin" || from.startsWith("/admin/") || from === "/account" || from.startsWith("/account/")) {
    try { window.sessionStorage.setItem(RETURN_KEY, from); } catch { /* storage disabled: browser Back still works */ }
  }
  const url = new URL("/", window.location.origin);
  url.searchParams.set("changeRun", changeRunId);
  window.location.assign(url.toString());
}

/** The Administration page the person came from (kept until they use it). */
export function getReturnPath(): string | null {
  try { return window.sessionStorage.getItem(RETURN_KEY); } catch { return null; }
}

export function clearReturnPath(): void {
  try { window.sessionStorage.removeItem(RETURN_KEY); } catch { /* nothing to clear */ }
}

/** Open a temporary Processing comparison in the before/after viewer on the map. */
export function openAnalysisReviewOnMap(analysisId: string): void {
  const from = window.location.pathname + window.location.search;
  if (from === "/admin" || from.startsWith("/admin/") || from === "/account" || from.startsWith("/account/")) {
    try { window.sessionStorage.setItem(RETURN_KEY, from); } catch { /* browser Back still works */ }
  }
  const url = new URL("/", window.location.origin);
  url.searchParams.set("analysisId", analysisId);
  window.location.assign(url.toString());
}
