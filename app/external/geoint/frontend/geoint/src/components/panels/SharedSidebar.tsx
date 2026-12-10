import { collapseRightPanel, getRightPanel, openRightPanel } from "@geoint/plugins";
import { cn } from "@geoint/ui";
import { PanelRight } from "lucide-react";
import { type ReactNode, useState } from "react";
import { useTranslation } from "react-i18next";
import { useRightPanelState } from "../../hooks/useRightPanels";
import { isImageSource } from "../../lib/icon-source";
import { PluginRightPanel } from "./PluginRightPanel";

/** Which built-in sidebar the plugin panel shares its rail with. */
type SharedSide = "layers" | "style";

interface SharedSidebarProps {
  /** Which built-in sidebar the plugin panels share their rail with. */
  side: SharedSide;
  /**
   * Ids of every plugin panel docked with `replace-layers`/`replace-style`.
   * The shared rail lists them all (plus the built-in panel); the active one is
   * expanded and the rest stay as collapsed rail entries, so a plugin never
   * drops out of reach when another same-side plugin claims the surface.
   */
  pluginIds: string[];
  /** The active panel's shared content host (see {@link PluginRightPanel}). */
  pluginContentEl: HTMLElement;
  /** Shared plugin-panel width in px, owned by the shell. */
  pluginWidth: number;
  /** Update the shared plugin-panel width. */
  onPluginWidthChange: (width: number) => void;
  /** Whether the built-in panel (Layers/Style) is part of this layout. */
  builtinVisible: boolean;
  /** Rail-entry title for the built-in panel (e.g. "Layers", "Style"). */
  builtinTitle: string;
  /** Rail-entry icon for the built-in panel. */
  builtinIcon: ReactNode;
  /**
   * Extra rail entries shown in the same single band alongside the plugin and
   * built-in panels (e.g. Diagnostics). Selecting one just runs `onSelect`;
   * it never claims the expanded-panel surface.
   */
  /** Rail order a workspace asks for: entry ids (`__builtin__` = Layers, `__extra__:<id>` = an extra such as Trend Analysis or a customer panel). Listed entries come first in this order; the rest keep their place after them. */
  entryOrder?: string[];
  extraEntries?: {
    id: string;
    title: string;
    icon: ReactNode;
    onSelect: () => void;
  }[];
  /**
   * When set, claims the expanded surface for one of the `extraEntries`
   * (matched by id) instead of the plugin/built-in panel — e.g. Trend
   * Analysis, which isn't a registered plugin panel but still needs to share
   * this rail so it's never a dead end with no way back to the others.
   */
  expandedExtra?: { id: string; content: ReactNode };
  /**
   * Called when the user expands the built-in panel or a plugin entry while
   * an `expandedExtra` (e.g. Trend Analysis) is currently claiming the
   * surface, so the parent can clear it — otherwise `expandedExtra` would
   * keep winning over the plugin/built-in panel the user just chose.
   */
  onExpandNonExtra?: () => void;
  /**
   * Force the built-in panel collapsed regardless of the user's opt-in,
   * mirroring its standalone `autoCollapse` triggers (the notebook or a story-map
   * presentation claiming the workspace). The panel restores to its opted-in
   * state when this clears, matching the standalone panel's behavior.
   */
  forceBuiltinCollapsed: boolean;
  /**
   * Start with the built-in panel expanded (and the plugin panel a collapsed
   * rail entry) instead of the default "plugin is the active workspace" layout.
   * Used for the Browser panel, which docks here on by default but should not
   * bury the Layers panel — it starts as a collapsed entry beside expanded
   * Layers. Only sets the initial state; the user's later toggles win.
   */
  initialBuiltinExpanded?: boolean;
  /** Render the built-in panel with controlled collapse. */
  renderBuiltin: (args: {
    collapsed: boolean;
    onCollapsedChange: (collapsed: boolean) => void;
  }) => ReactNode;
}

interface RailEntry {
  id: string;
  title: string;
  icon: ReactNode;
  /** Whether this entry's panel is currently expanded. */
  active: boolean;
  /** Toggle the entry: expand it, or collapse it when already expanded. */
  onToggle: () => void;
}

/**
 * The shared-sidebar surface for the `replace-layers` / `replace-style` docking
 * modes.
 *
 * When a plugin panel docks with `dock: "replace-layers"` (or `"replace-style"`)
 * it shares the Layers (left) or Style (right) sidebar area instead of appearing
 * as a separate rail beside it. This renders a single rail on that edge listing
 * every same-side plugin panel and the built-in panel; selecting one expands it
 * while the others stay as rail entries, so there is exactly one expanded panel
 * (or all-collapsed) and never two adjacent rails (issue #765).
 *
 * The built-in panel starts collapsed so the active plugin reads as the active
 * workspace; the user can expand it at any time (which collapses the plugin) and
 * vice versa. All child panels stay mounted while collapsed (they render nothing
 * via their `hideOwnRail`/shared-rail modes) so their state survives toggling.
 */
export function SharedSidebar({
  side,
  pluginIds,
  pluginContentEl,
  pluginWidth,
  onPluginWidthChange,
  builtinVisible,
  builtinTitle,
  builtinIcon,
  extraEntries = [],
  entryOrder,
  expandedExtra,
  onExpandNonExtra,
  forceBuiltinCollapsed,
  initialBuiltinExpanded = false,
  renderBuiltin,
}: SharedSidebarProps) {
  const { t } = useTranslation();
  const { activeId, collapsed } = useRightPanelState();
  // The built-in panel is collapsed by default while a plugin is active; the
  // user opts it in. This resets when the sidebar unmounts (the plugin closes),
  // which is the desired "collapsed by default" behavior on reopen.
  const [builtinOptedIn, setBuiltinOptedIn] = useState(initialBuiltinExpanded);

  // A same-side plugin is expanded whenever the active panel is one of ours and
  // not collapsed. The plugins displace the built-in panel: one shared surface,
  // one expanded panel at a time.
  const anyPluginExpanded = activeId !== null && pluginIds.includes(activeId) && !collapsed;
  // `forceBuiltinCollapsed` only gates, never clears the opt-in, so the panel
  // restores when the trigger lifts.
  const builtinExpanded =
    builtinVisible && !anyPluginExpanded && builtinOptedIn && !forceBuiltinCollapsed;

  // Expanding any plugin forgets the built-in opt-in, so a later collapse of
  // the plugin lands on the shared rail (all collapsed) rather than surprising
  // the user by auto-expanding the built-in panel. The effect also covers the
  // mount transition when a second same-side plugin (e.g. Mosaic Timeline)
  // claims the surface after the Browser opened collapsed.
  const expandPlugin = (id: string) => {
    setBuiltinOptedIn(false);
    onExpandNonExtra?.();
    openRightPanel(id);
  };
  const collapsePlugin = (id: string) => collapseRightPanel(id);
  const expandBuiltin = () => {
    setBuiltinOptedIn(true);
    onExpandNonExtra?.();
    // Collapse the active plugin (if one is) so it yields the surface to the
    // built-in panel.
    if (activeId !== null && pluginIds.includes(activeId)) collapseRightPanel(activeId);
  };
  const collapseBuiltin = () => setBuiltinOptedIn(false);

  const entries: RailEntry[] = pluginIds.map((id) => {
    const panel = getRightPanel(id);
    const expanded = activeId === id && !collapsed;
    const icon =
      panel?.icon && isImageSource(panel.icon) ? (
        <img src={panel.icon} alt="" className="h-4 w-4 object-contain" />
      ) : (
        <PanelRight className="h-4 w-4" />
      );
    return {
      id,
      title: panel?.title ?? id,
      icon,
      active: expanded,
      onToggle: expanded ? () => collapsePlugin(id) : () => expandPlugin(id),
    };
  });
  if (builtinVisible) {
    entries.push({
      // Namespaced so the built-in entry's React key cannot collide with a plugin
      // id (plugin ids are arbitrary strings).
      id: "__builtin__",
      title: builtinTitle,
      icon: builtinIcon,
      active: builtinExpanded,
      onToggle: builtinExpanded ? collapseBuiltin : expandBuiltin,
    });
  }
  for (const extra of extraEntries) {
    entries.push({
      id: `__extra__:${extra.id}`,
      title: extra.title,
      icon: extra.icon,
      active: expandedExtra?.id === extra.id,
      onToggle: extra.onSelect,
    });
  }

  if (entryOrder?.length) {
    const rank = (id: string): number => { const i = entryOrder.indexOf(id); return i < 0 ? entryOrder.length : i; };
    entries.sort((a, b) => rank(a.id) - rank(b.id));                // stable: unlisted entries keep their relative order
  }

  const pluginPanel = (
    // Renders the active plugin's content when expanded, nothing (but stays
    // mounted) when collapsed. Only the active panel's content is rendered into
    // the shared host, so one instance serves whichever plugin is active.
    <PluginRightPanel
      dock={side === "layers" ? "replace-layers" : "replace-style"}
      contentEl={pluginContentEl}
      width={pluginWidth}
      onWidthChange={onPluginWidthChange}
    />
  );
  // The built-in panel stays mounted across toggles; `hideOwnRail` makes it
  // render nothing while collapsed so only the shared rail shows.
  const builtinPanel = builtinVisible
    ? renderBuiltin({
        collapsed: !builtinExpanded,
        onCollapsedChange: (next) => {
          if (next) collapseBuiltin();
          else expandBuiltin();
        },
      })
    : null;

  // The Layers rail sits on the far-left edge (border on its right); the Style
  // rail on the far-right edge (border on its left).
  const rail = (
    <aside
      aria-label={t("sharedRail.label")}
      className={cn(
        "flex w-full min-w-0 shrink-0 items-center gap-1 border-t bg-card px-2 py-1 max-md:overflow-x-auto max-md:[scrollbar-width:none] max-md:[&>button]:shrink-0 md:h-auto md:w-11 md:flex-col md:border-t-0 md:px-0 md:py-2",
        side === "layers" ? "md:border-e" : "md:border-s",
      )}
    >
      {entries.map((entry) => (
        <button
          key={entry.id}
          type="button"
          aria-pressed={entry.active}
          title={
            entry.active
              ? t("sharedRail.collapse", { title: entry.title })
              : t("sharedRail.expand", { title: entry.title })
          }
          aria-label={
            entry.active
              ? t("sharedRail.collapse", { title: entry.title })
              : t("sharedRail.expand", { title: entry.title })
          }
          onClick={entry.onToggle}
          className={cn(
            "flex items-center gap-2 rounded px-1.5 py-1.5 md:flex-col md:px-1 md:py-2",
            entry.active
              ? "bg-accent text-accent-foreground"
              : "text-muted-foreground hover:bg-accent/50 hover:text-foreground",
          )}
        >
          {entry.icon}
          <span className="text-[10px] font-semibold uppercase tracking-wide md:[writing-mode:vertical-rl] md:rotate-180">
            {entry.title}
          </span>
        </button>
      ))}
    </aside>
  );

  // An expanded extra (e.g. Trend Analysis) claims the whole surface in place
  // of the plugin/built-in panel, since it isn't part of the plugin registry.
  const mainContent = expandedExtra ? expandedExtra.content : (
    <>
      {pluginPanel}
      {builtinPanel}
    </>
  );

  // Layers side: rail on the far left, then the expanded panel toward the map.
  // Style side: expanded panel, then the rail on the far right.
  return side === "layers" ? (
    <>
      {rail}
      {mainContent}
    </>
  ) : (
    <>
      {mainContent}
      {rail}
    </>
  );
}
