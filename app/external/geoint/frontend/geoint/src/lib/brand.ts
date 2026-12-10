/**
 * The product name the user sees. A customer deployment shows its own name (`branding.app_name`) everywhere instead of
 * "GeoInt": the document title, the toolbar and every translated string that mentions the platform.
 */
import i18n from "../i18n";

const PLATFORM_NAME = "GeoInt";
let appName = PLATFORM_NAME;

export const getAppName = (): string => appName;

function rebrand(value: unknown): unknown {
  if (typeof value === "string") return value.includes(PLATFORM_NAME) ? value.split(PLATFORM_NAME).join(appName) : value;
  if (Array.isArray(value)) return value.map(rebrand);
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, rebrand(v)]));
  return value;
}

const done = new Set<string>();   // languages already rewritten (a catalog loaded later is rewritten when it arrives)

function rewrite(lng: string): void {
  if (done.has(lng) || !i18n.hasResourceBundle(lng, "translation")) return;
  done.add(lng);
  i18n.addResourceBundle(lng, "translation", rebrand(i18n.getResourceBundle(lng, "translation")), true, true);
}

export function applyBrand(name: string | null | undefined): void {
  const next = (name ?? "").trim();
  if (!next || next === PLATFORM_NAME) return;
  appName = next;
  document.title = next;
  document.querySelector('meta[name="apple-mobile-web-app-title"]')?.setAttribute("content", next);
  Object.keys(i18n.store?.data ?? {}).forEach(rewrite);
  i18n.on("added", (lng: string) => rewrite(lng));
  i18n.on("languageChanged", (lng: string) => rewrite(lng));
}
