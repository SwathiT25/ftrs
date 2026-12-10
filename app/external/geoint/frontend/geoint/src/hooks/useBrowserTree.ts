import { useAppStore } from "@geoint/core";
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  BUILTIN_SERVICES,
  readUserServices,
  type ServiceLibraryEntry,
} from "../components/layout/add-data/service-library";
import { FAVORITES_CHANGED_EVENT, readBrowserFavorites } from "../lib/browser-favorites";
import { buildBrowserTree, type BrowserNode } from "../lib/browser-tree";

export interface BrowserTreeState {
  /** The section/category/leaf tree for the panel to render. */
  tree: BrowserNode[];
  /** Looks a saved-service entry up by id, for the applier. */
  serviceById: (id: string) => ServiceLibraryEntry | undefined;
  /** Ids of currently-favorited nodes, for the star fill state. */
  favoriteIds: Set<string>;
}

/**
 * Assembles the Browser panel's tree from live inputs: the saved-service
 * library (built-in presets + the user's localStorage entries) and the store's
 * recent-projects list.
 *
 * The saved-service library is not a reactive store, so it is read when the
 * panel mounts (the panel is conditionally rendered, so it re-mounts each time
 * it opens) and again whenever the recent-projects list changes. That is enough
 * for the MVP: a service saved from the Add Data dialog appears the next time
 * the panel is opened.
 *
 * The Databases (PostGIS) section and the desktop-only Files section are not
 * available in this web-only build: directory reading and the PostgreSQL/Martin
 * connection flow both require a native host, so neither section is passed to
 * {@link buildBrowserTree}, which hides them.
 *
 * @returns The tree plus a by-id service lookup for one-click add.
 */
export function useBrowserTree(): BrowserTreeState {
  const { t } = useTranslation();
  const recentProjects = useAppStore((s) => s.recentProjects);
  const servicesLabel = t("browser.services");
  const recentLabel = t("browser.recent");
  const databasesLabel = t("browser.databases");
  const filesLabel = t("browser.files");
  const favoritesLabel = t("browser.favorites");

  const [favoritesRevision, setFavoritesRevision] = useState(0);
  useEffect(() => {
    const bumpFavorites = () => setFavoritesRevision((n) => n + 1);
    window.addEventListener(FAVORITES_CHANGED_EVENT, bumpFavorites);
    return () => {
      window.removeEventListener(FAVORITES_CHANGED_EVENT, bumpFavorites);
    };
  }, []);

  return useMemo(() => {
    const services = [...BUILTIN_SERVICES, ...readUserServices()];
    const byId = new Map(services.map((entry) => [entry.id, entry]));
    const favorites = readBrowserFavorites();
    return {
      tree: buildBrowserTree({
        services,
        recentProjects,
        favorites,
        sectionLabels: {
          services: servicesLabel,
          recent: recentLabel,
          databases: databasesLabel,
          files: filesLabel,
          favorites: favoritesLabel,
        },
      }),
      serviceById: (id: string) => byId.get(id),
      favoriteIds: new Set(favorites.map((fav) => fav.id)),
    };
  }, [
    recentProjects,
    servicesLabel,
    recentLabel,
    databasesLabel,
    filesLabel,
    favoritesLabel,
    favoritesRevision,
  ]);
}
