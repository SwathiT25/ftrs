/**
 * Fortress_SICD major UI. Built into the frontend bundle only when `VITE_CUSTOMER=fortress`; GeoInt (the shell)
 * consults it through the `CustomerUiManifest` contract and never imports it directly.
 */
import { lazy } from "react";
import type { CustomerUiManifest } from "@app/modules/types";
import { requestRailPanel } from "@app/lib/rail-panel-signal";
import { setWorkspaceMode } from "@app/lib/workspace-mode";
import OsmIcon from "./osm/monitor/OsmIcon";
import { Anchor, CalendarDays, ClipboardCheck, Cog, Database, Download, Flame, History, Layers, LayoutDashboard, Mail, MapPin, MapPinned, Moon, Palette, Plane, Radar, ScanLine, ScanSearch, Zap } from "lucide-react";
import FortressLoginScreen from "./components/FortressLoginScreen";
import { AfterSettings, BeforeSettings } from "./components/ToolbarSlots";

const LocationsPage = lazy(() => import("./admin/LocationsPage"));
const BorderMapPage = lazy(() => import("./admin/BorderMapPage"));
const CorrectionsPage = lazy(() => import("./admin/CorrectionsPage"));
const DataPage = lazy(() => import("./admin/DataPage"));
const ManualScanPage = lazy(() => import("./admin/ManualScanPage"));
const MapDataPage = lazy(() => import("./admin/MapDataPage"));
const OperationsPage = lazy(() => import("./admin/OperationsPage"));
const AlertsPage = lazy(() => import("./admin/AlertsPage"));
const ChangeHistoryPage = lazy(() => import("./admin/ChangeHistoryPage"));
const AircraftPage = lazy(() => import("./flight/AircraftPage"));
const FeedsPage = lazy(() => import("./feeds/FeedsPage"));
const OsmUpdatePage = lazy(() => import("./osm/OsmUpdatePage"));
const OsmOperationsPage = lazy(() => import("./osm/OsmOperationsPage"));
const NightLightOpsPage = lazy(() => import("./nightlight/NightLightOpsPage"));
const NightChangeDashboardPage = lazy(() => import("./nightlight/NightChangeDashboardPage"));
const NightRegionsAdminPage = lazy(() => import("./nightlight/NightRegionsAdminPage"));
const NightDataHubPage = lazy(() => import("./nightlight/NightDataHubPage"));
const NightBorderMapPage = lazy(() => import("./nightlight/NightBorderMapPage"));
const NightRegionGroupsPage = lazy(() => import("./nightlight/NightRegionGroupsPage"));
const NightUserRegionsEditor = lazy(() => import("./nightlight/NightUserRegionsEditor"));
const NightLightFeedsPage = lazy(() => import("./nightlight/NightLightFeedsPage"));

export const manifest: CustomerUiManifest = {
  id: "fortress_sicd",
  // The Fortress cockpit is not a GIS workbench: no Project/Edit/View/... menu bar, quick-action row or side panels (the bottom status bar stays).
  chrome: {
    gisMenus: true,
    sidePanels: false,
    settings: "hidden",
    basemaps: "osm-esri",
    hideAdminPages: [],
    // Keep the compact basemap selector with the map's navigation controls;
    // full layer management remains in the Layers panel.
    mapControls: {
      navigation: true,
      fullscreen: false,
      compass: false,
      geolocate: false,
      globe: true,
      terrain: true,
      scale: false,
      attribution: true,
      logo: false,
      "maptoolkit-logo": false,
      "layer-control": true,
    },
  },
  // The monitoring tools are GeoInt core features; Fortress only says where its routes are and which tools it switches on. Tools lists Measure; Processing -> Change detection
  // lists the three change-detection types; Scan history is the Administration page below. Each shows only to the people who hold its permissions.
  apiPrefix: "/fortress",
  extraBasemaps: [
    { id: "sentinel-2-satellite", name: "Sentinel-2 satellite", styleUrl: "/fortress/satellite-basemap/style.json" },
  ],
  features: ["measure", "cd-polygon", "cd-geojson", "cd-pictures", "cd-history", "scan-history"],
  featureHooks: {
    // The scan history opens a result in the usual before/after review (asking first when an unsaved review is open).
    openReview: async (changeRunId) => {
      const review = await import("./review/loader");
      if (!(await review.confirmLeaveReview())) return false;
      await review.openReview({ kind: "run", changeRunId }, "alert");
    },
    // A temporary comparison from Processing -> Change detection opens in the same viewer (before/after slider, outlines, corrections and the feedback loop).
    openAnalysisReview: async (analysisId) => {
      const review = await import("./review/loader");
      if (!(await review.confirmLeaveReview())) return false;
      await review.openReview({ kind: "analysis", analysisId }, "other");
    },
  },
  version: "1.0.0",
  LoginScreen: FortressLoginScreen,
  // Workspace integrations are loaded only after the access flow hands over to the map.
  loadWorkspace: async () => {
    const [{ MOSAIC_TIMELINE_PLUGIN_ID, mosaicTimelinePlugin }, { setIndiaBoundaryUrl }] = await Promise.all([
      import("@geoint/plugins"),
      import("@geoint/map"),
    ]);
    setIndiaBoundaryUrl("/fortress/reference/india-boundary");
    // the side panels are separate downloads: fetch them quietly once the map is up, so the first click opens at once instead of on a blank column
    const idle = (fn: () => void): void => { const w = window as Window & { requestIdleCallback?: (cb: () => void, o?: { timeout: number }) => number }; if (w.requestIdleCallback) w.requestIdleCallback(fn, { timeout: 4000 }); else window.setTimeout(fn, 1500); };
    if (window.location.hash.startsWith("#/osm")) requestRailPanel("osm-monitor");       // an alert e-mail or an old link: open the monitor panel
    if (window.location.hash.startsWith("#/nightlight")) { setWorkspaceMode("nightlight"); requestRailPanel("nl-regions"); }  // a night-light alert (bell or e-mail): open the night-light panel on that place and night
    idle(() => { void import("./components/TrendAnalysisDockPanel"); void import("./borders/BorderScanPanel"); void import("./osm/OsmRailPanel"); void import("./nightlight/NightTimelinePanel"); });
    return { plugins: [mosaicTimelinePlugin], defaultActivePlugins: [MOSAIC_TIMELINE_PLUGIN_ID] };
  },
  // "My locations" search priority (the customer's own site list) joins the geocoder only for this customer.
  onActivate: async () => {
    await import("@app/lib/my-locations-search");
  },
  // The border scanning workspace sits on the map screen for the people who may run scans.
  railPanels: [
    { id: "border-scan", title: "Border scan", icon: ScanLine, permission: "geoint.scan.view", component: lazy(() => import("./borders/BorderScanPanel")) },
    // OpenStreetMap changes in the watched areas, drawn on this map; the Past and Now version of any change load as layers. The full monitor stays in Administration.
    { id: "osm-monitor", title: "OSM monitoring", icon: OsmIcon, permission: "fortress_sicd.osm.view", component: lazy(() => import("./osm/OsmRailPanel")) },
  ],
  // Night light is its own working area inside this app (same login): its own rail, trend, alerts, administration and a dark OpenStreetMap base map.
  workspaceLabel: "Satellite imagery",
  workspaces: {
    nightlight: {
      label: "Night light",
      permission: "fortress_sicd.nightlight.view",
      basemap: "geoint://osm-dark",
      hidePlugins: ["geoint-mosaic-timeline"],
      alertKinds: ["nightlight"],
      userRegionsEditor: NightUserRegionsEditor, userRegionsPermission: "fortress_sicd.nightlight.manage",
      assistantPanel: lazy(() => import("./nightlight/NightAssistantPanel").then((m) => ({ default: m.NightAssistantPanel }))),
      // the satellite workspace opens on its Mosaic Timeline; night light opens on its own on first visit, and preserves the active panel on return
      onEnter: (info) => { void import("./nightlight/layers").then((m) => { m.startNightLayers(); if (!info?.returning) window.setTimeout(() => requestRailPanel("nl-timeline"), 300); }); },
      // left rail: Timeline, Layers, Trend analysis, Border monitoring. The other panels (menuOnly) open from the Processing menu.
      railOrder: ["nl-timeline", "layers", "trend-analysis", "nl-border", "nl-intensity", "nl-rgb", "nl-maritime", "nl-regions", "nl-events"],
      onExit: () => { void import("./nightlight/layers").then((m) => m.pauseNightLayers()); },
      trendDock: lazy(() => import("./nightlight/NightTrendDockPanel").then((m) => ({ default: m.NightTrendDockPanel }))),
      railPanels: [
        { id: "nl-timeline", title: "Mosaic Timeline", icon: CalendarDays, permission: "fortress_sicd.nightlight.view", component: lazy(() => import("./nightlight/NightTimelinePanel")) },
        { id: "nl-intensity", menuOnly: true, title: "Intensity", icon: Flame, permission: "fortress_sicd.nightlight.view", component: lazy(() => import("./nightlight/NightIntensityPanel")) },
        { id: "nl-border", title: "Border monitoring", icon: Radar, permission: "fortress_sicd.nightlight.view", component: lazy(() => import("./nightlight/NightBorderPanel")) },
        { id: "nl-rgb", menuOnly: true, title: "RGB composite", icon: Palette, permission: "fortress_sicd.nightlight.view", component: lazy(() => import("./nightlight/NightRgbPanel")) },
        { id: "nl-maritime", menuOnly: true, title: "Maritime", icon: Anchor, permission: "fortress_sicd.nightlight.view", component: lazy(() => import("./nightlight/NightMaritimePanel")) },
        { id: "nl-regions", menuOnly: true, title: "Regions", icon: MapPinned, permission: "fortress_sicd.nightlight.view", component: lazy(() => import("./nightlight/NightRegionsPanel")) },
        { id: "nl-events", menuOnly: true, title: "Outages & surges", icon: Zap, permission: "fortress_sicd.nightlight.view", component: lazy(() => import("./nightlight/NightEventsPanel")) },
      ],
      // The Processing menu of night light: where each part of the JPSS app now lives.
      processingMenu: [
        { id: "nl-open-dashboard", label: "Intelligence hub", icon: LayoutDashboard, onSelect: () => window.location.assign("/admin/nl-dashboard") },
        { id: "nl-open-intensity", label: "Intensity analysis", icon: Flame, onSelect: () => requestRailPanel("nl-intensity") },
        { id: "nl-open-rgb", label: "RGB composite", icon: Palette, onSelect: () => requestRailPanel("nl-rgb") },
        { id: "nl-open-maritime", label: "Maritime", icon: Anchor, onSelect: () => requestRailPanel("nl-maritime") },
        { id: "nl-open-regions", label: "Regions", icon: MapPinned, onSelect: () => requestRailPanel("nl-regions") },
        { id: "nl-open-events", label: "Outages and surges", icon: Zap, onSelect: () => requestRailPanel("nl-events") },
        { id: "nl-open-ops", label: "Collector and settings…", icon: Cog, permission: "fortress_sicd.nightlight.manage", onSelect: () => window.location.assign("/admin/nightlight") },
        { id: "nl-open-feeds", label: "Data feeds (NASA / VIIRS)", icon: Database, permission: "fortress_sicd.nightlight.manage", onSelect: () => window.location.assign("/admin/nl-feeds") },
      ],
    },
  },
  adminPages: [
    { id: "data", section: "monitoring", label: "Data", group: "Scans & data", icon: Database, permission: "geoint.scan.view", component: DataPage, navOrder: 30 },
    { id: "corrections", section: "review", label: "Corrections", group: "Activity & review", icon: ClipboardCheck, permission: "geoint.admin.audit", component: CorrectionsPage, navOrder: 10 },
    { id: "locations", section: "places", label: "Administration", group: "Places & regions", icon: MapPin, permission: "geoint.imagery.view", component: LocationsPage, navOrder: 10 },
    // running the OSM monitor (health, scan, schedule, storage). Looking at the changes is on the map, in the OSM monitor panel.
    { id: "osm", section: "osm-monitor", label: "OSM monitoring", group: "OSM monitoring", icon: OsmIcon, permission: "geoint.scan.run", component: OsmOperationsPage, wide: true, navOrder: 10 },
    { id: "osm-update", section: "osm-monitor", label: "OSM basemap update", group: "OSM monitoring", icon: Database, permission: "geoint.scan.run", component: OsmUpdatePage, wide: true, navOrder: 20 },
    // running night light (is the data arriving, the collector, how a change is judged). Looking at the light is on the map, in the Night lights panel.
    { id: "nl-dashboard", section: "overview", label: "Intelligence hub", group: "Overview", icon: LayoutDashboard, permission: "fortress_sicd.nightlight.view", component: NightChangeDashboardPage, wide: true, navOrder: 5, workspace: "nightlight" },
    { id: "nl-regions", section: "places", label: "Regions", group: "Places & regions", icon: MapPinned, permission: "fortress_sicd.nightlight.view", component: NightRegionsAdminPage, navOrder: 10, workspace: "nightlight" },
    { id: "nl-border-map", section: "places", label: "Border map", group: "Places & regions", icon: ScanLine, permission: "fortress_sicd.nightlight.view", component: NightBorderMapPage, fullBleed: true, navOrder: 15, workspace: "nightlight" },
    { id: "nl-region-groups", section: "places", label: "Region groups", group: "Places & regions", icon: Layers, permission: "fortress_sicd.nightlight.manage", component: NightRegionGroupsPage, navOrder: 20, workspace: "nightlight" },
    { id: "nl-datahub", section: "nightlight", label: "Data hub", group: "Night-light operations", icon: Download, permission: "fortress_sicd.nightlight.manage", component: NightDataHubPage, wide: true, navOrder: 20, workspace: "nightlight" },
    { id: "nl-feeds", section: "nightlight", label: "Data feeds", group: "Night-light operations", icon: Database, permission: "fortress_sicd.nightlight.manage", component: NightLightFeedsPage, navOrder: 30, workspace: "nightlight" },
    { id: "nightlight", section: "nightlight", label: "Night-light operations", group: "Night-light operations", icon: Moon, permission: "fortress_sicd.nightlight.manage", component: NightLightOpsPage, wide: true, navOrder: 10, workspace: "nightlight" },
    { id: "aircraft", section: "places", label: "Aircraft", group: "Places & regions", icon: Plane, permission: "geoint.changes.view", component: AircraftPage, navOrder: 40 },
    { id: "border-map", section: "places", label: "Border map", group: "Places & regions", icon: ScanLine, permission: "geoint.scan.view", component: BorderMapPage, fullBleed: true, navOrder: 20 },
    { id: "manual-scan", section: "monitoring", label: "Scan places", group: "Scans & data", icon: ScanSearch, permission: "geoint.scan.run", component: ManualScanPage, navOrder: 10 },
    { id: "change-history", section: "review", label: "Change history", group: "Activity & review", icon: History, permission: "geoint.changes.view", component: ChangeHistoryPage, navOrder: 30 },
    { id: "scan-history", section: "review", label: "Scan history", group: "Activity & review", icon: History, permission: "geoint.admin.audit", component: lazy(() => import("@app/features/monitoring/ScanHistoryPage")), navOrder: 20 },
    { id: "operations", section: "monitoring", label: "Border & region scans", group: "Scans & data", icon: Radar, permission: "geoint.admin.regions", component: OperationsPage, navOrder: 20 },
    { id: "feeds", section: "monitoring", label: "Data feeds", group: "Scans & data", icon: Database, permission: "geoint.scan.run", component: FeedsPage, navOrder: 45 },
    { id: "alerts", section: "monitoring", label: "Alert e-mails", group: "Scans & data", icon: Mail, permission: "geoint.admin.system", component: AlertsPage, navOrder: 40 },
    { id: "map-data", section: "monitoring", label: "Map data", group: "Scans & data", icon: Layers, permission: "geoint.scan.configure", component: MapDataPage, navOrder: 60 },
  ],
  slots: {
    "toolbar.before-settings": BeforeSettings,
    "admin.group-tools": lazy(() => import("./admin/GroupTools").then((m) => ({ default: m.GroupTools }))),
    "toolbar.after-settings": AfterSettings,
    "admin.overview": lazy(() => import("./admin/OperationsDashboardPage")),
    "layers.review": lazy(() => import("./review/LayersReview")),
    "shell.overlays": lazy(() => import("./components/ShellOverlays")),
    "basemap.extras": lazy(() => import("./weather/WeatherBasemapSection")),
    "assistant.launcher": lazy(() => import("./components/AssistantLauncherButton").then((m) => ({ default: m.AssistantLauncherButton }))),
    "assistant.panel": lazy(() => import("./components/AssistantPanel").then((m) => ({ default: m.AssistantPanel }))),
    "trend.dock": lazy(() => import("./components/TrendAnalysisDockPanel").then((m) => ({ default: m.TrendAnalysisDockPanel }))),
  },
};

// Night light is an optional module: when the deployment's module list (runtime config, from GEOINT_MODULES) does not name "nl", its workspace is not offered at all.
const deployedModules = (typeof window !== "undefined"
  ? (window as unknown as { __GEOINT_DEPLOYMENT_ENV__?: Record<string, string> }).__GEOINT_DEPLOYMENT_ENV__?.VITE_GEOINT_MODULES
  : undefined);
if (deployedModules && !deployedModules.split(",").map((m) => m.trim()).includes("nl") && manifest.workspaces) {
  delete (manifest.workspaces as Record<string, unknown>).nightlight;
}

export default manifest;

