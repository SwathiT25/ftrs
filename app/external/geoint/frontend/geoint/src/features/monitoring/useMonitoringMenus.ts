import type { MapController } from "@geoint/map";
import { openMeasurePanel } from "@geoint/plugins";
import { useMemo, type ReactNode, type RefObject } from "react";
import { useOptionalSession } from "../../access/SessionContext";
import { createAppAPI } from "../../hooks/usePlugins";
import { useActiveCustomer } from "../../modules/registry";
import { BOTH_MENUS_SHOWN, menuEntries, toolMenu, type MenuPlacement, type ToolId, type ToolMenu } from "./features";
import { useMonitoringTools, type DialogTool } from "./useMonitoringTools";

const DIALOG_TOOL: Partial<Record<ToolId, DialogTool>> = { "cd-polygon": "cd-polygon", "cd-geojson": "cd-geojson", "cd-pictures": "cd-pictures", "cd-history": "cd-history" };

/** One item to put into a shell menu (the Processing or Add data menu). */
export interface MenuItemSpec { id: ToolId; label: string; hint: string; disabled: boolean; onSelect: () => void }

/** What the shell's menu bar needs from the monitoring features: the Tools dropdown, the items for the Processing menu's Change detection submenu, and the dialogs (mounted once). The shell calls this ONCE, so
 *  a dialog or the on-map drawing exists a single time wherever the choice was made. Each list holds only the features the active customer enabled that the person may use. */
export function useMonitoringMenus(mapControllerRef: RefObject<MapController | null>, mapReadyGeneration: number, placed: MenuPlacement = BOTH_MENUS_SHOWN): {
  tools: ToolMenu | null; processing: MenuItemSpec[]; choose: (id: ToolId) => void; ready: boolean; dialogs: ReactNode;
} {
  const customer = useActiveCustomer();
  const session = useOptionalSession();
  const app = useMemo(() => createAppAPI(mapControllerRef), [mapControllerRef]);
  const { openTool, dialogs, ready } = useMonitoringTools(mapControllerRef, mapReadyGeneration);
  const can = session ? session.can : null;
  const features = customer?.features;

  const choose = (id: ToolId) => {
    if (id === "measure-distance") openMeasurePanel(app, "distance");
    else if (id === "measure-area") openMeasurePanel(app, "area");
    else { const dialog = DIALOG_TOOL[id]; if (dialog) openTool(dialog); }
  };
  const processing: MenuItemSpec[] = !customer || !placed.processing ? [] : menuEntries("processing", features, can).map((e) => ({ id: e.id, label: e.label, hint: e.hint, disabled: !ready, onSelect: () => choose(e.id) }));
  return { tools: customer ? toolMenu(features, can, placed) : null, processing, choose, ready, dialogs };
}
