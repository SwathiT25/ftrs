import { test } from "node:test";
import assert from "node:assert/strict";
import { DEFAULT_WORKSPACE, getWorkspaceMode, setWorkspaceMode } from "./workspace-mode";

test("the default workspace is satellite imagery and only a well-formed id is accepted", () => {
  assert.equal(getWorkspaceMode(), DEFAULT_WORKSPACE);
  setWorkspaceMode("nightlight");
  assert.equal(getWorkspaceMode(), "nightlight");
  setWorkspaceMode("../../etc");                    // not an id: falls back to the default instead of storing it
  assert.equal(getWorkspaceMode(), DEFAULT_WORKSPACE);
  setWorkspaceMode("Night Light");
  assert.equal(getWorkspaceMode(), DEFAULT_WORKSPACE);
});

test("?workspace=nightlight in the URL is remembered for this tab only (so a new MRS window stays in MRS)", async () => {
  const session = new Map<string, string>();
  const local = new Map<string, string>();
  const prevWindow = (globalThis as { window?: unknown }).window;
  (globalThis as { window: unknown }).window = {
    location: { search: "?workspace=nightlight" },
    sessionStorage: { getItem: (k: string) => session.get(k) ?? null, setItem: (k: string, v: string) => session.set(k, v) },
    localStorage: { getItem: (k: string) => local.get(k) ?? null, setItem: (k: string, v: string) => local.set(k, v) },
  };
  try {
    const mod = await import(`./workspace-mode.ts?t=${Date.now()}`);
    assert.equal(mod.getWorkspaceMode(), "nightlight");
    assert.equal(session.get("geoint.workspace"), "nightlight");
    assert.equal(local.get("geoint.workspace"), undefined);
  } finally {
    if (prevWindow === undefined) delete (globalThis as { window?: unknown }).window;
    else (globalThis as { window: unknown }).window = prevWindow;
  }
});
