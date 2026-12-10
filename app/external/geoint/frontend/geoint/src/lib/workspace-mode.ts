/**
 * The workspace the person is in (one app, one login, one toggle): the default "imagery" workspace (satellite imagery) or another the customer declares in
 * `CustomerUiManifest.workspaces` (for example "nightlight"). Plain module-level store so any part of the shell (rail, toolbar, administration, alerts) can read it.
 *
 * The choice is remembered per browser and can be set from the address (`?workspace=nightlight`, how the outer platform opens the same app as its own module).
 */
import { useSyncExternalStore } from "react";

export const DEFAULT_WORKSPACE = "imagery";
const KEY = "geoint.workspace";
const LOCK_KEY = "geoint.workspace.locked";
const ID = /^[a-z][a-z0-9_-]{0,31}$/;

/** A URL lock (used when SNSF opens Night light or Satellite imagery as its own window) keeps that window in its module. */
let locked = false;

function initial(): string {
  try {
    const params = new URLSearchParams(window.location.search);
    const hasLockParam = params.has("lock_workspace");
    locked = /^(1|true|yes)$/i.test(params.get("lock_workspace") ?? "");
    if (hasLockParam) {
      try {
        if (locked) window.sessionStorage.setItem(LOCK_KEY, "1");
        else window.sessionStorage.removeItem(LOCK_KEY);
      } catch { /* private window */ }
    } else {
      try { locked = window.sessionStorage.getItem(LOCK_KEY) === "1"; } catch { /* private window */ }
    }
    const asked = params.get("workspace");
    if (asked && ID.test(asked)) {
      // Only remember it for THIS tab/iframe: a Satellite imagery window must not
      // inherit Night light from localStorage (even when navigating to /admin and back).
      try { window.sessionStorage.setItem(KEY, asked); } catch { /* private window */ }
      return asked;
    }
  } catch { /* no window: the default */ }
  try {
    const tabSaved = window.sessionStorage.getItem(KEY);
    if (tabSaved && ID.test(tabSaved)) {
      try { if (!locked) locked = window.sessionStorage.getItem(LOCK_KEY) === "1"; } catch { /* private window */ }
      return tabSaved;
    }
  } catch { /* private window: not remembered */ }
  try {
    const saved = window.localStorage.getItem(KEY);
    if (saved && ID.test(saved)) return saved;
  } catch { /* private window: not remembered */ }
  return DEFAULT_WORKSPACE;
}

let mode = typeof window === "undefined" ? DEFAULT_WORKSPACE : initial();
const listeners = new Set<() => void>();

export function getWorkspaceMode(): string {
  return mode;
}

export function isWorkspaceLocked(): boolean {
  return locked;
}

export function setWorkspaceMode(next: string): void {
  if (locked) return;                                // a module opened as its own window stays there
  const id = ID.test(next) ? next : DEFAULT_WORKSPACE;
  if (id === mode) return;
  mode = id;
  try { window.sessionStorage.setItem(KEY, id); } catch { /* not remembered */ }
  for (const l of listeners) l();
}

function subscribe(l: () => void): () => void {
  listeners.add(l);
  return () => listeners.delete(l);
}

export function useWorkspaceMode(): string {
  return useSyncExternalStore(subscribe, getWorkspaceMode, getWorkspaceMode);
}
