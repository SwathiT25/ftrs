/** The monitoring tools are GeoInt features: a customer ENABLES the ones it needs in its UI manifest (`features`), and the one core Tools menu lists exactly those the person may use. The
 *  permissions are core permission ids. No React in here: the gating is pure and unit-tested. */

export type MonitoringFeature = "measure" | "cd-polygon" | "cd-geojson" | "cd-pictures" | "cd-history" | "scan-history";
export const ALL_FEATURES: readonly MonitoringFeature[] = ["measure", "cd-polygon", "cd-geojson", "cd-pictures", "cd-history", "scan-history"];

/** What a customer may supply to a feature. `openReview` opens one scan result (the history page and the change-detection result show their "Open before/after review" button only when it is
 *  supplied); it may return a promise, and answering `false` says "not opened" (the dialog then stays). */
export interface MonitoringFeatureHooks {
  openReview?: (changeRunId: string, context?: unknown) => void | boolean | Promise<boolean | void>;
  /** Opens a TEMPORARY comparison (Processing -> Change detection) in the same before/after review viewer, with the correction (feedback) flow. Only offered for comparisons whose pictures have a position. */
  openAnalysisReview?: (analysisId: string) => void | boolean | Promise<boolean | void>;
}

/** The core permissions each feature needs, ALL of them (`null` = none: measuring is for everyone). The three change-detection tools are TEMPORARY (nothing is saved as a place or scan), so they need only the dedicated
 *  comparison permission, which the User role holds. `scan-history` is not a menu item: the customer shows it as a page in its Administration (see `ScanHistoryPage`) with this same permission. */
export const FEATURE_PERMISSION: Record<MonitoringFeature, readonly string[] | null> = {
  measure: null,
  "cd-polygon": ["geoint.changes.compare"],
  "cd-geojson": ["geoint.changes.compare"],
  "cd-pictures": ["geoint.changes.compare"],
  "cd-history": ["geoint.changes.compare"],
  "scan-history": ["geoint.imagery.view"],
};

export type ToolId = "measure-distance" | "measure-area" | "cd-polygon" | "cd-geojson" | "cd-pictures" | "cd-history";
export type ToolGroup = "measure" | "change";
/** Where an entry lives in the shell's menu bar: the Tools dropdown (Measure only) or the Processing menu (the Change detection submenu). */
export type ToolSlot = "tools" | "processing";
export interface ToolEntry { id: ToolId; feature: MonitoringFeature; slot: ToolSlot; group: ToolGroup; label: string; hint: string }

/** The entries in menu order, each with the feature that provides it, the menu it belongs to and a plain-words hint (shown under it and as its tooltip). */
export const TOOL_ENTRIES: readonly ToolEntry[] = [
  { id: "measure-distance", feature: "measure", slot: "tools", group: "measure", label: "Measure distance", hint: "Measure how far apart places on the map are." },
  { id: "measure-area", feature: "measure", slot: "tools", group: "measure", label: "Measure area", hint: "Measure the area of a shape you draw on the map." },
  { id: "cd-polygon", feature: "cd-polygon", slot: "processing", group: "change", label: "Draw a polygon…", hint: "Draw an area on the map, choose a past and a present date, and find what changed." },
  { id: "cd-geojson", feature: "cd-geojson", slot: "processing", group: "change", label: "Upload GeoJSON…", hint: "Upload a GeoJSON, KML or Shapefile, choose a past and a present date, and find what changed." },
  { id: "cd-pictures", feature: "cd-pictures", slot: "processing", group: "change", label: "Upload past and present pictures…", hint: "Upload two pictures (GeoTIFF, or PNG/JPG with a .pgw) and find what changed between them." },
  { id: "cd-history", feature: "cd-history", slot: "processing", group: "change", label: "History of this session…", hint: "Every comparison you made in Processing: open its before/after review again, show it on the map or delete it." },
];

export type Can = ((permission: string) => boolean) | null | undefined;
/** A person may use a feature when it needs no permission, or they hold every one it needs; with no session (no access control) everything is allowed. */
export const featureAllowed = (feature: MonitoringFeature, can: Can): boolean => {
  const needed = FEATURE_PERMISSION[feature];
  return needed === null || !can || needed.every((permission) => can(permission));
};
/** Only the names this version knows (an unknown name in a manifest is ignored, never an error), without repeats. */
export function enabledFeatures(features: readonly unknown[] | null | undefined): MonitoringFeature[] {
  return ALL_FEATURES.filter((f) => (features ?? []).includes(f));
}
export const hasAnyFeature = (features: readonly unknown[] | null | undefined): boolean => enabledFeatures(features).length > 0;

/** Whether the Processing menu is actually shown for this person (the deployment's profile or the chrome can hide it). */
export interface MenuPlacement { processing: boolean }
export const BOTH_MENUS_SHOWN: MenuPlacement = { processing: true };

const allowedEntries = (features: readonly unknown[] | null | undefined, can: Can): ToolEntry[] => {
  const on = new Set(enabledFeatures(features));
  return TOOL_ENTRIES.filter((e) => on.has(e.feature) && featureAllowed(e.feature, can));
};
/** The entries for one menu: the enabled features the person may use whose home is that menu. */
export function menuEntries(slot: ToolSlot, features: readonly unknown[] | null | undefined, can: Can): ToolEntry[] {
  return allowedEntries(features, can).filter((e) => e.slot === slot);
}

export interface ToolMenu { groups: { id: ToolGroup; entries: ToolEntry[] }[] }
/** The Tools dropdown: Measure only; plus, only when the Processing menu is not shown, the change-detection entries that would have lived there (so no tool is ever unreachable).
 *  `null` when there is nothing to show (so the dropdown is not rendered). */
export function toolMenu(features: readonly unknown[] | null | undefined, can: Can, placed: MenuPlacement = BOTH_MENUS_SHOWN): ToolMenu | null {
  const entries = allowedEntries(features, can).filter((e) => e.slot === "tools" || !placed[e.slot]);
  const groups: ToolMenu["groups"] = [];
  for (const group of ["measure", "change"] as const) {
    const inGroup = entries.filter((e) => e.group === group);
    if (inGroup.length) groups.push({ id: group, entries: inGroup });
  }
  return groups.length ? { groups } : null;
}
export const toolIds = (menu: ToolMenu | null): ToolId[] => (menu ? menu.groups.flatMap((g) => g.entries.map((e) => e.id)) : []);
