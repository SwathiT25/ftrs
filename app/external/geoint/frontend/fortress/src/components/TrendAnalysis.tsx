import { DateInput } from "./DateInput";
import type { MapController } from "@geoint/map";
import { AlertCircle, Check, ChevronDown, ChevronLeft, ChevronRight, Eye, EyeOff, Layers, Loader2, MapPin, Pause, Play, RefreshCw, Search, X } from "lucide-react";
import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { TrendGraph } from "./charts/trend-graph";
import { TrendMapTimeline, type OverlayMode, type TrendMapLoadState } from "./TrendMapTimeline";
import { calculateTrendStats, formatAreaKm2, formatDate } from "../lib/trend-analysis";
import type { LocationInfo, TrendTimelineResponse } from "../types/trend-analysis";

const API_BASE = "/trend";
type DatePreset = "3M" | "6M" | "1Y" | "custom";

const PRESETS = [
  { value: "3M", label: "3M", days: 90 },
  { value: "6M", label: "6M", days: 180 },
  { value: "1Y", label: "1Y", days: 365 },
  { value: "custom", label: "Custom" },
] as const satisfies ReadonlyArray<{ value: DatePreset; label: string; days?: number }>;

const SPEEDS = [0.5, 1, 2, 4] as const;
/** Same base pace as the mosaic timeline player: one observation every 2 s at 1×. */
const BASE_STEP_MS = 2000;
const HIDE_SCROLLBAR = "[scrollbar-width:none] [-ms-overflow-style:none] [&::-webkit-scrollbar]:hidden";
const OVERLAY_OPTIONS = [{ value: "cumulative", label: "Cumulative" }, { value: "progressive", label: "Progressive" }] as const satisfies ReadonlyArray<{ value: OverlayMode; label: string }>;

interface TrendAnalysisPanelProps { mapControllerRef: React.RefObject<MapController | null>; }
interface PanelState {
  locations: LocationInfo[]; selectedLocation: LocationInfo | null; startDate: string; endDate: string; datePreset: DatePreset;
  timeline: TrendTimelineResponse | null; selectedIndex: number; loading: boolean; error: string | null;
  playing: boolean; playbackSpeed: number; overlayMode: OverlayMode;
  imageryOpacity: number; imageryVisible: boolean; overlayOpacity: number; overlayVisible: boolean;
}

function isoDaysAgo(days: number): string { return new Date(Date.now() - days * 24 * 60 * 60 * 1000).toISOString().slice(0, 10); }
function todayIso(): string { return new Date().toISOString().slice(0, 10); }

const iconButton = "inline-flex h-8 w-8 items-center justify-center rounded-md border border-input bg-background text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-40";

/* ---------- Small building blocks ---------- */

function Segmented<T extends string | number>({ label, value, options, onChange }: { label: string; value: T; options: ReadonlyArray<{ value: T; label: string }>; onChange: (value: T) => void }) {
  return (
    <div role="radiogroup" aria-label={label} className="inline-flex w-full rounded-lg border border-input bg-muted/50 p-0.5">
      {options.map((option) => {
        const active = option.value === value;
        return (
          <button
            key={String(option.value)} type="button" role="radio" aria-checked={active} onClick={() => onChange(option.value)}
            className={`flex-1 rounded-md px-2.5 py-1.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${active ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground"}`}
          >{option.label}</button>
        );
      })}
    </div>
  );
}

function SectionTitle({ step, title, hint }: { step: number; title: string; hint?: string }) {
  return (
    <div className="flex items-start gap-2.5">
      <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-primary/15 text-xs font-semibold text-primary" aria-hidden="true">{step}</span>
      <div className="min-w-0">
        <h3 className="text-sm font-semibold leading-5">{title}</h3>
        {hint && <p className="text-xs leading-4 text-muted-foreground">{hint}</p>}
      </div>
    </div>
  );
}

function TrendMetric({ label, value, detail, accent = false, progress }: { label: string; value: string; detail?: string; accent?: boolean; progress?: number }) {
  return (
    <div className="min-w-0 rounded-lg border border-border/70 bg-background/55 px-3 py-2.5">
      <p className="text-xs font-medium leading-4 text-muted-foreground">{label}</p>
      <p className={`mt-1 whitespace-nowrap text-lg font-semibold tabular-nums ${accent ? "text-red-600 dark:text-red-300" : "text-foreground"}`}>{value}</p>
      {progress !== undefined && (
        <div className="mt-1.5 h-1 overflow-hidden rounded-full bg-muted" aria-hidden="true">
          <div className="h-full rounded-full bg-red-500" style={{ width: `${Math.max(progress > 0 ? 2 : 0, Math.min(100, progress))}%` }} />
        </div>
      )}
      {detail && <p className="mt-1 break-words text-xs leading-4 text-muted-foreground">{detail}</p>}
    </div>
  );
}

function TimelineSlider({ value, max, changepoints, label, valueText, onChange }: { value: number; max: number; changepoints: number[]; label: string; valueText: string; onChange: (value: number) => void }) {
  const percent = max > 0 ? (value / max) * 100 : 100;
  return (
    <div className="relative flex h-6 items-center">
      <div className="pointer-events-none absolute inset-x-0 h-1.5 rounded-full bg-muted" aria-hidden="true">
        <div className="h-full rounded-full bg-primary" style={{ width: `${percent}%` }} />
      </div>
      {max > 0 && changepoints.map((index) => (
        <span key={index} className="pointer-events-none absolute top-0 h-1.5 w-1.5 -translate-x-1/2 rotate-45 bg-amber-500" style={{ left: `${(index / max) * 100}%` }} aria-hidden="true" />
      ))}
      <input
        type="range" min={0} max={max} step={1} value={value} aria-label={label} aria-valuetext={valueText}
        onChange={(event) => onChange(Number(event.target.value))}
        className="relative h-6 w-full cursor-pointer appearance-none bg-transparent focus-visible:outline-none
          [&::-webkit-slider-runnable-track]:h-6 [&::-webkit-slider-runnable-track]:bg-transparent
          [&::-webkit-slider-thumb]:h-4 [&::-webkit-slider-thumb]:w-4 [&::-webkit-slider-thumb]:appearance-none [&::-webkit-slider-thumb]:rounded-full [&::-webkit-slider-thumb]:border-2 [&::-webkit-slider-thumb]:border-background [&::-webkit-slider-thumb]:bg-primary [&::-webkit-slider-thumb]:shadow [&::-webkit-slider-thumb]:ring-1 [&::-webkit-slider-thumb]:ring-primary/40 [&::-webkit-slider-thumb]:mt-1
          [&::-moz-range-track]:bg-transparent
          [&::-moz-range-thumb]:h-4 [&::-moz-range-thumb]:w-4 [&::-moz-range-thumb]:rounded-full [&::-moz-range-thumb]:border-2 [&::-moz-range-thumb]:border-background [&::-moz-range-thumb]:bg-primary
          focus-visible:[&::-webkit-slider-thumb]:ring-2 focus-visible:[&::-webkit-slider-thumb]:ring-ring"
      />
    </div>
  );
}

function LocationPicker({ locations, loading, selected, onSelect, onClear }: { locations: LocationInfo[]; loading: boolean; selected: LocationInfo | null; onSelect: (location: LocationInfo) => void; onClear: () => void }) {
  const listId = useId();
  const rootRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return q ? locations.filter((location) => location.location_name.toLowerCase().includes(q)) : locations;
  }, [locations, query]);

  useEffect(() => setActive(0), [query]);
  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => { if (!rootRef.current?.contains(event.target as Node)) setOpen(false); };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [open]);

  const choose = (location: LocationInfo) => { setQuery(""); setOpen(false); onSelect(location); };

  const onKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "ArrowDown") { event.preventDefault(); setOpen(true); setActive((i) => Math.min(filtered.length - 1, i + 1)); }
    else if (event.key === "ArrowUp") { event.preventDefault(); setActive((i) => Math.max(0, i - 1)); }
    else if (event.key === "Enter" && open && filtered[active]) { event.preventDefault(); event.stopPropagation(); choose(filtered[active]); }
    else if (event.key === "Escape") setOpen(false);
  };

  if (selected) {
    return (
      <div className="flex items-center gap-2 rounded-lg border border-primary/40 bg-primary/10 px-3 py-2">
        <Check className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-medium">{selected.location_name}</p>
          <p className="text-xs tabular-nums text-muted-foreground">{selected.center_lat.toFixed(4)}, {selected.center_lon.toFixed(4)}</p>
        </div>
        <button type="button" onClick={onClear} className="rounded-md px-2 py-1 text-xs font-medium text-muted-foreground hover:bg-background hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">Change</button>
      </div>
    );
  }

  return (
    <div ref={rootRef} className="relative">
      <div
        onClick={() => { inputRef.current?.focus(); setOpen(true); }}
        className="flex cursor-pointer items-center gap-2 rounded-lg border border-input bg-background px-3 py-2 focus-within:ring-2 focus-within:ring-ring"
      >
        <Search className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
        <input
          ref={inputRef}
          type="text" role="combobox" aria-expanded={open} aria-controls={listId} aria-autocomplete="list"
          aria-activedescendant={open && filtered[active] ? `${listId}-${filtered[active].location_id}` : undefined}
          aria-label="Search monitored places" placeholder={loading ? "Loading places…" : "Search or select a place"}
          value={query} onChange={(event) => { setQuery(event.target.value); setOpen(true); }}
          onFocus={() => setOpen(true)} onKeyDown={onKeyDown}
          className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-muted-foreground"
        />
        {query && <button type="button" aria-label="Clear search" onClick={(e) => { e.stopPropagation(); setQuery(""); inputRef.current?.focus(); }} className="rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground"><X className="h-3.5 w-3.5" /></button>}
        <button type="button" aria-label="Toggle places list" onClick={(e) => { e.stopPropagation(); setOpen((o) => !o); inputRef.current?.focus(); }} className="-me-1 rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground">
          <ChevronDown className={`h-4 w-4 transition-transform ${open ? "rotate-180" : ""}`} aria-hidden="true" />
        </button>
      </div>
      {open && (
        <ul id={listId} role="listbox" aria-label="Monitored places" className={`absolute left-0 right-0 top-full z-30 mt-1 max-h-64 overflow-y-auto ${HIDE_SCROLLBAR} rounded-lg border border-border bg-popover p-1 shadow-xl`}>
          {filtered.length ? filtered.map((location, index) => (
            <li
              key={location.location_id} id={`${listId}-${location.location_id}`} role="option" aria-selected={index === active}
              onPointerEnter={() => setActive(index)} onClick={() => choose(location)}
              className={`flex cursor-pointer items-center justify-between gap-2 rounded-md px-3 py-2 text-sm ${index === active ? "bg-accent text-accent-foreground" : ""}`}
            >
              <span className="flex min-w-0 items-center gap-2"><MapPin className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden="true" /><span className="truncate">{location.location_name}</span></span>
              <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{location.center_lat.toFixed(2)}, {location.center_lon.toFixed(2)}</span>
            </li>
          )) : <li className="p-3 text-center text-xs text-muted-foreground">{loading ? "Loading places…" : "No matching places"}</li>}
        </ul>
      )}
    </div>
  );
}

/* ---------- Panel ---------- */

export function TrendAnalysisPanel({ mapControllerRef }: TrendAnalysisPanelProps) {
  const panelRootRef = useRef<HTMLDivElement>(null);
  const abortRef = useRef<AbortController | null>(null);
  const [wideLayout, setWideLayout] = useState(false);
  const [placesLoading, setPlacesLoading] = useState(true);
  const [appliedKey, setAppliedKey] = useState<string | null>(null);
  const [state, setState] = useState<PanelState>({
    locations: [], selectedLocation: null, startDate: isoDaysAgo(365), endDate: todayIso(), datePreset: "1Y",
    timeline: null, selectedIndex: 0, loading: false, error: null,
    playing: false, playbackSpeed: 1, overlayMode: "cumulative",
    imageryOpacity: 1, imageryVisible: true, overlayOpacity: 0.9, overlayVisible: true,
  });
  const [mapState, setMapState] = useState<TrendMapLoadState>("idle");
  const [stepElapsed, setStepElapsed] = useState(false);

  useEffect(() => {
    const element = panelRootRef.current;
    if (!element) return;
    const updateLayout = () => setWideLayout(element.getBoundingClientRect().width >= 900);
    updateLayout();
    const observer = new ResizeObserver(updateLayout);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    fetch(`${API_BASE}/locations`, { signal: controller.signal })
      .then(async (response) => { if (!response.ok) throw new Error("Could not load places"); return (await response.json()) as LocationInfo[]; })
      .then((locations) => setState((current) => ({ ...current, locations })))
      .catch((error) => { if (error?.name !== "AbortError") setState((current) => ({ ...current, error: error instanceof Error ? error.message : "Could not load places" })); })
      .finally(() => { if (!controller.signal.aborted) setPlacesLoading(false); });
    return () => controller.abort();
  }, []);

  const rangeInvalid = state.startDate > state.endDate;
  const currentKey = state.selectedLocation ? `${state.selectedLocation.location_id}|${state.startDate}|${state.endDate}` : null;
  const filtersChanged = Boolean(state.timeline && currentKey !== appliedKey);

  const loadTimeline = useCallback(async () => {
    if (!state.selectedLocation) { setState((current) => ({ ...current, error: "Choose a place first." })); return; }
    if (state.startDate > state.endDate) { setState((current) => ({ ...current, error: "The start date must be on or before the end date." })); return; }
    abortRef.current?.abort();
    const controller = new AbortController(); abortRef.current = controller;
    const key = `${state.selectedLocation.location_id}|${state.startDate}|${state.endDate}`;
    setState((current) => ({ ...current, loading: true, playing: false, timeline: null, error: null }));
    try {
      const params = new URLSearchParams({ location_id: String(state.selectedLocation.location_id), start_date: state.startDate, end_date: state.endDate });
      const response = await fetch(`${API_BASE}/timeline?${params}`, { signal: controller.signal, cache: "no-store" });
      if (!response.ok) throw new Error((await response.text().catch(() => "")) || "Could not load trend timeline");
      const timeline = (await response.json()) as TrendTimelineResponse;
      if (controller.signal.aborted) return;
      // Default to start date image (frame 0) per requirements.
      setAppliedKey(key);
      setState((current) => ({ ...current, timeline, selectedIndex: 0, loading: false, error: null }));
    } catch (error) {
      if (controller.signal.aborted) return;
      setState((current) => ({ ...current, loading: false, error: error instanceof Error ? error.message : "Could not load trend timeline" }));
    }
  }, [state.endDate, state.selectedLocation, state.startDate]);

  useEffect(() => () => abortRef.current?.abort(), []);
  // The map component reports its own load state; forget it when it goes away so a stale "loading" can't block playback.
  useEffect(() => {
    if (!state.timeline) setMapState("idle");
  }, [state.timeline]);

  // Playback paces like the mosaic timeline player (one step per BASE_STEP_MS / speed) but, unlike a
  // plain timer, also waits for the current observation to finish loading so frames never get skipped.
  useEffect(() => {
    setStepElapsed(false);
    if (!state.playing) return;
    const timer = window.setTimeout(() => setStepElapsed(true), BASE_STEP_MS / state.playbackSpeed);
    return () => window.clearTimeout(timer);
  }, [state.playing, state.playbackSpeed, state.selectedIndex]);

  useEffect(() => {
    if (!state.playing || !stepElapsed || mapState === "loading") return;
    setState((current) => {
      const last = (current.timeline?.frames.length ?? 1) - 1;
      return current.selectedIndex >= last ? { ...current, playing: false } : { ...current, selectedIndex: current.selectedIndex + 1 };
    });
  }, [mapState, state.playing, stepElapsed]);

  const frame = state.timeline?.frames[state.selectedIndex] ?? null;
  const frameCount = state.timeline?.frames.length ?? 0;
  const changepointDates = useMemo(() => state.timeline?.changepoints.map((point) => point.date) ?? [], [state.timeline]);
  const stats = useMemo(() => state.timeline ? calculateTrendStats({
    location_id: state.timeline.location_id, location_name: state.timeline.location_name, start_date: state.timeline.start_date, end_date: state.timeline.end_date,
    total_area_sq_m: state.timeline.total_area_sq_m,
    data_points: state.timeline.frames.map((item) => ({ date: item.date, changed_area_percent: item.daily_change_percent, changed_area_sq_m: item.daily_change_area_sq_m, cumulative_changed_area_sq_m: item.cumulative_change_area_sq_m, change_count: item.change_count })),
    changepoints: state.timeline.changepoints, has_data: state.timeline.has_data, message: state.timeline.message,
  }) : null, [state.timeline]);
  const selectedIsChangepoint = Boolean(frame && changepointDates.includes(frame.date));

  const selectLocation = (location: LocationInfo) => setState((current) => ({ ...current, selectedLocation: location, timeline: null, selectedIndex: 0, playing: false, error: null }));
  const clearLocation = () => setState((current) => ({ ...current, selectedLocation: null, timeline: null, selectedIndex: 0, playing: false, error: null }));
  const reset = () => {
    abortRef.current?.abort();
    setState((current) => ({ ...current, selectedLocation: null, startDate: isoDaysAgo(365), endDate: todayIso(), datePreset: "1Y", timeline: null, selectedIndex: 0, playing: false, loading: false, error: null, imageryOpacity: 1, imageryVisible: true, overlayOpacity: 0.9, overlayVisible: true }));
  };
  const setPreset = (preset: DatePreset) => {
    const match = PRESETS.find((item) => item.value === preset);
    const days = match && "days" in match ? match.days : undefined;
    setState((current) => ({ ...current, ...(days ? { startDate: isoDaysAgo(days), endDate: todayIso() } : {}), datePreset: preset, error: null }));
  };
  const selectIndex = (index: number) => setState((current) => ({ ...current, selectedIndex: index, playing: false }));
  const togglePlaying = () => setState((current) => {
    const last = (current.timeline?.frames.length ?? 1) - 1;
    if (current.playing) return { ...current, playing: false };
    return { ...current, selectedIndex: current.selectedIndex >= last ? 0 : current.selectedIndex, playing: true };
  });
  const stepPlayback = (delta: number) => setState((current) => ({
    ...current,
    selectedIndex: Math.max(0, Math.min((current.timeline?.frames.length ?? 1) - 1, current.selectedIndex + delta)),
    playing: false,
  }));
    const jumpToDate = (date: string) => {
    const index = state.timeline?.frames.findIndex((item) => item.date === date) ?? -1;
    if (index >= 0) selectIndex(index);
  };

  const canApply = Boolean(state.selectedLocation) && !state.loading && !rangeInvalid;

  return (
    <div ref={panelRootRef} className="flex h-full w-full min-w-0 flex-col overflow-hidden bg-background text-foreground">
      <header className="shrink-0 border-b border-border bg-card/90 px-4 py-3">
        <div className="flex items-center justify-between gap-3">
          <div className="min-w-0">
            <h2 className="truncate text-lg font-semibold">Change trend</h2>
            <p className="text-xs text-muted-foreground">How detected changes evolve over time</p>
          </div>
          {state.timeline && (
            <span className="shrink-0 rounded-full border border-border bg-background px-2.5 py-1 text-xs font-medium text-muted-foreground">
              {frameCount} observation{frameCount === 1 ? "" : "s"}
            </span>
          )}
        </div>
      </header>

      <div className={`min-h-0 flex-1 ${wideLayout ? "flex flex-row overflow-hidden" : `overflow-y-auto ${HIDE_SCROLLBAR}`}`}>
        <aside className={wideLayout ? `w-[300px] shrink-0 space-y-6 overflow-y-auto ${HIDE_SCROLLBAR} border-r border-border bg-card/45 p-4 xl:w-[320px]` : "w-full space-y-6 border-b border-border bg-card/45 p-4"}>
          <form className="space-y-6" onSubmit={(event) => { event.preventDefault(); if (canApply) void loadTimeline(); }}>
            <section className="space-y-3" aria-label="Date range">
              <SectionTitle step={1} title="Date range" />
              <Segmented label="Date range preset" value={state.datePreset} options={PRESETS} onChange={setPreset} />
              <div className="grid grid-cols-2 gap-2">
                <div className="min-w-0 flex flex-col gap-1">
                  <span className="text-xs font-medium text-muted-foreground">From</span>
                  <DateInput
                    aria-label="From date"
                    value={state.startDate}
                    max={state.endDate || todayIso()}
                    onChange={(iso) => setState((current) => ({ ...current, startDate: iso, datePreset: "custom" }))}
                  />
                </div>
                <div className="min-w-0 flex flex-col gap-1">
                  <span className="text-xs font-medium text-muted-foreground">To</span>
                  <DateInput
                    aria-label="To date"
                    value={state.endDate}
                    min={state.startDate}
                    max={todayIso()}
                    onChange={(iso) => setState((current) => ({ ...current, endDate: iso, datePreset: "custom" }))}
                  />
                </div>
              </div>
              {rangeInvalid && <p role="alert" className="flex items-center gap-1.5 text-xs text-destructive"><AlertCircle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />Start date must be on or before the end date.</p>}
            </section>

            <section className="space-y-3" aria-label="Region">
              <SectionTitle step={2} title="Region" hint="Choose one monitored place." />
              <LocationPicker locations={state.locations} loading={placesLoading} selected={state.selectedLocation} onSelect={selectLocation} onClear={clearLocation} />
            </section>

            <div className="space-y-2">
              <div className="flex gap-2">
                <button type="button" onClick={reset} className="rounded-lg border border-input bg-background px-3 py-2 text-sm font-medium hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">Clear</button>
                <button
                  type="submit" disabled={!canApply}
                  className="inline-flex min-w-0 flex-1 items-center justify-center gap-2 rounded-lg bg-primary px-3 py-2 text-sm font-semibold text-primary-foreground transition-colors hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {state.loading ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> : <RefreshCw className="h-4 w-4" aria-hidden="true" />}
                  {state.loading ? "Loading…" : state.timeline ? "Update timeline" : "Load timeline"}
                </button>
              </div>
              <p className={`text-center text-xs ${filtersChanged ? "font-medium text-amber-700 dark:text-amber-300" : "text-muted-foreground"}`} role="status">
                {filtersChanged ? "Filters changed — update to refresh the graph." : state.timeline ? `${frameCount} observations loaded` : !state.selectedLocation ? "Choose a place to get started" : "Ready to load"}
              </p>
            </div>
          </form>

          {state.timeline && frame && (
            <section className="space-y-1.5 rounded-xl border border-border bg-background/70 p-3" aria-label="Timeline playback">
              <div className="flex items-center justify-between gap-2 text-sm">
                <span className="flex min-w-0 items-center gap-1.5 font-semibold tabular-nums">
                  {formatDate(frame.date)}
                  {mapState === "loading" && <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground" aria-label="Loading observation" />}
                </span>
                <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{state.selectedIndex + 1} / {frameCount}</span>
              </div>
              <TimelineSlider
                value={state.selectedIndex} max={Math.max(0, frameCount - 1)} label="Observation date" valueText={formatDate(frame.date)}
                changepoints={state.timeline.frames.flatMap((item, index) => changepointDates.includes(item.date) ? [index] : [])}
                onChange={selectIndex}
              />
              <div className="flex items-center gap-1.5">
                <button type="button" title="Previous observation" aria-label="Previous observation" onClick={() => stepPlayback(-1)} disabled={state.selectedIndex === 0} className={iconButton}><ChevronLeft className="h-4 w-4" /></button>
                <button type="button" onClick={togglePlaying} className="inline-flex h-8 min-w-0 flex-1 items-center justify-center gap-1.5 rounded-md bg-primary px-2 text-sm font-medium text-primary-foreground transition-colors hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
                  {state.playing ? <Pause className="h-4 w-4" aria-hidden="true" /> : <Play className="h-4 w-4" aria-hidden="true" />}{state.playing ? "Pause" : "Play"}
                </button>
                <button type="button" title="Next observation" aria-label="Next observation" onClick={() => stepPlayback(1)} disabled={state.selectedIndex >= frameCount - 1} className={iconButton}><ChevronRight className="h-4 w-4" /></button>
                <button
                  type="button" title="Playback speed — click to change" aria-label={`Playback speed ${state.playbackSpeed}×, click to change`}
                  onClick={() => setState((current) => ({ ...current, playbackSpeed: SPEEDS[(SPEEDS.indexOf(current.playbackSpeed as (typeof SPEEDS)[number]) + 1) % SPEEDS.length] }))}
                  className="inline-flex h-8 w-11 shrink-0 items-center justify-center rounded-md border border-input bg-background text-xs font-medium tabular-nums text-foreground transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                >{state.playbackSpeed}×</button>
              </div>
              <div title="Cumulative: all change detected up to this date. Progressive: only the new change on this date.">
                <Segmented label="Map change overlay" value={state.overlayMode} options={OVERLAY_OPTIONS} onChange={(mode) => setState((current) => ({ ...current, overlayMode: mode }))} />
              </div>

              <div className="mt-3 space-y-2 border-t border-border/70 pt-2.5">
                <div className="flex items-center justify-between text-xs font-semibold text-muted-foreground">
                  <span className="flex items-center gap-1.5"><Layers className="h-3.5 w-3.5 text-primary" />Layer properties</span>
                </div>
                
                {/* Satellite Imagery Layer */}
                <div className="space-y-1.5 rounded-lg border border-border/60 bg-muted/30 p-2 text-xs">
                  <div className="flex items-center justify-between">
                    <span className="font-medium text-foreground">Satellite imagery</span>
                    <button
                      type="button"
                      title={state.imageryVisible ? "Hide imagery" : "Show imagery"}
                      aria-label={state.imageryVisible ? "Hide imagery" : "Show imagery"}
                      onClick={() => setState((current) => ({ ...current, imageryVisible: !current.imageryVisible }))}
                      className="inline-flex h-7 w-7 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground"
                    >
                      {state.imageryVisible ? <Eye className="h-3.5 w-3.5 text-primary" /> : <EyeOff className="h-3.5 w-3.5 text-muted-foreground" />}
                    </button>
                  </div>
                  <div className="flex items-center gap-2">
                    <span className="text-[10px] text-muted-foreground w-11">Opacity</span>
                    <input
                      type="range"
                      min={0}
                      max={100}
                      value={Math.round(state.imageryOpacity * 100)}
                      onChange={(e) => setState((current) => ({ ...current, imageryOpacity: Number(e.target.value) / 100 }))}
                      className="h-1.5 flex-1 cursor-pointer accent-primary"
                      aria-label="Satellite imagery opacity"
                    />
                    <span className="w-8 text-end text-[10px] tabular-nums text-muted-foreground">{Math.round(state.imageryOpacity * 100)}%</span>
                  </div>
                </div>

                {/* Change Detection Overlay Layer */}
                <div className="space-y-1.5 rounded-lg border border-border/60 bg-muted/30 p-2 text-xs">
                  <div className="flex items-center justify-between">
                    <span className="flex items-center gap-1.5 font-medium text-foreground">
                      <span className="h-2 w-2 rounded-full bg-red-500" aria-hidden="true" />
                      Change overlay
                    </span>
                    <button
                      type="button"
                      title={state.overlayVisible ? "Hide change overlay" : "Show change overlay"}
                      aria-label={state.overlayVisible ? "Hide change overlay" : "Show change overlay"}
                      onClick={() => setState((current) => ({ ...current, overlayVisible: !current.overlayVisible }))}
                      className="inline-flex h-7 w-7 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground"
                    >
                      {state.overlayVisible ? <Eye className="h-3.5 w-3.5 text-primary" /> : <EyeOff className="h-3.5 w-3.5 text-muted-foreground" />}
                    </button>
                  </div>
                  <div className="flex items-center gap-2">
                    <span className="text-[10px] text-muted-foreground w-11">Opacity</span>
                    <input
                      type="range"
                      min={0}
                      max={100}
                      value={Math.round(state.overlayOpacity * 100)}
                      onChange={(e) => setState((current) => ({ ...current, overlayOpacity: Number(e.target.value) / 100 }))}
                      className="h-1.5 flex-1 cursor-pointer accent-primary"
                      aria-label="Change overlay opacity"
                    />
                    <span className="w-8 text-end text-[10px] tabular-nums text-muted-foreground">{Math.round(state.overlayOpacity * 100)}%</span>
                  </div>
                </div>
              </div>
            </section>
          )}
        </aside>

        <main className={wideLayout ? `min-h-0 min-w-0 flex-1 overflow-y-auto ${HIDE_SCROLLBAR} p-4 sm:p-5` : "min-w-0 p-4 pb-8 sm:p-5"}>
          <div className="mx-auto max-w-[1400px] space-y-4">
            {state.error && (
              <div role="alert" className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-xs text-destructive">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
                <p className="min-w-0 flex-1 break-words">{state.error}</p>
                <button type="button" aria-label="Dismiss error" onClick={() => setState((current) => ({ ...current, error: null }))} className="rounded p-0.5 hover:bg-destructive/15"><X className="h-3.5 w-3.5" /></button>
              </div>
            )}

            {state.loading && (
              <div className="space-y-4" aria-busy="true" aria-live="polite">
                <div className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin text-primary" aria-hidden="true" />Preparing imagery timeline…</div>
                <div className="h-80 animate-pulse rounded-xl border border-border bg-muted/40" />
                <div className="grid grid-cols-2 gap-2 xl:grid-cols-4">{[0, 1, 2, 3].map((i) => <div key={i} className="h-20 animate-pulse rounded-lg border border-border bg-muted/40" />)}</div>
              </div>
            )}

            {!state.loading && state.timeline && frameCount > 0 && (
              <>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex min-w-0 items-center gap-1.5 text-primary"><MapPin className="h-3.5 w-3.5 shrink-0" aria-hidden="true" /><p className="truncate text-sm font-medium">{state.timeline.location_name}</p></div>
                  <p className="text-xs tabular-nums text-muted-foreground">{formatDate(state.timeline.start_date)} → {formatDate(state.timeline.end_date)}</p>
                </div>

                {stats && (
                  <section aria-label="Trend summary" className="rounded-xl border border-border bg-card p-3 shadow-sm">
                    <div className="mb-2">
                      <h3 className="text-sm font-semibold">Period summary</h3>
                      <p className="mt-0.5 text-xs text-muted-foreground">Daily detections are summed; the footprint is de-duplicated across the period.</p>
                    </div>
                    <div className={`grid gap-2 ${wideLayout ? "grid-cols-2 xl:grid-cols-4" : "grid-cols-1 sm:grid-cols-2"}`}>
                      <TrendMetric label="Monitored area" value={formatAreaKm2(stats.total_area)} detail="Total area analyzed" />
                      <TrendMetric label="Unique footprint" value={formatAreaKm2(stats.unique_changed_area)} detail={`${stats.unique_change_percent.toFixed(2)}% of monitored area`} progress={stats.unique_change_percent} accent />
                      <TrendMetric label="Daily detections" value={formatAreaKm2(stats.total_changed_area)} detail={`${stats.overall_change_percent.toFixed(2)}% · sum of comparisons`} accent />
                      <TrendMetric
                        label="Changepoints" value={String(state.timeline.changepoints.length)}
                        detail={state.timeline.changepoints.length ? `${selectedIsChangepoint ? "Selected date is a changepoint" : "None on selected date"}` : "None detected in period"}
                      />
                    </div>
                  </section>
                )}

                <TrendGraph frames={state.timeline.frames} selectedIndex={state.selectedIndex} changepointDates={changepointDates} onSelect={selectIndex} />

                {frame && (
                  <section aria-label="Selected observation" className="rounded-xl border border-border bg-card p-3 shadow-sm">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="min-w-0">
                        <h3 className="text-sm font-semibold">{formatDate(frame.date)}</h3>
                        <p className="text-xs text-muted-foreground">{frame.change_count} detected feature{frame.change_count === 1 ? "" : "s"}{frame.before_date ? ` · compared with ${formatDate(frame.before_date)}` : ""}</p>
                      </div>
                      {selectedIsChangepoint && <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-xs font-medium text-amber-700 dark:text-amber-300">◆ Changepoint</span>}
                    </div>
                    <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
                      <TrendMetric label="Relative" value={formatAreaKm2(frame.daily_change_area_sq_m)} detail={frame.daily_change_area_sq_m > 0 || frame.change_count > 0 ? "Detected on this date" : "No new change detected on this date"} accent />
                      <TrendMetric label="Total Changes Till Date" value={formatAreaKm2(frame.cumulative_change_area_sq_m)} detail="Unique area changed since the start of the selected period" accent />
                    </div>
                  </section>
                )}

                {state.timeline.changepoints.length > 0 && (
                  <section aria-label="Changepoints" className="rounded-xl border border-border bg-card p-3 shadow-sm">
                    <h3 className="text-sm font-semibold">Changepoints</h3>
                    <p className="mt-0.5 text-xs text-muted-foreground">Dates when the change pattern shifted. Select a date to view the corresponding changes.</p>
                    <ul className="mt-2 flex flex-wrap gap-1.5">
                      {[...state.timeline.changepoints].sort((a, b) => a.date.localeCompare(b.date)).map((point) => {
                        const active = frame?.date === point.date;
                        return (
                          <li key={point.date}>
                            <button
                              type="button" onClick={() => jumpToDate(point.date)} aria-pressed={active}
                              title={`Severity ${(point.severity * 100).toFixed(0)}%`}
                              className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs font-medium tabular-nums transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${active ? "border-amber-500/60 bg-amber-500/15" : "border-border bg-background hover:bg-muted"}`}
                            >
                              <span className="text-amber-500" aria-hidden="true">◆</span>{formatDate(point.date)}
                              <span className="text-xs font-normal text-muted-foreground">{(point.severity * 100).toFixed(0)}%</span>
                            </button>
                          </li>
                        );
                      })}
                    </ul>
                  </section>
                )}
              </>
            )}

            {!state.loading && state.timeline && frameCount === 0 && (
              <div className="flex min-h-64 items-center justify-center rounded-xl border border-dashed border-border p-8 text-center">
                <div><p className="text-sm font-semibold">No observations in this period</p><p className="mt-1 text-xs text-muted-foreground">Choose a wider date range or another place.</p></div>
              </div>
            )}

            {!state.loading && !state.timeline && (
              <div className="flex min-h-64 items-center justify-center rounded-xl border border-dashed border-border p-8 text-center">
                <div className="max-w-xs">
                  <MapPin className="mx-auto h-6 w-6 text-muted-foreground" aria-hidden="true" />
                  <p className="mt-2 text-sm font-semibold">{state.selectedLocation ? `Ready to analyse ${state.selectedLocation.location_name}` : "Pick a place to see its trend"}</p>
                  <p className="mt-1 text-xs text-muted-foreground">{state.selectedLocation ? "Press “Load timeline” to chart change over the selected dates." : "Set a date range and choose a monitored place, then load the timeline."}</p>
                </div>
              </div>
            )}
          </div>
        </main>
      </div>

      {state.timeline && frame && state.selectedLocation && (
        <TrendMapTimeline
          mapControllerRef={mapControllerRef} locationId={state.selectedLocation.location_id} locationName={state.timeline.location_name}
          periodStart={state.timeline.start_date} frame={frame} frames={state.timeline.frames} selectedIndex={state.selectedIndex}
          playing={state.playing} overlayMode={state.overlayMode}
          imageryOpacity={state.imageryOpacity} imageryVisible={state.imageryVisible}
          overlayOpacity={state.overlayOpacity} overlayVisible={state.overlayVisible}
          onLoadStateChange={setMapState}
        />
      )}
    </div>
  );
}
