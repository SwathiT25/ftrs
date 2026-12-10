/** Type of the build-time alias `@customer/active` (see vite.config.ts). */
declare module "@customer/active" {
  export const manifest: import("@/modules/types").CustomerUiManifest | null;
  const _default: import("@/modules/types").CustomerUiManifest | null;
  export default _default;
}

declare module "@customer/theme.css";
