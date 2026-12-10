/**
 * Activates the customer UI module for this build -- but only if the SERVER agrees.
 *
 * The bundle may contain a customer's UI (selected at build time via `VITE_CUSTOMER`); the backend decides whether that
 * customer is actually loaded. If the backend reports no customer (a GeoInt-only server) or a different one, the UI stays
 * the open GeoInt workstation: no customer slots, no customer plugins, no customer network calls.
 */
import { fetchCustomerDiscovery } from "../access/client";
import type { CustomerDiscovery } from "../access/types";
import { applyBrand } from "../lib/brand";
import { getActiveCustomer, setActiveCustomer } from "./registry";
import type { CustomerUiManifest } from "./types";

let discoveryPromise: Promise<CustomerDiscovery | null> | null = null;
let customerLoadPromise: Promise<CustomerUiManifest | null> | null = null;

/** One shared discovery request for the loader and the access gate. */
export function getCustomerDiscovery(): Promise<CustomerDiscovery | null> {
  discoveryPromise ??= fetchCustomerDiscovery().catch(() => null);
  return discoveryPromise;
}

const norm = (v: string) => v.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");

export function loadActiveCustomer(): Promise<CustomerUiManifest | null> {
  customerLoadPromise ??= (async () => {
    let manifest: CustomerUiManifest | null = null;
    try {
      const mod = await import("@customer/active");
      manifest = (mod.default ?? mod.manifest) ?? null;
    } catch (error) {
      console.error("[GeoInt] Could not load the customer UI module", error);
      return null;
    }
    if (!manifest) return null;                     // GeoInt-only build
    const discovery = await getCustomerDiscovery();
    const serverCustomer = discovery?.customer;
    if (!serverCustomer || norm(serverCustomer.id) !== norm(manifest.id)) return null; // server disagrees -> stay open

    applyBrand(serverCustomer.branding?.app_name);
    setActiveCustomer(manifest);
    return manifest;
  })();
  return customerLoadPromise;
}

let activationPromise: Promise<void> | null = null;

/**
 * Activate workspace-only customer integrations after the access screen has
 * handed over to the map. The manifest itself remains available to login and
 * administration without importing the map/plugin toolchain.
 */
export function activateActiveCustomer(): Promise<void> {
  activationPromise ??= (async () => {
    await loadActiveCustomer();
    const manifest = getActiveCustomer();
    if (!manifest) return;
    const workspace = await manifest.loadWorkspace?.();
    const { getPluginManager } = await import("../hooks/usePlugins");
    const pm = getPluginManager();
    const plugins = [...(manifest.plugins ?? []), ...(workspace?.plugins ?? [])];
    if (plugins.length) pm.registerAll(plugins);
    for (const id of [...(manifest.defaultActivePlugins ?? []), ...(workspace?.defaultActivePlugins ?? [])]) pm.markDefaultActive(id);
    try {
      await manifest.onActivate?.();
    } catch (error) {
      console.error("[GeoInt] Customer UI onActivate failed", error);
    }
  })();
  return activationPromise;
}
