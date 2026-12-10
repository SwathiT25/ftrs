import type { MapController } from "@geoint/map";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@geoint/ui";
import { endActiveMapTool, hasActiveMapTool } from "@geoint/plugins";
import type maplibregl from "maplibre-gl";
import {
  BookOpen,
  Braces,
  Crosshair,
  Earth,
  MapIcon,
  MapPin,
  ZoomIn,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { copyTextToClipboard } from "../../lib/clipboard";
import { googleEarthUrl, googleMapsUrl } from "../../lib/external-map-links";
import { openExternalLink } from "../../lib/open-external";

interface ContextMenuState {
  /** Monotonic id so each right-click remounts the menu at the new anchor. */
  id: number;
  /** Clicked longitude/latitude in degrees. */
  lng: number;
  lat: number;
  /** Cursor position in viewport pixels, used to anchor the popup. */
  x: number;
  y: number;
}

/** Decimal places used when formatting and copying coordinates. */
const COORD_PRECISION = 6;

/** Format a clicked point as "lat, lng" to mirror the Google Maps convention. */
function formatCoords(lat: number, lng: number): string {
  return `${lat.toFixed(COORD_PRECISION)}, ${lng.toFixed(COORD_PRECISION)}`;
}

/**
 * Renders the map's right-click context menu (issue #829).
 *
 * Listening to MapLibre's own `contextmenu` event (rather than a raw DOM
 * handler) yields the clicked geographic coordinate directly. The top item
 * shows that coordinate and copies ONLY that coordinate to the clipboard on
 * click, Google-Maps style (with a brief "Copied to clipboard" confirmation);
 * below it sits a curated set of quick actions that operate on the clicked
 * point (copy GeoJSON, recenter, zoom in, open in Google Maps/Earth).
 *
 * The menu is positioned with an invisible zero-size trigger pinned at the
 * cursor: Radix anchors its content to that trigger. The whole menu is keyed by
 * a monotonic id so each new right-click remounts it at the fresh anchor instead
 * of leaving the popup stuck at the previous location.
 *
 * @param mapControllerRef - Ref to the live primary map controller.
 * @param mapReadyGeneration - Bumped when the controller (re)initialises, so the
 *   `contextmenu` listener re-attaches once the map is ready.
 */
export function MapContextMenu({
  mapControllerRef,
  mapReadyGeneration,
  onExplorePlace,
}: {
  mapControllerRef: RefObject<MapController | null>;
  mapReadyGeneration: number;
  /** Open a Wikipedia knowledge card for the clicked coordinate. */
  onExplorePlace?: (lat: number, lng: number) => void;
}) {
  const { t } = useTranslation();
  // `menu` keeps the last anchor/coordinate even while closing, so the exit
  // animation plays from the right spot; `open` drives visibility separately.
  const [menu, setMenu] = useState<ContextMenuState | null>(null);
  const [open, setOpen] = useState(false);
  const seqRef = useRef(0);
  // Google-Maps-style "Copied" confirmation. Rendered outside the dropdown
  // (a portal, not a menu item) because Radix closes/unmounts the menu the
  // instant an item is selected -- any feedback shown *inside* the menu
  // would never actually be visible, copy success or not.
  const [toast, setToast] = useState<{ id: number; text: string; x: number; y: number } | null>(
    null,
  );
  const toastTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const toastSeqRef = useRef(0);

  const showToast = useCallback((text: string, x: number, y: number) => {
    if (toastTimeoutRef.current) clearTimeout(toastTimeoutRef.current);
    const id = (toastSeqRef.current += 1);
    // Clamp so the toast never clips off the right/bottom edge for a
    // right-click near the viewport border -- an estimate (toasts are short,
    // fixed-size text), not a post-render measurement, since the exact width
    // isn't known until it paints and a one-frame jump would look worse than
    // a close estimate.
    const estimatedWidth = 160;
    const clampedX = Math.min(Math.max(x, estimatedWidth / 2 + 8), window.innerWidth - estimatedWidth / 2 - 8);
    const clampedY = Math.min(y + 12, window.innerHeight - 48);
    setToast({ id, text, x: clampedX, y: clampedY });
    toastTimeoutRef.current = setTimeout(() => {
      setToast((current) => (current?.id === id ? null : current));
    }, 1600);
  }, []);

  useEffect(() => () => {
    if (toastTimeoutRef.current) clearTimeout(toastTimeoutRef.current);
  }, []);

  // While a draw/edit/annotate tool is selected, a right-click ends it: the browser's own menu and ours stay closed.
  const [toolOn, setToolOn] = useState(false);
  useEffect(() => {
    const id = window.setInterval(() => setToolOn(hasActiveMapTool()), 300);
    return () => window.clearInterval(id);
  }, []);

  useEffect(() => {
    const map = mapControllerRef.current?.getMap();
    if (!map) return;
    const container = map.getContainer();
    const endToolOnRightClick = (event: MouseEvent) => {
      if (!hasActiveMapTool()) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      if (endActiveMapTool()) {
        setToolOn(false);
        showToast(t("mapContextMenu.toolEnded", "Tool ended"), event.clientX, event.clientY);
      }
    };
    container.addEventListener("contextmenu", endToolOnRightClick, { capture: true });
    return () => container.removeEventListener("contextmenu", endToolOnRightClick, { capture: true });
  }, [mapControllerRef, mapReadyGeneration, showToast, t]);

  useEffect(() => {
    const map = mapControllerRef.current?.getMap();
    if (!map) return;

    const handleContextMenu = (event: maplibregl.MapMouseEvent) => {
      seqRef.current += 1;
      setMenu({
        id: seqRef.current,
        lng: event.lngLat.lng,
        lat: event.lngLat.lat,
        x: event.originalEvent.clientX,
        y: event.originalEvent.clientY,
      });
      setOpen(true);
    };

    map.on("contextmenu", handleContextMenu);
    return () => {
      map.off("contextmenu", handleContextMenu);
    };
  }, [mapControllerRef, mapReadyGeneration]);

  // Copies ONLY the plain "lat, lng" text -- none of the other quick actions
  // below touch the clipboard, so this is the one and only place that does.
  const copyCoords = useCallback(() => {
    if (!menu) return;
    const { x, y } = menu;
    void copyTextToClipboard(formatCoords(menu.lat, menu.lng)).then((copied) => {
      if (!copied) console.warn("Could not copy the coordinates to the clipboard.");
      showToast(
        copied
          ? t("mapContextMenu.copied", "Copied to clipboard")
          : t("mapContextMenu.copyFailed", "Could not copy"),
        x,
        y,
      );
    });
  }, [menu, showToast, t]);

  const copyGeoJson = useCallback(() => {
    if (!menu) return;
    const { x, y } = menu;
    const feature = {
      type: "Feature",
      geometry: { type: "Point", coordinates: [menu.lng, menu.lat] },
      properties: {},
    };
    void copyTextToClipboard(JSON.stringify(feature, null, 2)).then((copied) => {
      if (!copied) console.warn("Could not copy the GeoJSON to the clipboard.");
      showToast(
        copied
          ? t("mapContextMenu.copied", "Copied to clipboard")
          : t("mapContextMenu.copyFailed", "Could not copy"),
        x,
        y,
      );
    });
  }, [menu, showToast, t]);

  const centerHere = useCallback(() => {
    if (!menu) return;
    mapControllerRef.current?.flyTo({ center: [menu.lng, menu.lat] });
  }, [menu, mapControllerRef]);

  const zoomInHere = useCallback(() => {
    if (!menu) return;
    // Read the live zoom; if the map was torn down between right-click and
    // selection, omit zoom so the move still recenters instead of snapping to
    // zoom 1. MapLibre clamps the +1 to the configured maxZoom on its own.
    const currentZoom = mapControllerRef.current?.getMap()?.getZoom();
    mapControllerRef.current?.flyTo({
      center: [menu.lng, menu.lat],
      ...(currentZoom !== undefined ? { zoom: currentZoom + 1 } : {}),
    });
  }, [menu, mapControllerRef]);

  // Open a Wikipedia knowledge card for the clicked point (Google Earth-style
  // "what's here"). The consent gate lives in the shell handler.
  const explorePlace = useCallback(() => {
    if (!menu) return;
    onExplorePlace?.(menu.lat, menu.lng);
  }, [menu, onExplorePlace]);

  // Read the live zoom so the external site opens at the on-screen scale; if
  // the map was torn down between right-click and selection, fall back to a
  // city-level view rather than dropping the action.
  const viewInGoogleMaps = useCallback(() => {
    if (!menu) return;
    const zoom = mapControllerRef.current?.getMap()?.getZoom() ?? 12;
    void openExternalLink(googleMapsUrl(menu.lat, menu.lng, zoom, { marker: true }));
  }, [menu, mapControllerRef]);

  const viewInGoogleEarth = useCallback(() => {
    if (!menu) return;
    const zoom = mapControllerRef.current?.getMap()?.getZoom() ?? 12;
    void openExternalLink(googleEarthUrl(menu.lat, menu.lng, zoom));
  }, [menu, mapControllerRef]);

  return (
    <>
      {/* Keyed by the right-click id so each new right-click remounts the menu
          with a fresh anchor at the cursor. The key is tied to `menu` (not
          `open`), so a normal close leaves the key stable and Radix can play
          its exit animation; only the next right-click forces the remount that
          repositions the popup. */}
      <DropdownMenu key={menu?.id ?? "init"} open={open} onOpenChange={setOpen}>
        <DropdownMenuTrigger asChild>
          <span
            aria-hidden
            style={{
              position: "fixed",
              left: menu?.x ?? 0,
              top: menu?.y ?? 0,
              width: 0,
              height: 0,
            }}
          />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" side="bottom" className="w-64">
          <DropdownMenuItem
            onSelect={copyCoords}
            className="gap-2 font-mono text-xs"
            title={t("mapContextMenu.copyCoordinatesHint")}
          >
            <MapPin className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
            <span className="truncate">{menu ? formatCoords(menu.lat, menu.lng) : ""}</span>
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuLabel className="text-xs text-muted-foreground">
            {t("mapContextMenu.quickActions")}
          </DropdownMenuLabel>
          {onExplorePlace ? (
            <DropdownMenuItem onSelect={explorePlace} className="gap-2">
              <BookOpen className="h-4 w-4 shrink-0 text-muted-foreground" />
              {t("mapContextMenu.whatsHere")}
            </DropdownMenuItem>
          ) : null}
          <DropdownMenuItem onSelect={copyGeoJson} className="gap-2">
            <Braces className="h-4 w-4 shrink-0 text-muted-foreground" />
            {t("mapContextMenu.copyGeoJson")}
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={centerHere} className="gap-2">
            <Crosshair className="h-4 w-4 shrink-0 text-muted-foreground" />
            {t("mapContextMenu.centerHere")}
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={zoomInHere} className="gap-2">
            <ZoomIn className="h-4 w-4 shrink-0 text-muted-foreground" />
            {t("mapContextMenu.zoomInHere")}
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={viewInGoogleMaps} className="gap-2">
            <MapIcon className="h-4 w-4 shrink-0 text-muted-foreground" />
            {t("mapContextMenu.viewInGoogleMaps")}
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={viewInGoogleEarth} className="gap-2">
            <Earth className="h-4 w-4 shrink-0 text-muted-foreground" />
            {t("mapContextMenu.viewInGoogleEarth")}
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      {toolOn
        ? createPortal(
            <div
              role="status"
              className="pointer-events-none fixed left-1/2 top-3 z-[9998] -translate-x-1/2 rounded-full bg-neutral-900/90 px-3.5 py-1.5 text-xs font-medium text-white shadow-lg dark:bg-neutral-100/95 dark:text-neutral-900"
            >
              {t("mapContextMenu.toolHint", "Right-click or press Esc to finish")}
            </div>,
            document.body,
          )
        : null}
      {toast
        ? createPortal(
            <div
              key={toast.id}
              role="status"
              className="geoint-context-toast pointer-events-none fixed z-[9999] whitespace-nowrap rounded-full bg-neutral-900/95 px-3.5 py-1.5 text-xs font-medium text-white shadow-lg dark:bg-neutral-100/95 dark:text-neutral-900"
              style={{ left: toast.x, top: toast.y }}
            >
              {toast.text}
            </div>,
            document.body,
          )
        : null}
    </>
  );
}
