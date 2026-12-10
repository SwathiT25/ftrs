/**
 * Addresses of the Administration pages: `/admin/users`, `/admin/overview` ... and a person's own page at `/account`. Each page has a
 * readable address of its own (so it can be bookmarked or shared), and `/account` is not under `/admin` because anyone may open it.
 * Old `/admin/#/users` links, and code that sets `location.hash`, still work: they are turned into the readable address.
 */
export const ACCOUNT_ID = "account";

export function pathFor(id: string): string {
  return id === ACCOUNT_ID ? "/account" : `/admin/${encodeURIComponent(id)}`;
}

/** True for the addresses the admin app serves: `/admin`, `/admin/...` and `/account`. */
export function isAdminPath(pathname: string): boolean {
  const p = pathname.replace(/\/+$/, "");
  return p === "/admin" || p.startsWith("/admin/") || p === "/account";
}

/** The page id in an address (`""` for the bare `/admin`). A legacy `#/id` hash is read too. */
export function idFromLocation(loc: { pathname: string; hash: string } = window.location): string {
  const h = /^#\/?([^?]*)/.exec(loc.hash);
  if (h && h[1]) return decodeURIComponent(h[1]).replace(/\/+$/, "");
  const p = loc.pathname.replace(/\/+$/, "");
  if (p === "/account") return ACCOUNT_ID;
  const m = /^\/admin\/([^/]+)/.exec(p);
  return m ? decodeURIComponent(m[1]) : "";
}

/** Go to a page without reloading: update the address and tell the app. */
export function navigate(id: string, replace = false): void {
  const url = pathFor(id) + window.location.search;
  if (window.location.pathname + window.location.search === url && !window.location.hash) return;
  if (replace) window.history.replaceState(null, "", url);
  else window.history.pushState(null, "", url);
  window.dispatchEvent(new PopStateEvent("popstate"));
}
