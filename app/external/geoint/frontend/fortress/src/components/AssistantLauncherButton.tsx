import { useAppStore } from "@geoint/core";
import { X } from "lucide-react";
import { useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent } from "react";
import { useTranslation } from "react-i18next";
import assistantIcon from "../assets/assistant-launcher-icon.png";

/** Default gap from the map's bottom edge (matches Tailwind's `bottom-4`). */
const DEFAULT_BOTTOM_OFFSET = 16;
/** Extra clearance above the timeline dock's own top edge, so the button
 * doesn't sit flush against it. */
const DOCK_GAP = 12;
const LAUNCHER_SIZE = 48;

/**
 * The Mosaic Timeline's on-map scrubber (`maplibre-gl-time-slider`'s
 * `.maplibregl-time-slider-dock`) reserves its own space at the bottom of
 * the map -- but this button is positioned `absolute` within the same map
 * area, at a fixed `bottom`, so when the dock is docked and expanded (not
 * collapsed to just its corner toggle) the two land on top of each other.
 * Rather than hardcoding the dock's height (real, but liable to drift if the
 * vendor package's own CSS changes it), measure it live and add it as extra
 * bottom offset -- 0 extra (falls back to `DEFAULT_BOTTOM_OFFSET`) whenever
 * the dock isn't present or is collapsed.
 */
function useBottomOffset(): number {
  const [offset, setOffset] = useState(DEFAULT_BOTTOM_OFFSET);

  useEffect(() => {
    let resizeObserver: ResizeObserver | null = null;
    let observedDock: Element | null = null;

    const recompute = (): void => {
      const dock = document.querySelector(".maplibregl-time-slider-dock");
      const isActive = dock && !dock.classList.contains("ts-collapsed");
      let nextOffset = isActive ? Math.round(dock.getBoundingClientRect().height) + DOCK_GAP : DEFAULT_BOTTOM_OFFSET;

      // Trend Analysis owns a bottom-right timeline card. Keep the default
      // launcher position above that card so the assistant never hides its
      // minimap or playback controls.
      const trendPanel = document.querySelector<HTMLElement>("[data-geoint-trend-timeline-panel]");
      const map = trendPanel?.closest<HTMLElement>(".maplibregl-map") ?? trendPanel?.parentElement;
      if (trendPanel && map && trendPanel.dataset.panelMode !== "maximized") {
        const mapRect = map.getBoundingClientRect();
        const panelRect = trendPanel.getBoundingClientRect();
        const defaultButton = {
          left: mapRect.right - 16 - LAUNCHER_SIZE,
          right: mapRect.right - 16,
          top: mapRect.bottom - DEFAULT_BOTTOM_OFFSET - LAUNCHER_SIZE,
          bottom: mapRect.bottom - DEFAULT_BOTTOM_OFFSET,
        };
        const overlaps = defaultButton.right > panelRect.left && defaultButton.left < panelRect.right && defaultButton.bottom > panelRect.top && defaultButton.top < panelRect.bottom;
        if (overlaps) nextOffset = Math.max(nextOffset, Math.round(mapRect.bottom - panelRect.top) + DOCK_GAP);
      }
      setOffset(nextOffset);

      if (dock !== observedDock) {
        if (observedDock && resizeObserver) resizeObserver.unobserve(observedDock);
        observedDock = dock;
        if (dock) {
          if (!resizeObserver) resizeObserver = new ResizeObserver(recompute);
          resizeObserver.observe(dock);
        }
      }
    };

    recompute();
    // The dock mounts/unmounts (Mosaic Timeline plugin activate/deactivate,
    // location switches) and toggles `.ts-collapsed` outside React's render
    // cycle -- a MutationObserver on the whole document is the only reliable
    // way to notice either without threading plugin state through the store.
    const mutationObserver = new MutationObserver(recompute);
    mutationObserver.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["class", "style", "data-panel-mode"] });

    return () => {
      mutationObserver.disconnect();
      resizeObserver?.disconnect();
    };
  }, []);

  return offset;
}

const POSITION_KEY = "fortress.assistant-launcher";
const DRAG_THRESHOLD = 5;
const SIZE = LAUNCHER_SIZE;
const KEY_STEP = 16;
type Spot = { right: number; bottom: number };

function readSpot(): Spot | null {
  try {
    const v = JSON.parse(window.localStorage.getItem(POSITION_KEY) ?? "null");
    return v && Number.isFinite(v.right) && Number.isFinite(v.bottom) ? { right: v.right, bottom: v.bottom } : null;
  } catch {
    return null;
  }
}
const writeSpot = (spot: Spot | null): void => {
  try {
    if (spot) window.localStorage.setItem(POSITION_KEY, JSON.stringify(spot));
    else window.localStorage.removeItem(POSITION_KEY);
  } catch { /* storage blocked: the button just starts in its corner next time */ }
};
/** Keep the button inside the map area it floats over. */
const clampSpot = (spot: Spot, box: { width: number; height: number }): Spot => ({
  right: Math.min(Math.max(8, spot.right), Math.max(8, box.width - SIZE - 8)),
  bottom: Math.min(Math.max(8, spot.bottom), Math.max(8, box.height - SIZE - 8)),
});

/**
 * Floating on-map button that opens/closes the AI Assistant dock panel --
 * the single click target for the Assistant now, replacing the old
 * menu-only entry point (Processing menu -> AI Assistant still works too,
 * it just isn't the only way in anymore). Occupies the map's bottom-right
 * corner, the spot the attribution control used to own alone (see
 * DEFAULT_BUILT_IN_CONTROL_POSITIONS in map-controller.ts -- attribution now
 * defaults to bottom-left so the two don't overlap).
 *
 * One button, two states: closed shows the satellite/assistant icon (click
 * to open), open shows a close/minimize "X" (click again to dock it back
 * away) -- so the same fixed spot always toggles the panel rather than
 * needing a separate close affordance elsewhere.
 */
export function AssistantLauncherButton() {
  const { t } = useTranslation();
  const assistantOpen = useAppStore((s) => s.ui.assistantOpen);
  const setAssistantOpen = useAppStore((s) => s.setAssistantOpen);
  const bottomOffset = useBottomOffset();
  // The button can be moved anywhere over the map (drag it, or use the arrow keys when it has focus); where it was left is remembered.
  const [spot, setSpot] = useState<Spot | null>(readSpot);
  const [timelineMaximized, setTimelineMaximized] = useState(false);
  const ref = useRef<HTMLButtonElement>(null);
  const drag = useRef<{ x: number; y: number; start: Spot; moved: boolean } | null>(null);
  const area = () => (ref.current?.offsetParent ?? ref.current?.parentElement)?.getBoundingClientRect() ?? { width: window.innerWidth, height: window.innerHeight };
  const current = (): Spot => spot ?? { right: 16, bottom: bottomOffset };

  useEffect(() => {
    const onResize = () => setSpot((s) => (s ? clampSpot(s, area()) : s));
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    let resizeObserver: ResizeObserver | null = null;
    let observedPanel: Element | null = null;

    const syncTimelineClearance = () => {
      const panel = document.querySelector<HTMLElement>("[data-geoint-trend-timeline-panel]");
      setTimelineMaximized(panel?.dataset.panelMode === "maximized");
      if (panel !== observedPanel) {
        if (observedPanel && resizeObserver) resizeObserver.unobserve(observedPanel);
        observedPanel = panel;
        if (panel) {
          resizeObserver ??= new ResizeObserver(syncTimelineClearance);
          resizeObserver.observe(panel);
        }
      }

      // A saved drag position may have been created before Trend Analysis had
      // a timeline card. Move it above the card the first time they meet.
      const button = ref.current;
      const parent = button?.offsetParent as HTMLElement | null;
      if (!button || !parent || !panel || panel.dataset.panelMode === "maximized") return;
      const buttonRect = button.getBoundingClientRect();
      const panelRect = panel.getBoundingClientRect();
      const overlaps = buttonRect.right > panelRect.left && buttonRect.left < panelRect.right && buttonRect.bottom > panelRect.top && buttonRect.top < panelRect.bottom;
      if (!overlaps) return;
      const parentRect = parent.getBoundingClientRect();
      const above = clampSpot({ right: 16, bottom: parentRect.bottom - panelRect.top + DOCK_GAP }, { width: parentRect.width, height: parentRect.height });
      setSpot(above);
      writeSpot(above);
    };

    syncTimelineClearance();
    const mutationObserver = new MutationObserver(syncTimelineClearance);
    mutationObserver.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["class", "style", "data-panel-mode"] });
    window.addEventListener("resize", syncTimelineClearance);
    return () => {
      mutationObserver.disconnect();
      resizeObserver?.disconnect();
      window.removeEventListener("resize", syncTimelineClearance);
    };
  }, []);

  const onPointerDown = (e: ReactPointerEvent<HTMLButtonElement>) => {
    if (e.button !== 0) return;
    drag.current = { x: e.clientX, y: e.clientY, start: current(), moved: false };
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const onPointerMove = (e: ReactPointerEvent<HTMLButtonElement>) => {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.x, dy = e.clientY - d.y;
    if (!d.moved && Math.hypot(dx, dy) < DRAG_THRESHOLD) return;
    d.moved = true;
    setSpot(clampSpot({ right: d.start.right - dx, bottom: d.start.bottom - dy }, area()));
  };
  const onPointerUp = (e: ReactPointerEvent<HTMLButtonElement>) => {
    const d = drag.current;
    drag.current = null;
    if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId);
    if (d?.moved) { writeSpot(spotRef.current); e.preventDefault(); suppressClick.current = true; window.setTimeout(() => { suppressClick.current = false; }, 0); }
  };
  const suppressClick = useRef(false);
  const spotRef = useRef<Spot | null>(spot);
  spotRef.current = spot;
  const onKeyDown = (e: ReactKeyboardEvent<HTMLButtonElement>) => {
    const step = e.shiftKey ? KEY_STEP : 0;                       // Shift + arrows moves it; plain keys keep their normal job
    if (!step) return;
    const c = current();
    const next = e.key === "ArrowLeft" ? { ...c, right: c.right + step } : e.key === "ArrowRight" ? { ...c, right: c.right - step }
      : e.key === "ArrowUp" ? { ...c, bottom: c.bottom + step } : e.key === "ArrowDown" ? { ...c, bottom: c.bottom - step } : null;
    if (!next) return;
    e.preventDefault();
    const clamped = clampSpot(next, area());
    setSpot(clamped); writeSpot(clamped);
  };

  // The open-state launcher sits on the map's bottom edge, exactly where the
  // assistant composer is rendered when the dock is expanded.  The panel has
  // its own header close button; removing the duplicate floating X prevents
  // it from covering Send while preserving a clear, keyboard-reachable close
  // affordance inside the panel.
  // A maximized trend timeline intentionally owns the map surface. Hiding the
  // launcher for that short state prevents it from floating above the review
  // panel; the timeline's restore button brings the map back immediately.
  if (assistantOpen || timelineMaximized) return null;

  return (
    <button
      type="button"
      ref={ref}
      onClick={() => { if (!suppressClick.current) setAssistantOpen(!assistantOpen); }}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerUp}
      onKeyDown={onKeyDown}
      onDragStart={(e) => e.preventDefault()}     // the icon inside would otherwise start a native image drag and cancel ours
      onDoubleClick={(e) => { if (e.altKey) { setSpot(null); writeSpot(null); } }}
      title={`${t(assistantOpen ? "assistant.close" : "assistant.title")} · drag to move`}
      aria-label={t(assistantOpen ? "assistant.close" : "assistant.title")}
      aria-pressed={assistantOpen}
      style={spot ? { right: `${spot.right}px`, bottom: `${spot.bottom}px`, touchAction: "none" } : { bottom: `${bottomOffset}px`, touchAction: "none" }}
      className={`pointer-events-auto absolute z-30 select-none flex h-12 w-12 cursor-grab items-center justify-center rounded-full border bg-background/95 shadow-lg backdrop-blur hover:shadow-xl active:cursor-grabbing ${spot ? "" : "end-4 transition-[bottom]"}`}
    >
      {assistantOpen ? (
        <X className="h-5 w-5 text-foreground" />
      ) : (
        <img
          src={assistantIcon}
          alt=""
          aria-hidden="true"
          draggable={false}
          // The icon is a fixed dark-navy silhouette baked into the PNG
          // itself (no way to recolor it via CSS `color`, unlike an inline
          // SVG using currentColor) -- invisible against this button's own
          // dark background in dark mode. `dark:invert` flips it to a light
          // silhouette there instead, tracking the same `.dark` class the
          // rest of the app's theme already toggles.
          className="h-7 w-7 object-contain dark:invert"
        />
      )}
    </button>
  );
}
