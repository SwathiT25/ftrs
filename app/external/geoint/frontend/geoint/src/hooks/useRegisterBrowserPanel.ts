import { collapseRightPanel, openRightPanel, registerRightPanel } from "@geoint/plugins";
import { useEffect } from "react";
import i18n from "../i18n";
import { getActiveCustomer } from "../modules/registry";
import { useDesktopSettingsStore } from "./useDesktopSettings";

/** Stable id of the Browser (Data Source Manager) right panel. */
export const BROWSER_PANEL_ID = "browser";

/**
 * Registers the Browser panel as a first-class dockable right panel, so it gets
 * the same movable/dockable chrome as plugin panels: the shell renders its
 * header, the move-left/right, merge/detach, collapse, and close controls, and
 * the left/right dock rail. It defaults to the shared **Layers** rail
 * (`replace-layers`); the user detaches and moves it from the header controls.
 * Open it with `openRightPanel(BROWSER_PANEL_ID)`.
 *
 * The panel body is a React component that needs the app's context (i18n, store,
 * the map controller ref), so it is not rendered through the imperative
 * `render(container)`. Instead DesktopShell portals `<BrowserPanel>` into a
 * dedicated content host (separate from the shared plugin host, so the plugin
 * host's imperative `replaceChildren` never wipes the portal's DOM) that the
 * dock slots adopt while this panel is active. `render` therefore only leaves
 * the host empty for that portal. Registered once for the shell's life.
 *
 * The panel is **on by default but collapsed** onto the shared Layers rail: on
 * mount it is opened and immediately collapsed, so it shows as a rail entry
 * beside Layers rather than covering the map. The user expands it from that
 * rail (or toggles it off in Settings → Layout). It reopens collapsed on the
 * next load, matching the "on by default" behavior of the Layout toggle.
 *
 * `layout.browserPanelVisible` (SettingsDialog's Browser toggle, or an admin
 * profile's `layout.browserPanelVisible` under GEOINT_UI_PROFILE=locked -- see
 * admin-profile.ts) gates registration itself, not just the auto-open: a
 * merely *closed* panel still lists on the shared Layers rail as an icon the
 * user can reopen (see right-panel-registry.ts's listRightPanels -- the rail
 * shows every registered panel, active or not), so hiding it for real means
 * not registering it at all. Read reactively (not a one-off `.getState()`)
 * because an admin profile patches the store asynchronously, after this
 * effect's first run -- the dependency re-runs the effect, tearing the
 * registration down the moment the flag flips to false.
 */
export function useRegisterBrowserPanel(): void {
  const browserPanelVisible = useDesktopSettingsStore(
    (state) => state.desktopSettings.layout.browserPanelVisible,
  );

  useEffect(() => {
    if (!browserPanelVisible || getActiveCustomer()?.chrome?.sidePanels === false) return undefined;
    // i18n.t (not the useTranslation hook) so registration carries no
    // render-time dependency; the body still localizes live via useTranslation.
    const dispose = registerRightPanel({
      id: BROWSER_PANEL_ID,
      title: () => i18n.t("browser.title"),
      dock: "replace-layers",
      render: () => {},
    });
    // Docked collapsed to the Layers rail (open then collapse), so it is
    // present without burying the map on first load.
    openRightPanel(BROWSER_PANEL_ID);
    collapseRightPanel(BROWSER_PANEL_ID);
    return dispose;
  }, [browserPanelVisible]);
}
