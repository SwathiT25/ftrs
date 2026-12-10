import { useAppStore } from "@geoint/core";
import type { MapController } from "@geoint/map";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@geoint/ui";
import { Database } from "lucide-react";
import { useCallback, useMemo, useState, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import { AddDataShellProvider } from "./add-data/context";
import { KIND_I18N_KEY } from "./add-data/constants";
import { ArcGISSource } from "./add-data/sources/ArcGISSource";
import { CadSource } from "./add-data/sources/CadSource";
import { DeckVizSource } from "./add-data/sources/DeckVizSource";
import { DelimitedTextSource } from "./add-data/sources/DelimitedTextSource";
import { DuckDbIngestSource } from "./add-data/sources/DuckDbIngestSource";
import { GeoRssSource } from "./add-data/sources/GeoRssSource";
import { GpxSource } from "./add-data/sources/GpxSource";
import { ImagerySourcesSource } from "./add-data/sources/ImagerySourcesSource";
import { OgcFeaturesSource } from "./add-data/sources/OgcFeaturesSource";
import { OgcVectorTilesSource } from "./add-data/sources/OgcVectorTilesSource";
import { PhotosSource } from "./add-data/sources/PhotosSource";
import { QuickAddSource } from "./add-data/sources/QuickAddSource";
import { VideoSource } from "./add-data/sources/VideoSource";
import { WfsSource } from "./add-data/sources/WfsSource";
import { WmsSource } from "./add-data/sources/WmsSource";
import { WmtsSource } from "./add-data/sources/WmtsSource";
import { XyzSource } from "./add-data/sources/XyzSource";
import type { AddDataKind } from "./add-data/types";

export type { AddDataKind } from "./add-data/types";

interface AddDataDialogProps {
  kind: AddDataKind | null;
  mapControllerRef: RefObject<MapController | null>;
  onOpenChange: (open: boolean) => void;
  /**
   * Deck.gl Layer kind to pre-select when the dialog opens as `deckgl-viz`
   * (e.g. a "3D model" menu entry opens it on the scenegraph layer type).
   */
  initialDeckVizKind?: string;
  /** Files supplied by a drag/drop inspection request. */
  initialFiles?: File[];
}

/**
 * Renders the active data-source subcomponent for the given kind. Each source
 * is self-contained: it owns its own form state and submit logic and reads the
 * shared services from the dialog shell via context.
 */
function renderSource(
  kind: AddDataKind,
  initialDeckVizKind: string | undefined,
  initialFiles: File[] | undefined,
) {
  switch (kind) {
    case "xyz":
      return <XyzSource />;
    case "wms":
      return <WmsSource />;
    case "wfs":
      return <WfsSource />;
    case "wmts":
      return <WmtsSource />;
    case "ogc-features":
      return <OgcFeaturesSource />;
    case "ogc-vector-tiles":
      return <OgcVectorTilesSource />;
    case "gpx":
      return <GpxSource />;
    case "georss":
      return <GeoRssSource />;
    case "delimited-text":
      return <DelimitedTextSource />;
    case "cad":
      return <CadSource />;
    case "photos":
      return <PhotosSource />;
    case "arcgis":
      return <ArcGISSource />;
    case "duckdb-ingest":
      return <DuckDbIngestSource />;
    case "video":
      return <VideoSource />;
    case "deckgl-viz":
      return <DeckVizSource initialDeckVizKind={initialDeckVizKind} />;
    case "quick-add":
      return <QuickAddSource initialFiles={initialFiles} />;
    case "imagery-sources":
      return <ImagerySourcesSource />;
    default:
      return null;
  }
}

/**
 * Shell for the Add Data dialog. Owns the cross-cutting state (submit-in-progress)
 * and exposes shared services to the per-source subcomponents through context.
 */
export function AddDataDialog({
  kind,
  mapControllerRef,
  onOpenChange,
  initialDeckVizKind,
  initialFiles,
}: AddDataDialogProps) {
  const { t } = useTranslation();
  const open = kind !== null;
  const addLayer = useAppStore((s) => s.addLayer);
  const existingLayers = useAppStore((s) => s.layers);
  const [isSubmitting, setIsSubmitting] = useState(false);

  const title = kind ? t(`addData.kind.${KIND_I18N_KEY[kind]}.label`) : t("addData.title");
  const description = kind ? t(`addData.kind.${KIND_I18N_KEY[kind]}.description`) : "";

  const closeDialog = useCallback(() => {
    onOpenChange(false);
  }, [onOpenChange]);

  const handleOpenChange = (next: boolean) => {
    if (!next && isSubmitting) return;
    onOpenChange(next);
  };

  // Memoized so context consumers (the source forms) only re-render when shell
  // state actually changes, not on every shell render. Effective because
  // `closeDialog` is stable across renders (see its hook).
  const contextValue = useMemo(
    () => ({
      mapControllerRef,
      addLayer,
      existingLayers,
      isSubmitting,
      setIsSubmitting,
      closeDialog,
    }),
    [mapControllerRef, addLayer, existingLayers, isSubmitting, closeDialog],
  );

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Database className="h-4 w-4" />
            {title}
          </DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>

        {kind ? (
          <AddDataShellProvider value={contextValue}>
            {renderSource(kind, initialDeckVizKind, initialFiles)}
          </AddDataShellProvider>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
