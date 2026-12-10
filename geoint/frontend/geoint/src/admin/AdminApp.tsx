import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type ComponentType } from "react";
import { Button, cn, TooltipProvider } from "@geoint/ui";
import { ClipboardList, Globe2, LayoutDashboard, LogOut, Map as MapIcon, Moon, Radar, Sun, MapPinned, Menu, UserCircle, Users, X } from "lucide-react";
import { BrandLogo } from "../components/BrandLogo";
import { useThemeMode } from "../hooks/useThemeMode";
import { useActiveCustomer } from "../modules/registry";
import { useSession } from "../access/SessionContext";
import type { AdminPageRoute } from "../modules/types";
import { signsInThroughSnsf } from "../access/types";
import { useFollowingHostTheme } from "../access/host-theme";
import { navigate, pathFor, idFromLocation } from "./routes";
import { S } from "./strings";
import { PageLoading } from "./ui";
import { hasCustomerWorkspaceAccess } from "./entry";
import { useActiveWorkspace } from "../modules/workspace";
import { DEFAULT_WORKSPACE, setWorkspaceMode } from "../lib/workspace-mode";

// Keep the admin shell small. A page's code is fetched only when that page is
// opened, which makes the overview fast and keeps rarely used tools out of the
// first administration load.
const OverviewPage = lazy(() => import("./pages/OverviewPage"));
const UsersPage = lazy(() => import("./pages/UsersPage"));
const RolesPage = lazy(() => import("./pages/RolesPage"));
const RegionsPage = lazy(() => import("./pages/RegionsPage"));
const MyAccountPage = lazy(() => import("./pages/MyAccountPage"));
const SessionsPage = lazy(() => import("./pages/SessionsPage"));

const DEFAULT_WORKSPACE_ONLY = new Set((["overview", "regions", "audit"]));

export const BUILTIN_ADMIN_PAGES: AdminPageRoute[] = [
  { id: "overview", section: "overview", label: S.nav.overview, group: S.groups.admin, icon: LayoutDashboard, permission: "geoint.admin.system", component: OverviewPage },
  { id: "users", section: "people", label: S.nav.users, group: S.groups.admin, permission: "geoint.admin.users", component: UsersPage },
  { id: "roles", section: "people", label: S.nav.roles, group: S.groups.admin, permission: "geoint.admin.users", component: RolesPage },
  { id: "sessions", section: "people", label: S.nav.sessions, group: S.groups.admin, permission: "geoint.admin.system", component: SessionsPage },
  { id: "regions", section: "places", label: S.nav.regions, group: S.groups.admin, permission: "geoint.admin.regions", component: RegionsPage, navOrder: 30 },
  { id: "account", section: "account", label: S.nav.mine, group: S.groups.account, icon: UserCircle, component: MyAccountPage },
];

/** The few items of the sidebar. Each holds related pages, shown as tabs inside it, so the menu stays short. */
const SECTIONS: Array<{ id: string; label: string; icon: AdminPageRoute["icon"] }> = [
  { id: "overview", label: "Overview", icon: LayoutDashboard },
  { id: "people", label: "Administration", icon: Users },
  { id: "places", label: "Places & regions", icon: MapPinned },
  { id: "monitoring", label: "Scans & data", icon: Radar },
  { id: "osm-monitor", label: "OSM monitoring", icon: MapIcon },
  { id: "review", label: "Activity & review", icon: ClipboardList },
  { id: "nightlight", label: "Night light", icon: Moon },
  { id: "account", label: "Account", icon: UserCircle },
];

/** True when the user may open any built-in admin page or a customer-provided workspace page. */
export function adminEntryAllowed(can: (permission: string) => boolean, customerPages: AdminPageRoute[] = []): boolean {
  return BUILTIN_ADMIN_PAGES.some((p) => p.permission !== undefined && can(p.permission))
    || hasCustomerWorkspaceAccess(can, customerPages)
    || can("geoint.admin.*");
}

export default function AdminApp({ extraPages = [], onExit, appName }: { extraPages?: AdminPageRoute[]; onExit: () => void; appName?: string }) {
  const { session, can, logout } = useSession();
  const { themeMode, toggleThemeMode } = useThemeMode();
  const followingHostTheme = useFollowingHostTheme();
  const customer = useActiveCustomer();
  const hiddenPages = customer?.chrome?.hideAdminPages ?? [];
  const workspaceInfo = useActiveWorkspace();
  const workspace = workspaceInfo.id;
  const workspaceLabel = workspaceInfo.available.find((w) => w.id === workspace)?.label ?? customer?.workspaceLabel ?? "Administration";
  const [hash, setHash] = useState(idFromLocation);
  const [menuOpen, setMenuOpen] = useState(false);
  const [signingOut, setSigningOut] = useState(false);
  const mainRef = useRef<HTMLElement>(null);

  useEffect(() => {
    const sync = () => {
      // An old `#/page` link (or code that sets the hash) is turned into the page's readable address.
      if (/^#\/?[^/]/.test(window.location.hash)) { navigate(idFromLocation(), true); return; }
      setHash(idFromLocation());
    };
    sync();
    window.addEventListener("popstate", sync);
    window.addEventListener("hashchange", sync);
    return () => { window.removeEventListener("popstate", sync); window.removeEventListener("hashchange", sync); };
  }, []);

  const pages = useMemo(() => {
    const extra = extraPages.filter((p) => (p.workspace ?? DEFAULT_WORKSPACE) === workspace).map((p) => ({ ...p, group: p.group ?? S.groups.customer }));
    // Built-in order: admin pages, then customer pages, then the personal "account" page last.
    // Another workspace (night light) shows only its own pages plus the people and account pages: the satellite overview, its place groups and its audit trail belong to the default workspace.
    const builtin = BUILTIN_ADMIN_PAGES.filter((p) => p.id !== "account" && !(DEFAULT_WORKSPACE_ONLY.has(p.id) && workspace !== DEFAULT_WORKSPACE));
    const account = BUILTIN_ADMIN_PAGES.filter((p) => p.id === "account");
    const known = new Set([...builtin, ...account].map((p) => p.id));
    return [...builtin, ...extra.filter((p) => !known.has(p.id)), ...account]
      .filter((p) => (!p.permission || can(p.permission)) && !hiddenPages.includes(p.id));
  }, [extraPages, can, workspace]);

  const landing = workspace !== DEFAULT_WORKSPACE
    ? (pages.find((p) => (p.workspace ?? DEFAULT_WORKSPACE) === workspace) ?? pages.find((p) => p.id === "users") ?? pages[0])
    : (pages.find((p) => p.id === "users") ?? pages[0]);
  const current = pages.find((p) => p.id === hash) ?? (hash === "" ? landing : undefined);
  const notFound = hash !== "" && !current;
  const hasAdminAccess = adminEntryAllowed(can);

  // The sidebar: one item per section, in a fixed order (then any section a customer adds, then pages with no section).
  const sections = useMemo(() => {
    const byId = new Map<string, AdminPageRoute[]>();
    for (const p of pages) {
      const key = p.section ?? p.id;
      byId.set(key, [...(byId.get(key) ?? []), p]);
    }
    const known = SECTIONS.filter((s) => byId.has(s.id));
    const extra = [...byId.keys()].filter((k) => !SECTIONS.some((s) => s.id === k));
    const order = (a: AdminPageRoute, b: AdminPageRoute) => (a.navOrder ?? 1000) - (b.navOrder ?? 1000);
    return [
      ...known.map((s) => ({
        ...s,
        // Night light has regions, not satellite places: name the section after the workspace.
        label: s.id === "places" && workspace !== DEFAULT_WORKSPACE ? "Regions & maps" : s.label,
        pages: [...(byId.get(s.id) ?? [])].sort(order),
      })),
      ...extra.map((k) => ({ id: k, label: byId.get(k)![0].label, icon: byId.get(k)![0].icon, pages: [...byId.get(k)!].sort(order) })),
    ];
  }, [pages]);
  const currentSection = sections.find((s) => s.pages.some((p) => p.id === current?.id));

  // A plain click moves within the app (no reload); a ctrl/cmd/shift click or a middle click opens the readable address as usual.
  const linkClick = (e: React.MouseEvent, id: string) => {
    if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    navigate(id);
    setMenuOpen(false);
  };

  const go = useCallback((id: string) => {
    navigate(id);
    setMenuOpen(false);
  }, []);

  // Move focus to the page region on navigation so keyboard/screen-reader users land on the new content.
  useEffect(() => {
    mainRef.current?.focus({ preventScroll: true });
  }, [current?.id]);

  useEffect(() => {
    if (!menuOpen) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setMenuOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [menuOpen]);

  const doLogout = async () => {
    if (signingOut) return;
    setSigningOut(true);
    try {
      await logout();
    } finally {
      setSigningOut(false);
    }
  };

  const name = appName ?? S.appName;
  // The tab says where you are: "Users · GeoInt", "My account · GeoInt".
  useEffect(() => {
    if (current) document.title = `${current.label} · ${name}`;
  }, [current, name]);
  // The bare /admin has no page in it: show this workspace's landing page.
  useEffect(() => {
    if (hash === "" && landing) navigate(landing.id, true);
  }, [hash, landing]);
  // A page that does not belong to this workspace/account (old link, or workspace switched): go to the workspace landing instead of a dead end or the wrong workspace.
  useEffect(() => {
    if (hash !== "" && !pages.some((p) => p.id === hash) && landing) navigate(landing.id, true);
  }, [hash, pages, landing]);
  const Page = current?.component as ComponentType | undefined;

  const pageLoading = <PageLoading />;

  const nav = (
    <nav aria-label="Administration" className="flex-1 overflow-y-auto p-3">
      <ul className="space-y-1">
        {sections.map((sec) => {
          const Icon = sec.icon ?? sec.pages[0]?.icon;
          const active = sec.id === currentSection?.id;
          return (
            <li key={sec.id}>
              <a
                href={pathFor(sec.pages[0].id) + window.location.search}
                aria-current={active ? "page" : undefined}
                onClick={(e) => linkClick(e, sec.pages[0].id)}
                className={cn(
                  "flex min-h-11 items-center gap-3 rounded-lg border border-transparent px-3 text-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  active ? "border-primary/20 bg-primary/10 font-medium text-primary" : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
                )}
              >
                {Icon && <Icon className="h-4 w-4 shrink-0" />}
                <span className="min-w-0 truncate">{sec.label}</span>
              </a>
            </li>
          );
        })}
      </ul>
    </nav>
  );

  return (
    <TooltipProvider delayDuration={200}>
      <div className="fixed inset-0 flex min-w-0 flex-col overflow-hidden bg-muted/20 text-foreground">
        <header className="z-30 flex min-h-16 flex-wrap items-center gap-3 border-b border-border bg-background/95 px-3 py-2 shadow-sm backdrop-blur sm:px-5">
          <Button type="button" variant="ghost" size="icon" className="md:hidden" aria-expanded={menuOpen} aria-controls="admin-sidebar" onClick={() => setMenuOpen((o) => !o)}>
            {menuOpen ? <X className="h-5 w-5" aria-hidden="true" /> : <Menu className="h-5 w-5" aria-hidden="true" />}
            <span className="sr-only">{menuOpen ? S.closeMenu : S.menu}</span>
          </Button>
          <div className="flex min-w-0 flex-1 items-center gap-3">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-border bg-card shadow-sm">
              <BrandLogo className="h-6 w-6" />
            </div>
            <div className="min-w-0">
              <h1 className="truncate text-sm font-semibold sm:text-base" title={adminEntryAllowed(can, extraPages) ? name : S.nav.mine}>{adminEntryAllowed(can, extraPages) ? name : S.nav.mine}</h1>
              <p className="truncate text-[11px] uppercase tracking-[0.14em] text-muted-foreground">{`Administration · ${workspaceLabel}`}</p>
            </div>
          </div>
          {workspaceInfo.available.length > 1 && (
            <div role="group" aria-label="Workspace" className="hidden sm:inline-flex rounded-md border border-border bg-muted/40 p-0.5">
              {workspaceInfo.available.map((w) => {
                const on = w.id === workspace;
                return (
                  <button key={w.id} type="button" aria-pressed={on} onClick={() => setWorkspaceMode(w.id)}
                    className={`rounded px-2.5 py-1 text-xs font-medium transition-colors ${on ? (w.id === "nightlight" ? "bg-amber-500/90 text-black" : "bg-primary text-primary-foreground") : "text-muted-foreground hover:bg-accent hover:text-foreground"}`}>
                    {w.label}
                  </button>
                );
              })}
            </div>
          )}
          <div className="hidden min-w-0 max-w-56 text-end text-xs lg:block" aria-label={S.signedInAs}>
            <div className="truncate font-medium">{session.user.name || session.user.email}</div>
            {session.user.name && <div className="truncate text-muted-foreground">{session.user.email}</div>}
          </div>
          {followingHostTheme ? null : (
            <Button type="button" variant="outline" size="icon" className="min-h-9" onClick={toggleThemeMode} aria-label={themeMode === "dark" ? "Switch to light theme" : "Switch to dark theme"} title={themeMode === "dark" ? "Light theme" : "Dark theme"}>
              {themeMode === "dark" ? <Sun className="h-4 w-4" aria-hidden="true" /> : <Moon className="h-4 w-4" aria-hidden="true" />}
            </Button>
          )}
          <Button type="button" variant="outline" size="sm" className="min-h-9" onClick={onExit}>
            <MapIcon className="h-4 w-4 sm:me-1" aria-hidden="true" />
            <span className="max-sm:sr-only">{S.backToMap}</span>
          </Button>
          {signsInThroughSnsf(session) ? null : (
            <Button type="button" variant="outline" size="sm" className="min-h-9" onClick={() => void doLogout()} disabled={signingOut}>
              <LogOut className="h-4 w-4 sm:me-1" aria-hidden="true" />
              <span className="max-sm:sr-only">{S.signOut}</span>
            </Button>
          )}
        </header>
        <div className="relative flex min-h-0 flex-1">
          <aside
            id="admin-sidebar"
            className={cn(
              "z-20 flex w-60 max-w-[85vw] shrink-0 flex-col border-e border-border bg-background",
              "max-md:absolute max-md:inset-y-0 max-md:start-0 max-md:shadow-xl",
              menuOpen ? "max-md:flex" : "max-md:hidden",
            )}
          >
            {nav}
          </aside>
          {menuOpen && <button type="button" tabIndex={-1} aria-label={S.closeMenu} className="absolute inset-0 z-10 bg-black/40 md:hidden" onClick={() => setMenuOpen(false)} />}
          <main ref={mainRef} tabIndex={-1} className={cn("flex min-w-0 flex-1 flex-col outline-none", current?.fullBleed ? "relative overflow-hidden" : "overflow-y-auto")}>
            {currentSection && currentSection.pages.length > 1 && (
              <div role="tablist" aria-label={currentSection.label} className={cn("flex min-h-11 shrink-0 items-center gap-1 overflow-x-auto border-b border-border bg-background/95 px-3 py-1.5 shadow-sm backdrop-blur sm:px-6", current?.fullBleed ? "" : "sticky top-0 z-10")}>
                {currentSection.pages.map((p) => (
                  <a key={p.id} role="tab" href={pathFor(p.id) + window.location.search} aria-selected={p.id === current?.id} onClick={(e) => linkClick(e, p.id)}
                    className={cn("-mb-px shrink-0 whitespace-nowrap border-b-2 px-3 py-2.5 text-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring", p.id === current?.id ? "border-primary bg-primary/5 font-medium text-foreground" : "border-transparent text-muted-foreground hover:bg-muted/60 hover:text-foreground")}>
                    {p.label}
                  </a>
                ))}
              </div>
            )}
            <div className={current?.fullBleed ? "relative min-h-0 flex-1" : "min-w-0 p-4 sm:p-6 lg:p-8"}>
              <div className={current?.fullBleed ? "h-full" : current?.wide ? "w-full" : "mx-auto max-w-6xl"}>
                {pages.length === 0 && <p className="text-sm text-muted-foreground">{S.noPages}</p>}
                {notFound && <p role="alert" className="text-sm text-muted-foreground">{S.pageNotAvailable}</p>}
                {Page && (
                  <Suspense fallback={pageLoading}>
                    <Page key={current?.id} />
                  </Suspense>
                )}
              </div>
            </div>
          </main>
        </div>
      </div>
    </TooltipProvider>
  );
}

