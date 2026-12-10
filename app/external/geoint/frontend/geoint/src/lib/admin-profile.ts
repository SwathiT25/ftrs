// Admin UI-profile config file (issue #500).
//
// Administrators can pre-configure (and optionally lock) the UI profile for a
// deployment by providing an `admin-profile.json` file, served from the app
// root (e.g. nginx docroot). A 404 means no admin profile is configured, and
// the app falls back to the built-in defaults.
// See `docs/ui-profiles.md`.

import {
  EXPERIENCE_LEVELS,
  type DesktopLayoutSettings,
  type ExperienceLevel,
  type UiProfileSettings,
} from "../hooks/useDesktopSettings";
import { OPTIONAL_RESOURCE_HEADER } from "./diagnostics";
import { normalizeStringList } from "./string-lists";
import { mergeSessionProfile } from "./session-profile-merge";
import { presetHiddenSets } from "./ui-profile";

/** The subset of layout an admin file can pre-set -- the Layers/Style/Browser
 * panel toggles, the quick-action icon toolbar row, and the Settings entry
 * point itself. See docker/frontend-entrypoint.sh's GEOINT_UI_PROFILE=locked
 * output for the deploy-mode use of this. */
interface AdminProfileLayout {
  layerPanelVisible?: boolean;
  stylePanelVisible?: boolean;
  browserPanelVisible?: boolean;
  quickToolbarVisible?: boolean;
  settingsVisible?: boolean;
  fortressVisible?: boolean;
}

const ADMIN_PROFILE_LAYOUT_KEYS: readonly (keyof AdminProfileLayout)[] = [
  "layerPanelVisible",
  "stylePanelVisible",
  "browserPanelVisible",
  "quickToolbarVisible",
  "settingsVisible",
  "fortressVisible",
];

/** The raw shape an admin may author in `admin-profile.json`. */
export interface AdminProfileFile {
  /** Whether profile filtering is active. Defaults to true for an admin file. */
  enabled?: boolean;
  /** An experience-level preset to seed the hidden lists from. */
  level?: ExperienceLevel;
  /** Explicit hidden ids (override the preset when present). */
  hiddenDataSources?: string[];
  hiddenPlugins?: string[];
  hiddenMenus?: string[];
  hiddenMenuItems?: string[];
  /** When true, the user cannot change the profile from Settings. */
  lock?: boolean;
  /** Layers/Style/Browser panel visibility on startup. */
  layout?: AdminProfileLayout;
}

export interface AdminProfilePatch {
  uiProfile: Partial<UiProfileSettings>;
  layout: Partial<DesktopLayoutSettings>;
}

/**
 * Resolve the admin profile into the parts of {@link UiProfileSettings} and
 * {@link DesktopLayoutSettings} it controls, or null when no (valid) admin
 * file is present.
 *
 * @param pluginIds - Registered plugin ids, used to expand a `level` preset.
 * @returns A patch to merge into the stored settings, or null.
 */
export async function loadAdminProfile(
  pluginIds: readonly string[],
): Promise<AdminProfilePatch | null> {
  const file = await readAdminProfileFile();
  if (!file) return null;
  return resolveAdminProfile(file, pluginIds);
}

/**
 * A per-session profile supplied by a customer module's access gate (its `ui` block). When set it REPLACES the global
 * `admin-profile.json`: the profile then follows the signed-in user's persona instead of the whole deployment.
 */
let sessionAdminProfile: AdminProfileFile | null = null;

export function setSessionAdminProfile(file: AdminProfileFile | null): void {
  sessionAdminProfile = file;
}

async function readAdminProfileFile(): Promise<AdminProfileFile | null> {
  // A signed-in person's own profile (from the server) is refined by the deployment's locked profile file when one is shipped (see session-profile-merge.ts).
  if (sessionAdminProfile) return mergeSessionProfile(sessionAdminProfile, await readDeployedProfileFile());
  return readDeployedProfileFile();
}

async function readDeployedProfileFile(): Promise<AdminProfileFile | null> {
  try {
    // The admin file is optional; a 404 here is the normal "no admin profile"
    // case, so flag the request benign to keep it out of the error diagnostics.
    const response = await fetch(`${import.meta.env.BASE_URL}admin-profile.json`, {
      headers: { [OPTIONAL_RESOURCE_HEADER]: "1" },
    });
    if (!response.ok) return null;
    return parseAdminProfile(await response.text());
  } catch {
    return null;
  }
}

function parseAdminProfile(contents: string | null): AdminProfileFile | null {
  if (!contents) return null;
  try {
    const parsed = JSON.parse(contents) as unknown;
    if (!parsed || typeof parsed !== "object") return null;
    return parsed as AdminProfileFile;
  } catch {
    return null;
  }
}

/** Validate and normalize a raw admin file into a settings patch. */
export function resolveAdminProfile(
  file: AdminProfileFile,
  pluginIds: readonly string[],
): AdminProfilePatch {
  const level =
    typeof file.level === "string" && EXPERIENCE_LEVELS.includes(file.level as ExperienceLevel)
      ? (file.level as ExperienceLevel)
      : null;

  // A level seeds the hidden lists; explicit lists override per dimension.
  const preset = level ? presetHiddenSets(level, pluginIds) : null;
  const resolveList = (
    explicit: string[] | undefined,
    fromPreset: string[] | undefined,
  ): string[] => (Array.isArray(explicit) ? normalizeStringList(explicit) : (fromPreset ?? []));

  const layout: Partial<DesktopLayoutSettings> = {};
  for (const key of ADMIN_PROFILE_LAYOUT_KEYS) {
    const value = file.layout?.[key];
    if (typeof value === "boolean") layout[key] = value;
  }

  return {
    uiProfile: {
      // An admin file enables filtering unless it explicitly opts out.
      enabled: typeof file.enabled === "boolean" ? file.enabled : true,
      level,
      locked: file.lock === true,
      // An admin-managed profile should not also prompt the onboarding wizard.
      onboarded: true,
      hiddenDataSources: resolveList(file.hiddenDataSources, preset?.hiddenDataSources),
      hiddenPlugins: resolveList(file.hiddenPlugins, preset?.hiddenPlugins),
      hiddenMenus: resolveList(file.hiddenMenus, preset?.hiddenMenus),
      hiddenMenuItems: resolveList(file.hiddenMenuItems, preset?.hiddenMenuItems),
    },
    layout,
  };
}
