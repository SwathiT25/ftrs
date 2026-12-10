/**
 * Build-time default for the `@customer/active` alias: no customer module (GeoInt-only workstation).
 * `vite.config.ts` points the alias at `frontend/<VITE_CUSTOMER>/src/index.ts` instead when a customer is selected.
 */
import type { CustomerUiManifest } from "./types";

export const manifest: CustomerUiManifest | null = null;
export default manifest;
