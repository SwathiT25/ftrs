/**
 * Production, GeoInt inside SNSF: the colour theme belongs to SNSF. GeoInt hides its own light/dark switches and follows the theme SNSF's page
 * announces (a `snsf:theme` message from the framing page, accepted only from the configured SNSF address).
 */
import { useSyncExternalStore } from "react";

let following = false;
const listeners = new Set<() => void>();

export function setFollowingHostTheme(value: boolean): void {
  if (following === value) return;
  following = value;
  listeners.forEach((l) => l());
}

export function useFollowingHostTheme(): boolean {
  return useSyncExternalStore((cb) => { listeners.add(cb); return () => listeners.delete(cb); }, () => following, () => false);
}

export const SET_THEME_EVENT = "geoint:set-theme";

/** Start listening for SNSF's theme; returns the cleanup. `origin` is SNSF's address (from the server), nothing else is believed. */
export function followHostTheme(origin: string): () => void {
  setFollowingHostTheme(true);
  const onMessage = (event: MessageEvent) => {
    if (event.source !== window.parent || event.origin !== origin) return;
    const data = event.data as { type?: string; theme?: string } | null;
    if (data?.type !== "snsf:theme" || (data.theme !== "dark" && data.theme !== "light")) return;
    window.dispatchEvent(new CustomEvent(SET_THEME_EVENT, { detail: data.theme }));
  };
  window.addEventListener("message", onMessage);
  try { window.parent.postMessage({ type: "geoint:theme-request" }, origin); } catch { /* no parent */ }
  return () => { window.removeEventListener("message", onMessage); setFollowingHostTheme(false); };
}
