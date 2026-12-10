import {
  Button,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@geoint/ui";
import {
  Boxes,
  Cloud,
  Database,
  FolderOpen,
  Globe2,
  Satellite,
  type LucideIcon,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import type { AddDataKind } from "../AddDataDialog";
import { useDesktopSettingsStore } from "../../../hooks/useDesktopSettings";
import {
  DATA_SOURCE_CATALOG,
  DATA_SOURCE_SECTION_LABEL_KEYS,
  DATA_SOURCE_SECTION_ORDER,
  isDataSourceVisible,
} from "../../../lib/ui-profile";
import type { DataSourceSection } from "../../../lib/ui-profile";
import type { AddLayerHandlers, ToolbarChrome } from "./constants";

interface AddDataMenuProps {
  chrome: ToolbarChrome;
  addLayer: AddLayerHandlers;
  osmPbfBusy: boolean;
  onSetAddDataKind: (kind: AddDataKind) => void;
  onAddGltfModel: () => void;
  onOpenOsmPbfDialog: () => void;
}

interface AddDataItem {
  onSelect: () => void;
  disabled?: boolean;
}

/** Order of the two actions inside the "DuckDB" submenu (Databases section) --
 * "Add Data" first, "Ingest Data" second. */
const DUCKDB_SUBMENU_ORDER = ["duckdb", "duckdb-ingest"] as const;

const SECTION_ICONS: Record<DataSourceSection, LucideIcon> = {
  files: FolderOpen,
  webServices: Globe2,
  cloud: Cloud,
  threeD: Boxes,
  databases: Database,
};

/** The Add Data menu: files, web services, cloud formats, 3D layers, databases. */
export function AddDataMenu({
  chrome,
  addLayer,
  osmPbfBusy,
  onSetAddDataKind,
  onAddGltfModel,
  onOpenOsmPbfDialog,
}: AddDataMenuProps) {
  const { t } = useTranslation();
  const uiProfile = useDesktopSettingsStore((state) => state.desktopSettings.uiProfile);

  // Map each catalog id to its dispatch. Kept here (not in the catalog) so the
  // handlers stay in scope; the catalog only owns ids, sections, and tiers.
  const handlers: Record<string, AddDataItem> = {
    vector: { onSelect: addLayer.vector },
    raster: { onSelect: addLayer.raster },
    "delimited-text": { onSelect: () => onSetAddDataKind("delimited-text") },
    cad: { onSelect: () => onSetAddDataKind("cad") },
    photos: { onSelect: () => onSetAddDataKind("photos") },
    gpx: { onSelect: () => onSetAddDataKind("gpx") },
    "osm-pbf": { onSelect: onOpenOsmPbfDialog, disabled: osmPbfBusy },
    "quick-add": { onSelect: () => onSetAddDataKind("quick-add") },
    xyz: { onSelect: () => onSetAddDataKind("xyz") },
    wms: { onSelect: () => onSetAddDataKind("wms") },
    wfs: { onSelect: () => onSetAddDataKind("wfs") },
    wmts: { onSelect: () => onSetAddDataKind("wmts") },
    "ogc-features": { onSelect: () => onSetAddDataKind("ogc-features") },
    "ogc-vector-tiles": {
      onSelect: () => onSetAddDataKind("ogc-vector-tiles"),
    },
    arcgis: { onSelect: () => onSetAddDataKind("arcgis") },
    georss: { onSelect: () => onSetAddDataKind("georss") },
    stac: { onSelect: addLayer.stac },
    video: { onSelect: () => onSetAddDataKind("video") },
    "deckgl-viz": { onSelect: () => onSetAddDataKind("deckgl-viz") },
    // GeoParquet loads through the same vector file picker as "vector"; keep
    // both pointing at addLayer.vector if that handler ever changes.
    geoparquet: { onSelect: addLayer.vector },
    flatgeobuf: { onSelect: addLayer.flatGeobuf },
    pmtiles: { onSelect: addLayer.pmtiles },
    zarr: { onSelect: addLayer.zarr },
    netcdf: { onSelect: addLayer.netcdf },
    lidar: { onSelect: addLayer.lidar },
    splatting: { onSelect: addLayer.splatting },
    "3d-tiles": { onSelect: addLayer.threeDTiles },
    "gltf-model": { onSelect: onAddGltfModel },
    duckdb: { onSelect: addLayer.duckdb },
    "duckdb-ingest": { onSelect: () => onSetAddDataKind("duckdb-ingest") },
    "imagery-sources": { onSelect: () => onSetAddDataKind("imagery-sources") },
  };

  // Each rendered section is the catalog entries it owns, filtered by the UI
  // profile. Sections with no visible items are dropped along with their
  // header/separator.
  const sections = DATA_SOURCE_SECTION_ORDER.map((section) => ({
    section,
    entries: DATA_SOURCE_CATALOG.filter(
      (entry) => entry.section === section && isDataSourceVisible(uiProfile, entry.id),
    ),
  })).filter((group) => group.entries.length > 0);

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          className={chrome.buttonClass}
          variant="ghost"
          size={chrome.buttonSize}
          aria-label={t("toolbar.menu.addData")}
        >
          <Database className={chrome.iconClassName} />
          {chrome.renderLabel(t("toolbar.menu.addData"))}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-64">
        <DropdownMenuLabel>{t("toolbar.menu.addData")}</DropdownMenuLabel>
        <DropdownMenuSeparator />
        {isDataSourceVisible(uiProfile, "imagery-sources") && (
          <>
            <DropdownMenuItem
              className="gap-2"
              onSelect={handlers["imagery-sources"].onSelect}
            >
              <Satellite className="h-3.5 w-3.5" />
              {t("toolbar.item.imagerySources")}
            </DropdownMenuItem>
            <DropdownMenuSeparator />
          </>
        )}
        {sections.map((group) => {
          const SectionIcon = SECTION_ICONS[group.section];
          return (
            <DropdownMenuSub key={group.section}>
              <DropdownMenuSubTrigger className="gap-2">
                <SectionIcon className="h-3.5 w-3.5" />
                {t(DATA_SOURCE_SECTION_LABEL_KEYS[group.section])}
              </DropdownMenuSubTrigger>
              <DropdownMenuSubContent
                sideOffset={6}
                className="max-h-[min(70vh,32rem)] w-72 overflow-y-auto"
              >
                {group.section === "databases" &&
                DUCKDB_SUBMENU_ORDER.some((id) => group.entries.some((entry) => entry.id === id)) ? (
                  <DropdownMenuSub>
                    <DropdownMenuSubTrigger>
                      <Database className="h-3.5 w-3.5" />
                      {t("toolbar.item.duckdbGroup")}
                    </DropdownMenuSubTrigger>
                    <DropdownMenuSubContent className="w-56">
                      {DUCKDB_SUBMENU_ORDER.map((id) => {
                        const entry = group.entries.find((candidate) => candidate.id === id);
                        const item = handlers[id];
                        if (!entry || !item) return null;
                        return (
                          <DropdownMenuItem key={id} disabled={item.disabled} onSelect={item.onSelect}>
                            {t(entry.labelKey)}
                          </DropdownMenuItem>
                        );
                      })}
                    </DropdownMenuSubContent>
                  </DropdownMenuSub>
                ) : null}
                {group.entries
                  .filter(
                    (entry) =>
                      group.section !== "databases" ||
                      (entry.id !== "duckdb" && entry.id !== "duckdb-ingest"),
                  )
                  .map((entry) => {
                    const item = handlers[entry.id];
                    if (!item) return null;
                    return (
                      <DropdownMenuItem key={entry.id} disabled={item.disabled} onSelect={item.onSelect}>
                        {t(entry.labelKey)}
                      </DropdownMenuItem>
                    );
                  })}
              </DropdownMenuSubContent>
            </DropdownMenuSub>
          );
        })}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
