import { BASEMAP_SELECTOR_EVENT } from "@geoint/map";
import { useEffect, useState } from "react";
import { BasemapPickerDialog } from "../panels/BasemapPickerDialog";

/**
 * Opens the basemap picker dialog when the on-map basemap-selector button is
 * clicked (see BasemapSelectorControl in @geoint/map, which replaced the
 * on-map layer-list control). The control lives outside React, so it signals
 * through {@link BASEMAP_SELECTOR_EVENT} rather than a callback -- same
 * pattern as TerrainSettingsDialog/TERRAIN_SETTINGS_EVENT.
 *
 * Mounted once at the shell level (always available) rather than inside the
 * sidebar Layer panel's own basemap picker instance, since the Layer panel
 * can be collapsed/hidden -- exactly when a quick on-map basemap switch is
 * most useful.
 */
export function BasemapSelectorListener() {
  const [open, setOpen] = useState(false);

  useEffect(() => {
    const handleOpen = () => setOpen(true);
    window.addEventListener(BASEMAP_SELECTOR_EVENT, handleOpen);
    return () => window.removeEventListener(BASEMAP_SELECTOR_EVENT, handleOpen);
  }, []);

  return <BasemapPickerDialog open={open} onOpenChange={setOpen} />;
}
