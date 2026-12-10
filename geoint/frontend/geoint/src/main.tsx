import "./lib/symbol-dispose-polyfill";
import React from "react";
import { isAdminPath } from "./admin/routes";
import { installDateGuard } from "./lib/date-guard";
import ReactDOM from "react-dom/client";
import "./index.css";
import { applyThemeMode, getInitialThemeMode } from "./hooks/useThemeMode";
import "@customer/theme.css"; // the active customer's palette (stub when none)
// NOTE: the "my locations" geocoder priority (mosaic-timeline sites) is registered by the active customer module's
// onActivate() hook (see modules/loader.ts), so a GeoInt-only deployment never queries a mosaic catalog.
import { registerSW } from "virtual:pwa-register";
import { TooltipProvider } from "@geoint/ui";
import { I18nextProvider } from "react-i18next";
// Initializes i18next (resolves the UI language from the `?locale`/`?lang` query
// param, stored settings, or the browser) before React renders, so the first
// paint is already in the right language. English is bundled; other locales are
// lazily imported, so `i18nReady` resolves once the initial locale's catalog has
// loaded and init has run — the render below awaits it.
import i18n, { i18nReady } from "./i18n";
import { installDiagnosticsCapture } from "./lib/diagnostics";
import { installStaleChunkReload } from "./lib/stale-chunk-reload";
import { LoadingScreen } from "./components/LoadingScreen";

installDiagnosticsCapture();

// Safeguard browser clipboard copy/paste across the whole application.
// Prevents canvas/map/drawing plugins from capturing Ctrl+C / Cmd+C when text is
// selected or when focus is inside text fields, dialogs (e.g. Diagnostics), or buttons.
window.addEventListener(
  "keydown",
  (event) => {
    if (!event.ctrlKey && !event.metaKey) return;
    const key = event.key.toLowerCase();
    if (key !== "c" && key !== "v" && key !== "x" && key !== "a") return;

    const target = event.target as HTMLElement | null;
    const hasSelection = Boolean(window.getSelection()?.toString());
    const isUIElement = Boolean(
      target?.closest(
        "input, textarea, select, [contenteditable], [role='dialog'], [role='alertdialog'], [data-testid], button, a, p, span, h1, h2, h3, h4, [tabindex]"
      )
    );

    if (hasSelection || isUIElement) {
      // Allow browser native copy/paste behavior, stop any downstream canvas listener from calling preventDefault()
      event.stopImmediatePropagation();
    }
  },
  { capture: true },
);
// Recover from chunks orphaned by a web redeploy (stale lazy import → 404). A
// no-op in the desktop build, whose chunks are bundled locally.
installStaleChunkReload();
// Register the offline/PWA service worker (web build only). `registerSW` is a
// no-op stub in the Tauri desktop and embedded Jupyter builds, where the plugin
// is disabled (see vite.config.ts pwaPlugin).
//
// `autoUpdate` would, by default, force a full `window.location.reload()` the
// moment a new service worker activates (workbox's `activated` event, when
// `isUpdate || isExternal`). On the GitHub Pages demo — built with a relative
// base and served from the `/demo/` subpath — that reload fires spuriously a few
// seconds after load: a returning visitor fetches a freshly-built `sw.js`, and
// workbox's external-worker heuristics (URL/scope resolution under the relative
// base, the time-based fallback, a second `updatefound`) flag the activation as
// an update, reloading the page and discarding in-progress map state. Right
// after a deploy, when edge nodes briefly serve inconsistent assets, this can
// repeat, so the page looks like it "refreshes itself."
//
// `onNeedReload` takes over that reload flow: the new worker still activates and
// claims the page (skipWaiting + clientsClaim), so its fresh precache serves
// every subsequent request, but we do NOT force a reload. Page recovery is
// delegated to installStaleChunkReload above, which reloads on-demand when a
// stale lazy chunk 404s (cooldown-guarded; if sessionStorage is blocked it
// skips the reload and lets the preload error surface instead). That keeps
// the user's session/map state intact and removes the self-refresh loop.
registerSW({
  immediate: true,
  onNeedReload() {
    // Intentionally a no-op: the updated SW is already in control, so let the
    // refreshed shell load on the user's next page load rather than yanking the
    // page out from under them. See installStaleChunkReload for the on-demand
    // recovery path when a now-deleted lazy chunk is actually requested.
  },
  onRegisterError(error) {
    // Registration can fail in production (non-secure origin, scope conflict).
    // The app still works without the SW, so surface it rather than fail.
    console.error("[GeoInt] Service worker registration failed", error);
  },
});

// Fetch both chunks in parallel rather than waterfalling the boundary import
// after App resolves — a free win, and it matters over the network in the web
// build where these are separate fetches.
applyThemeMode(getInitialThemeMode()); // sign-in and /admin/ follow the same light/dark choice as the workstation

// Load customer branding in parallel, but do not hold up the access screen on
// this optional bundle. WorkspaceRuntime waits for activation before mounting
// the map, so customer tools still register before they can be used.
void import("./modules/loader")
  .then(({ loadActiveCustomer }) => loadActiveCustomer())
  .catch((error: unknown) => {
    console.error("Failed to load customer UI", error);
    return null;
  });

void Promise.all([
  import("./components/common/error-boundaries"),
  import("./access/AccessGate"),
  // Gate the first render on i18next being initialized with the active locale's
  // (lazily loaded) catalog, so the UI never paints raw translation keys.
  i18nReady,
])
  .then(([{ AppErrorBoundary }, { AccessGate }]) => {
    // Customer loading continues beside this first paint. The registry is
    // reactive, so login branding and customer admin sections update as soon
    // as the verified manifest arrives.
    // `/admin/<page>` is the administration console and `/account` a person's own page (login required). Everything else is the workstation.
    const isAdminRoute = isAdminPath(window.location.pathname);
    const App = React.lazy(() => import("./App"));
    const AdminRoute = React.lazy(() => import("./admin/AdminRoute"));
    installDateGuard();
    ReactDOM.createRoot(document.getElementById("root")!).render(
      <React.StrictMode>
        <I18nextProvider i18n={i18n}>
          <AppErrorBoundary>
            <TooltipProvider delayDuration={200}>
              <AccessGate>
                {isAdminRoute ? (
                  <React.Suspense fallback={<LoadingScreen label="Opening administration…" />}>
                    <AdminRoute />
                  </React.Suspense>
                ) : (
                  <React.Suspense fallback={<LoadingScreen label="Loading workspace…" />}>
                    <App />
                  </React.Suspense>
                )}
              </AccessGate>
            </TooltipProvider>
          </AppErrorBoundary>
        </I18nextProvider>
      </React.StrictMode>,
    );
  })
  .catch((error: unknown) => {
    console.error("Failed to start GeoInt", error);
  });

