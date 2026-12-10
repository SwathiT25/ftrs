/** Process-wide holder of the active customer UI manifest (or none: the open GeoInt workstation). */
import { useSyncExternalStore } from "react";
import type { CustomerSlots, CustomerUiManifest, SlotName } from "./types";

let active: CustomerUiManifest | null = null;
const listeners = new Set<() => void>();

export function setActiveCustomer(manifest: CustomerUiManifest | null): void {
  active = manifest;
  for (const l of listeners) l();
}

export function getActiveCustomer(): CustomerUiManifest | null {
  return active;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useActiveCustomer(): CustomerUiManifest | null {
  return useSyncExternalStore(subscribe, getActiveCustomer, getActiveCustomer);
}

/** The customer's component for a slot, or `undefined` when no customer / the customer doesn't provide it. */
export function useCustomerSlot<K extends SlotName>(name: K): CustomerSlots[K] | undefined {
  const manifest = useActiveCustomer();
  return manifest?.slots?.[name];
}
