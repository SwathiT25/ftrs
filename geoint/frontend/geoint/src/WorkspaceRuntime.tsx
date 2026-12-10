import { useAppStore } from "@geoint/core";
import { useEffect } from "react";
import { DesktopShell } from "./components/layout/DesktopShell";
import { OnboardingDialog } from "./components/layout/OnboardingDialog";
import { useDesktopSettingsPersistence } from "./hooks/useDesktopSettings";
import { useLayoutOptions } from "./hooks/useLayoutOptions";
import { useProjectUrlLoader } from "./hooks/useProjectUrlLoader";
import { useBeforeUnloadGuard } from "./hooks/useBeforeUnloadGuard";
import { useRecentProjectsPersistence } from "./hooks/useRecentProjectsPersistence";
import { useStyleLibraryPersistence } from "./hooks/useStyleLibraryPersistence";
import { useTemplateLibraryPersistence } from "./hooks/useTemplateLibraryPersistence";
import { useRuntimeEnvironmentVariables } from "./hooks/useRuntimeEnvironmentVariables";
import { useThemeMode } from "./hooks/useThemeMode";
import { useThemeScheme } from "./hooks/useThemeScheme";
import { useUiProfileBootstrap } from "./hooks/useUiProfileBootstrap";
import { useUndoRedoShortcuts } from "./hooks/useUndoRedoShortcuts";
import { useWhiteboxToolUrl } from "./hooks/useWhiteboxToolUrl";
import { activateActiveCustomer } from "./modules/loader";
import { setStaleChunkUnsavedChangesReader } from "./lib/stale-chunk-reload";
import "./workspace-styles";
import { getWorkspaceMode, DEFAULT_WORKSPACE } from "./lib/workspace-mode";

// Coming back into a non-default workspace (a reload, or back from Administration): start the map on that workspace's own base map, so the satellite map is never drawn first.
// DesktopShell records the base map a workspace asked for when it enters; this runs before the first render.
try {
  const mode = getWorkspaceMode();
  const url = mode === DEFAULT_WORKSPACE ? null : window.localStorage.getItem(`geoint.workspace.basemap.${mode}`);
  if (url) useAppStore.setState({ basemapStyleUrl: url });
} catch { /* private window: the shell switches the base map once it is up */ }

/** Runtime for the authenticated map workspace. It is separate so the map never blocks auth/admin startup. */
export default function WorkspaceRuntime() {
  const layoutOptions = useLayoutOptions();
  const { themeMode, toggleThemeMode } = useThemeMode();
  const projectUrlLoadState = useProjectUrlLoader();
  const { showOnboarding, dismissOnboarding } = useUiProfileBootstrap();

  useDesktopSettingsPersistence();
  useThemeScheme();
  useRecentProjectsPersistence();
  useStyleLibraryPersistence();
  useTemplateLibraryPersistence();
  useRuntimeEnvironmentVariables();
  useUndoRedoShortcuts();
  useBeforeUnloadGuard();
  useWhiteboxToolUrl();
  useEffect(() => {
    void activateActiveCustomer()
      .catch((error: unknown) => console.error("[GeoInt] Could not activate customer workspace", error));
  }, []);
  useEffect(() => {
    setStaleChunkUnsavedChangesReader(() => useAppStore.getState().isDirty);
    return () => setStaleChunkUnsavedChangesReader(() => false);
  }, []);

  return (
    <>
      <DesktopShell
        layoutOptions={layoutOptions}
        projectUrlLoadState={projectUrlLoadState}
        themeMode={themeMode}
        onToggleThemeMode={toggleThemeMode}
      />
      <OnboardingDialog open={showOnboarding} onClose={dismissOnboarding} />
    </>
  );
}
