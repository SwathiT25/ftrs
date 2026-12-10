/**
 * The date scrubber under the map, the SAME control the Mosaic Timeline uses (`maplibre-gl-time-slider`, same options, same look, same light/dark handling), for any list of dates.
 * The Mosaic Timeline keeps its own copy of this logic next to its places and pins; this wrapper is for workspaces that have only dates (night light), so both timelines are uniform.
 *
 * The dock reserves layout space under the map (it resizes the map instead of covering it), so it is a map control and there is one per map: dispose it before showing another.
 */
import { TimeSliderControl } from "maplibre-gl-time-slider";
import type { GeoIntMapControlPosition } from "../types";

export interface DateScrubberHost {
  addMapControl(control: unknown, position: GeoIntMapControlPosition): boolean;
  removeMapControl(control: unknown): boolean | void;
}

export interface DateScrubberOptions {
  /** Called once the person (or play) settles on a date. Fast scrubbing only reports where it stops. */
  onChange(index: number, date: Date): void;
  position?: GeoIntMapControlPosition;
  /** Milliseconds per step while playing. */
  speedMs?: number;
  dateFormat?: string;
  granularity?: "day" | "month" | "year";
}

export interface DateScrubber {
  /** Show the dock with these dates (oldest first). `index` is the date to stand on (default: the last). A same-date `goTo` is a no-op in the control, so this also calls `onChange` itself. */
  setDates(dates: Date[], opts?: { index?: number; notify?: boolean }): void;
  goToIndex(index: number): void;
  pause(): void;
  clear(): void;
  dispose(): void;
}

const SCRUB_DEBOUNCE_MS = 150;

function documentTheme(): "light" | "dark" {
  if (typeof document === "undefined") return "light";
  return document.documentElement.classList.contains("dark") ? "dark" : "light";
}

export function createDateScrubberDock(host: DateScrubberHost, options: DateScrubberOptions): DateScrubber {
  let control: TimeSliderControl | null = null;
  let dates: Date[] = [];
  let timer: ReturnType<typeof setTimeout> | null = null;
  let observer: MutationObserver | null = null;

  const indexOf = (d: Date): number => dates.findIndex((x) => x.getTime() === d.getTime());
  const cancel = (): void => { if (timer !== null) { clearTimeout(timer); timer = null; } };

  const ensure = (): { control: TimeSliderControl; created: boolean } => {
    if (control) return { control, created: false };
    const c = new TimeSliderControl({
      dates: dates.length ? dates : [new Date()], granularity: options.granularity ?? "day", granularities: ["day", "month", "year"], dateFormat: options.dateFormat ?? "DD-MM-YYYY",
      speed: options.speedMs ?? 2000, collapsible: true, collapsed: false, theme: documentTheme(), sources: [],
    });
    c.on("change", (event) => {
      const i = indexOf(event.state.currentDate);
      if (i < 0) return;
      cancel();
      timer = setTimeout(() => { timer = null; options.onChange(i, dates[i]); }, SCRUB_DEBOUNCE_MS);
    });
    host.addMapControl(c, options.position ?? "bottom-left");
    control = c;
    c.setTheme(documentTheme());
    if (typeof MutationObserver !== "undefined" && typeof document !== "undefined") {
      let last = documentTheme();
      observer = new MutationObserver(() => { const next = documentTheme(); if (next !== last) { last = next; c.setTheme(next); } });
      observer.observe(document.documentElement, { attributeFilter: ["class"] });
    }
    return { control: c, created: true };
  };

  // expand() toggles a class AND resizes the map; right after the dock is inserted the layout needs a frame or two to settle, so it is asserted again then (idempotent).
  const expand = (c: TimeSliderControl): void => { c.expand(); requestAnimationFrame(() => requestAnimationFrame(() => c.expand())); };

  const goTo = (c: TimeSliderControl, i: number, notify: boolean): void => {
    cancel();
    if (!dates[i]) return;
    c.goTo(dates[i]);
    if (notify) options.onChange(i, dates[i]);
  };

  return {
    setDates(next, opts = {}) {
      dates = next;
      if (!dates.length) { control?.collapse(); return; }
      const { control: c, created } = ensure();
      const apply = (): void => { c.setDates(dates); expand(c); goTo(c, Math.min(dates.length - 1, Math.max(0, opts.index ?? dates.length - 1)), opts.notify ?? false); };
      if (created) requestAnimationFrame(() => requestAnimationFrame(apply)); else apply();
    },
    goToIndex(index) { if (control) goTo(control, index, false); },
    pause() { control?.pause(); },
    clear() { cancel(); dates = []; control?.pause(); control?.collapse(); },
    dispose() {
      cancel();
      observer?.disconnect(); observer = null;
      if (control) { try { control.pause(); } catch { /* already gone */ } host.removeMapControl(control); control = null; }
      dates = [];
    },
  };
}
