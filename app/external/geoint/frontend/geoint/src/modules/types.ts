/**
 * The GeoInt UI SDK contract between the shell (GeoInt) and a customer's major UI.
 *
 * GeoInt never imports a customer. At build time the alias `@customer/active` resolves to the selected customer's
 * package (or to a stub exporting `null` for a GeoInt-only build); the shell loads it lazily and consults it only
 * through this interface.
 */
import type { BuiltInMapControl, MapController } from "@geoint/map";
import type { GeoIntPlugin } from "@geoint/plugins";
import type { MonitoringFeature, MonitoringFeatureHooks } from "../features/monitoring/features";
import type { ComponentType, LazyExoticComponent, PointerEvent as ReactPointerEvent, ReactNode, RefObject } from "react";

export type AnyComponent<P = Record<string, never>> = ComponentType<P> | LazyExoticComponent<ComponentType<P>>;

/** Props handed to slot components that need the map. */
export interface MapSlotProps {
  mapControllerRef: RefObject<MapController | null>;
}

export interface ToolbarRightProps {
  buttonClassName: string;
  buttonSize: "icon" | "sm" | "default" | "lg";
  iconClassName: string;
  showLabels: boolean;
  /** The layout setting that shows the module's operations entry point. */
  fortressVisible: boolean;
  /** True when the built-in Settings dialog is rendered (the module then lives inside it). */
  settingsVisible: boolean;
}

/** Props for customer tools placed alongside the brand in the top toolbar. */
export interface ToolbarMapToolsProps extends MapSlotProps {
  mapReadyGeneration: number;
}

export interface ShellOverlayProps extends MapSlotProps {
  mapReadyGeneration: number;
}

export interface RailPanelProps extends MapSlotProps {
  /** Collapse this panel (the user can also click its rail entry). */
  onClose: () => void;
}

/** A panel a customer adds to the left rail, next to Layers / Mosaic Timeline / Trend Analysis. */
export interface RailPanel {
  id: string;
  title: string;
  icon: ComponentType<{ className?: string }>;
  /** Permission needed to see the entry (hidden otherwise; always shown when the deployment has no login). */
  permission?: string;
  /** Not an entry in the left rail: the panel opens only when something asks for it (a menu item, an alert link) and takes the rail's surface while open. */
  menuOnly?: boolean;
  component: AnyComponent<RailPanelProps>;
}

export interface TrendDockProps {
  onResizeStart: (event: ReactPointerEvent<HTMLDivElement>) => void;
  /** The live map used by the synchronized imagery/change timeline. */
  mapControllerRef: RefObject<MapController | null>;
}

export interface GroupToolsProps {
  /** Add these place ids to the group being edited. */
  onAdd: (locationIds: number[]) => void;
  /** Call after the tool created a new place, so the member list shows it. */
  onPlacesChanged: () => void;
}

/** Everything a customer can put into the shell. Every entry is optional. */
export interface CustomerSlots {
  /** Compact map tools placed in the top toolbar beside the customer brand. */
  "toolbar.map-tools"?: AnyComponent<ToolbarMapToolsProps>;
  /** Top-toolbar items placed just before the Settings button (scan indicator, operations dialog ...). */
  "toolbar.before-settings"?: AnyComponent<ToolbarRightProps>;
  /** Top-toolbar items placed just after the Settings button (alerts bell ...). */
  "toolbar.after-settings"?: AnyComponent<ToolbarRightProps>;
  /** A section of the Settings dialog (id `fortress`). Presence enables the entry. */
  "settings.section"?: AnyComponent;
  /** Mounted once at the shell root (deep-link loader, before/after compare overlay ...). */
  "shell.overlays"?: AnyComponent<ShellOverlayProps>;
  /** Floating assistant launcher button. */
  "assistant.launcher"?: AnyComponent;
  /** The assistant panel (opened by the launcher). */
  "assistant.panel"?: AnyComponent<MapSlotProps>;
  /** A card at the top of the Layers panel, above the layer list (e.g. a result under review with its editor). Renders nothing when idle. */
  "layers.review"?: AnyComponent<MapSlotProps>;
  /** A section placed on the Administration Overview page, between the checks and the activity log (the customer's own operations view). */
  "admin.overview"?: AnyComponent;
  /** Extra ways to fill a region group in the Administration "Regions" page (places along a border, inside a drawn region, a brand-new place). */
  "admin.group-tools"?: AnyComponent<GroupToolsProps>;
  /** Right-hand trend analysis dock content. */
  "trend.dock"?: AnyComponent<TrendDockProps>;
  /** Extra overlay section rendered inside the Basemap picker below OpenStreetMap & Esri. */
  "basemap.extras"?: AnyComponent<{ onClose?: () => void }>;
}

export type SlotName = keyof CustomerSlots;

export interface AdminPageRoute {
  id: string;
  /** Sidebar label. */
  label: string;
  /** Optional group heading in the sidebar. */
  group?: string;
  icon?: ComponentType<{ className?: string }>;
  /** Permission required to see the page (hidden otherwise). */
  permission?: string;
  component: AnyComponent;
  /** Which sidebar item the page lives under (shown as a tab inside it): overview, people, places, monitoring, review, account. A page with no section is an item of its own. */
  section?: string;
  /** Optional order within a section. Customer modules use this to keep related workflows predictable. */
  navOrder?: number;
  /** The page fills the whole area right of the menu (a map, say): no padding, no centred column. */
  fullBleed?: boolean;
  /** Use the whole width of the page area instead of the centred reading column (dense tables, maps, dashboards). */
  wide?: boolean;
  /** Workspace the page belongs to (see `CustomerUiManifest.workspaces`); no value = the default workspace. */
  workspace?: string;
}

/** A second working area inside the same app and login (for example night light next to satellite imagery): its own rail, trend dock, base map, administration pages and alerts. */
export interface WorkspaceDef {
  label: string;
  /** Permission needed to enter it (the toggle does not offer it otherwise). */
  permission?: string;
  /** Rail panels of this workspace (replace the customer's default `railPanels`). */
  railPanels?: RailPanel[];
  /** The trend dock of this workspace (replaces the `trend.dock` slot). */
  trendDock?: AnyComponent<TrendDockProps>;
  /** Base map style URL set on entering (the previous one is restored on leaving), for example "geoint://osm-dark". */
  basemap?: string;
  /** Plugin ids switched off while in this workspace (and back on after), for example the mosaic timeline. */
  hidePlugins?: string[];
  /** Alert kinds the bell and the alert list show here (the list's kind filter is locked to them). */
  alertKinds?: string[];
  /** Runs when the person enters the workspace (and on a page load inside it): the place to put its own layers on the map. */
  onEnter?: (info?: { returning?: boolean }) => void;
  /** Runs when they leave it: remove what `onEnter` added. */
  onExit?: () => void;
  /** The order of the left rail: panel ids, plus `layers` (the Layers panel) and `trend-analysis`. Listed ones come first in this order. */
  railOrder?: string[];
  /** Entries of the Processing menu in this workspace (replace the default workspace's). */
  processingMenu?: WorkspaceMenuItem[];
  /** Entries of the Tools menu in this workspace (replace the default workspace's). */
  toolsMenu?: WorkspaceMenuItem[];
  /** The assistant panel of this workspace (replaces the `assistant.panel` slot). */
  assistantPanel?: AnyComponent;
  /** What "Regions" means for a person in this workspace (the Regions tab of the user dialog): the workspace's own regions, not the satellite-imagery places. */
  userRegionsEditor?: AnyComponent<{ userId: string; onSaved: () => void }>;
  /** The permission that allows editing a person's regions here (default: `geoint.admin.regions`). */
  userRegionsPermission?: string;
}

export interface WorkspaceMenuItem {
  id: string;
  label: string;
  icon?: ComponentType<{ className?: string }>;
  /** Permission needed to see the entry. */
  permission?: string;
  onSelect: () => void;
}

export interface LoginScreenProps {
  /** Title shown above the form (the customer's app name). */
  appName: string;
  logoUrl?: string | null;
  /** The access flow UI (form, reset...) — render it inside your layout. */
  children: ReactNode;
  /** Optional header text for pages that are not a sign-in form (e.g. the production notice). Defaults to the sign-in wording. */
  eyebrow?: string;
  title?: string;
  subtitle?: string;
}

export interface CustomerUiManifest {
  id: string;
  version: string;
  /** Where the customer's server routes live (for example "/fortress"). The monitoring tools call their routes under it; there is no default, so a customer that enables a tool sets it. */
  apiPrefix?: string;
  /** The core monitoring tools this customer switches on (see features/monitoring/features.ts); Tools lists Measure and Processing -> Change detection lists the change-detection types, to people who hold their permissions. */
  features?: MonitoringFeature[];
  /** What the customer supplies to those features (for example `openReview`, which lets the scan history open a result). */
  featureHooks?: MonitoringFeatureHooks;
  /** Plugins registered with the shell's PluginManager only when this customer is active (e.g. the mosaic timeline). */
  plugins?: GeoIntPlugin[];
  slots?: CustomerSlots;
  /** Plugin ids that must start active on a fresh boot (e.g. the mosaic timeline). */
  defaultActivePlugins?: string[];
  /** One-time startup work after the manifest becomes active (side-effect imports, registrations). */
  onActivate?: () => Promise<unknown> | void;
  /** Workspace-only integrations, loaded after the access flow hands over to the map. */
  loadWorkspace?: () => Promise<{ plugins?: GeoIntPlugin[]; defaultActivePlugins?: string[] } | void>;
  /** Generic GIS chrome this customer does not want. Each defaults to shown; `false` removes it. */
  chrome?: {
    /** The Project / Edit / View / Add Data / Processing / Controls / Plugins menu bar and the quick-action icon row. */
    gisMenus?: boolean;
    /** `"osm-esri"`: the basemap picker offers only the deployment's own OSM server and Esri imagery. */
    basemaps?: "osm-esri";
    /** Built-in Administration pages the customer does not need (page ids, e.g. `service-accounts`). */
    hideAdminPages?: string[];
    /** The Style and Browser side panels (Layers and the customer's own panels, e.g. the mosaic timeline, stay). */
    sidePanels?: boolean;
    /** The bottom status bar (diagnostics, bbox, pitch, zoom, coordinates). */
    statusBar?: boolean;
    /** Built-in controls shown around the map. Customers can keep a compact control set while retaining attribution. */
    mapControls?: Partial<Record<BuiltInMapControl, boolean>>;
    /** `"customer-only"`: Settings opens straight to the customer's own section (no generic GIS sections or menu). `"hidden"`: no Settings button at all (the customer keeps its settings in its own console). */
    settings?: "customer-only" | "hidden";
  };
  /** Extra basemap presets appended to the OpenStreetMap & Esri picker grid. */
  extraBasemaps?: ReadonlyArray<{ id: string; name: string; styleUrl: string }>;
  /** Panels the customer adds to the left rail (shown to users who hold the panel's permission). */
  railPanels?: RailPanel[];
  /** Extra pages next to the Admin Kit's own. A page with a `workspace` shows only in that workspace; one without shows in the default workspace. */
  adminPages?: AdminPageRoute[];
  /** Other working areas inside this app (the default one is the manifest's own fields). */
  workspaces?: Record<string, WorkspaceDef>;
  /** Name of the default workspace in the toggle (defaults to "Satellite imagery"). */
  workspaceLabel?: string;
  /** Optional skin for the login screen (layout/branding only; the auth logic is GeoInt's). */
  LoginScreen?: ComponentType<LoginScreenProps>;
}
