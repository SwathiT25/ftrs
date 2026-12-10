import { Download, Maximize2, X } from "lucide-react";
import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { downloadChartPng } from "@/lib/chart-export";
import type { TrendTimelineFrame } from "../../types/trend-analysis";
import { formatDate } from "../../lib/trend-analysis";

interface TrendGraphProps {
  frames: TrendTimelineFrame[];
  selectedIndex: number;
  changepointDates?: string[];
  onSelect: (index: number) => void;
}

interface Layout { W: number; H: number; padL: number; padR: number; padT: number; padB: number; innerW: number; innerH: number }

/** The chart is laid out in real pixels, so text stays readable at any width and never needs a horizontal scrollbar. */
function makeLayout(width: number, expanded: boolean): Layout {
  const W = Math.max(320, Math.round(width));
  const compact = W < 520;
  const H = compact ? 300 : expanded ? 520 : 380;
  const padL = compact ? 56 : 80, padR = compact ? 16 : 28, padT = 40, padB = compact ? 60 : 64;
  return { W, H, padL, padR, padT, padB, innerW: W - padL - padR, innerH: H - padT - padB };
}

const HIDE_SCROLLBAR = "[scrollbar-width:none] [-ms-overflow-style:none] [&::-webkit-scrollbar]:hidden";
const RED = "#ef4444";
const AMBER = "#f59e0b";

function km2(areaSqM: number): number {
  return Math.max(0, areaSqM || 0) / 1_000_000;
}

function areaText(value: number): string {
  return `${value < 1 ? value.toFixed(4) : value.toFixed(3)} sq. Km`;
}

function axisText(value: number, step: number): string {
  if (value === 0) return "0";
  const decimals = step >= 1 ? 0 : Math.min(4, Math.max(1, Math.ceil(-Math.log10(step))));
  return value.toFixed(decimals);
}

/** Round the axis to a "nice" ceiling with evenly spaced ticks. */
function niceScale(maxValue: number, tickCount = 5): { max: number; step: number; ticks: number[] } {
  const rough = maxValue / tickCount;
  const magnitude = 10 ** Math.floor(Math.log10(rough));
  const residual = rough / magnitude;
  const step = (residual <= 1 ? 1 : residual <= 2 ? 2 : residual <= 2.5 ? 2.5 : residual <= 5 ? 5 : 10) * magnitude;
  const count = Math.max(1, Math.ceil(maxValue / step - 1e-9));
  return { max: step * count, step, ticks: Array.from({ length: count + 1 }, (_, i) => step * i) };
}

function xFor(index: number, count: number, g: Layout): number {
  return g.padL + (count <= 1 ? g.innerW / 2 : (index / (count - 1)) * g.innerW);
}

function yFor(value: number, maxValue: number, g: Layout): number {
  return g.padT + g.innerH - (value / maxValue) * g.innerH;
}

function linePath(values: number[], maxValue: number, g: Layout): string {
  return values.map((value, index) => `${index ? "L" : "M"}${xFor(index, values.length, g).toFixed(1)},${yFor(value, maxValue, g).toFixed(1)}`).join("");
}

function areaPath(values: number[], maxValue: number, g: Layout): string {
  if (!values.length) return "";
  const baseline = g.padT + g.innerH;
  return `${linePath(values, maxValue, g)}L${xFor(values.length - 1, values.length, g).toFixed(1)},${baseline}L${xFor(0, values.length, g).toFixed(1)},${baseline}Z`;
}

export function TrendGraph({ frames, selectedIndex, changepointDates = [], onSelect }: TrendGraphProps) {
  const svgRef = useRef<SVGSVGElement>(null);
  const frameRef = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(800);
  const gradientId = useId().replace(/:/g, "");
  const [hover, setHover] = useState<number | null>(null);
  const [expanded, setExpanded] = useState(false);
  const g = useMemo(() => makeLayout(width, expanded), [width, expanded]);
  const [exporting, setExporting] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const daily = useMemo(() => frames.map((frame) => km2(frame.daily_change_area_sq_m)), [frames]);
  const cumulative = useMemo(() => frames.map((frame) => km2(frame.cumulative_change_area_sq_m)), [frames]);
  const scale = useMemo(() => niceScale(Math.max(0.000001, ...daily, ...cumulative)), [daily, cumulative]);
  const changepointSet = useMemo(() => new Set(changepointDates), [changepointDates]);
  const count = frames.length;
  const selected = frames[selectedIndex] ?? null;
  const labelStep = Math.max(1, Math.ceil(count / Math.max(3, Math.floor(g.innerW / 96))));
  const showAllPoints = count <= 40;
  const hoverFrame = hover !== null ? frames[hover] ?? null : null;

  useEffect(() => setHover(null), [frames]);

  useEffect(() => {
    const element = frameRef.current;
    if (!element) return;
    const measure = () => setWidth(element.clientWidth);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [expanded]);

  useEffect(() => {
    if (!expanded) return;
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") setExpanded(false); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [expanded]);

  const indexFromPointer = useCallback((event: React.PointerEvent | React.MouseEvent) => {
    const rect = svgRef.current?.getBoundingClientRect();
    if (!rect || !count) return null;
    const x = ((event.clientX - rect.left) / rect.width) * g.W;
    const ratio = Math.max(0, Math.min(1, (x - g.padL) / g.innerW));
    return Math.round(ratio * Math.max(0, count - 1));
  }, [count, g]);

  const onPlotClick = (event: React.MouseEvent) => {
    const index = indexFromPointer(event);
    if (index !== null) onSelect(index);
  };

  const onKeyDown = (event: React.KeyboardEvent) => {
    if (!count) return;
    const move = (index: number) => { event.preventDefault(); onSelect(Math.max(0, Math.min(count - 1, index))); };
    switch (event.key) {
      case "ArrowLeft": case "ArrowDown": return move(selectedIndex - 1);
      case "ArrowRight": case "ArrowUp": return move(selectedIndex + 1);
      case "PageDown": return move(selectedIndex - 5);
      case "PageUp": return move(selectedIndex + 5);
      case "Home": return move(0);
      case "End": return move(count - 1);
    }
  };

  const downloadPng = async () => {
    if (!svgRef.current || !count) return;
    setExporting(true);
    setActionError(null);
    try {
      const first = formatDate(frames[0].date).replaceAll("-", "");
      const last = formatDate(frames[count - 1].date).replaceAll("-", "");
      await downloadChartPng(svgRef.current, g.W, g.H, `geoint-change-trend-${first}-${last}.png`, 2);
    } catch {
      setActionError("Could not export the graph as PNG. Please try again.");
    } finally {
      setExporting(false);
    }
  };

  const toolButton = "inline-flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-wait disabled:opacity-60";
  const tooltipX = hover !== null ? (xFor(hover, count, g) / g.W) * 100 : 0;
  const flip = tooltipX > 60;
  const hoverIsChangepoint = hoverFrame ? changepointSet.has(hoverFrame.date) : false;
  const selectedIsChangepoint = selected ? changepointSet.has(selected.date) : false;
  const selectedDaily = daily[selectedIndex] ?? 0;
  const selectedCumulative = cumulative[selectedIndex] ?? 0;

  const section = (
    <section
      aria-labelledby="trend-graph-title"
      className={expanded ? "flex h-full min-h-0 flex-col rounded-xl border border-border bg-card p-4 shadow-2xl sm:p-5" : "rounded-xl border border-border bg-card p-4 shadow-sm sm:p-5"}
    >
      <div className="mb-3 flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 id="trend-graph-title" className="text-base font-semibold">Change trend</h3>
          <p className="mt-0.5 text-xs text-muted-foreground">Click anywhere on the graph to jump to that date. Use ← → to step.</p>
        </div>
        <div className="flex items-center gap-1">
          <div className="mr-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
            <span className="inline-flex items-center gap-1.5"><svg width="20" height="8" aria-hidden="true"><line x1="0" x2="20" y1="4" y2="4" stroke={RED} strokeWidth="3" strokeLinecap="round" /></svg>Cumulative</span>
            <span className="inline-flex items-center gap-1.5"><svg width="20" height="8" aria-hidden="true"><line x1="0" x2="20" y1="4" y2="4" stroke={RED} strokeWidth="2.5" strokeDasharray="5 3" opacity="0.8" /></svg>Relative</span>
            {changepointDates.length > 0 && <span className="inline-flex items-center gap-1.5"><svg width="10" height="10" aria-hidden="true"><path d="M5 0 10 5 5 10 0 5Z" fill={AMBER} /></svg>Changepoint</span>}
          </div>
          <button type="button" title="Download as PNG" aria-label={exporting ? "Preparing graph PNG" : "Download graph as PNG"} onClick={() => void downloadPng()} disabled={exporting} className={toolButton}>
            <Download className="h-4 w-4" aria-hidden="true" />
          </button>
          <button type="button" title={expanded ? "Close expanded graph" : "Expand graph"} aria-label={expanded ? "Close expanded graph" : "Expand graph"} onClick={() => setExpanded((value) => !value)} className={toolButton}>
            {expanded ? <X className="h-4 w-4" aria-hidden="true" /> : <Maximize2 className="h-4 w-4" aria-hidden="true" />}
          </button>
        </div>
      </div>

      {actionError && <p role="alert" className="mb-2 rounded-md border border-destructive/30 bg-destructive/10 px-2.5 py-2 text-xs text-destructive">{actionError}</p>}

      <div ref={frameRef} className={`${expanded ? `min-h-0 flex-1 overflow-y-auto ${HIDE_SCROLLBAR}` : "overflow-hidden"} rounded-lg border border-border/80 bg-background/70`}>
        <div className="relative">
          <svg
            ref={svgRef}
            viewBox={`0 0 ${g.W} ${g.H}`}
            className="block w-full touch-pan-y select-none rounded-lg outline-none focus-visible:ring-2 focus-visible:ring-ring"
            style={{ fontFamily: "inherit" }}
            tabIndex={0}
            role="slider"
            aria-label="Change trend by observation date"
            aria-description="Arrow keys move between observations."
            aria-valuemin={0}
            aria-valuemax={Math.max(0, count - 1)}
            aria-valuenow={selectedIndex}
            aria-valuetext={selected ? `${formatDate(selected.date)}, relative ${areaText(selectedDaily)}, total change ${areaText(selectedCumulative)}` : undefined}
            onKeyDown={onKeyDown}
          >
            <defs>
              <linearGradient id={`${gradientId}-fill`} x1="0" x2="0" y1="0" y2="1">
                <stop offset="0%" stopColor={RED} stopOpacity="0.22" />
                <stop offset="100%" stopColor={RED} stopOpacity="0" />
              </linearGradient>
            </defs>

            <text x={g.padL} y={22} fill="currentColor" opacity="0.7" fontSize="12" fontWeight="600">Changed area (sq. Km)</text>

            {scale.ticks.map((tick) => {
              const y = yFor(tick, scale.max, g);
              return (
                <g key={tick}>
                  <line x1={g.padL} x2={g.W - g.padR} y1={y} y2={y} stroke="currentColor" opacity={tick === 0 ? 0.3 : 0.1} strokeDasharray={tick === 0 ? undefined : "2 4"} />
                  <text x={g.padL - 10} y={y + 4} textAnchor="end" fill="currentColor" opacity="0.65" fontSize="11">{axisText(tick, scale.step)}</text>
                </g>
              );
            })}

            {frames.map((frame, index) => changepointSet.has(frame.date) && (
              <line key={`cp-${frame.date}`} x1={xFor(index, count, g)} x2={xFor(index, count, g)} y1={g.padT} y2={g.padT + g.innerH} stroke={AMBER} strokeWidth="1.25" strokeDasharray="4 4" opacity="0.7" pointerEvents="none" />
            ))}

            {hover !== null && hover !== selectedIndex && (
              <line x1={xFor(hover, count, g)} x2={xFor(hover, count, g)} y1={g.padT} y2={g.padT + g.innerH} stroke="currentColor" opacity="0.25" strokeDasharray="3 3" pointerEvents="none" />
            )}
            {selected && (
              <line x1={xFor(selectedIndex, count, g)} x2={xFor(selectedIndex, count, g)} y1={g.padT} y2={g.padT + g.innerH} stroke={RED} strokeWidth="1.5" opacity="0.5" pointerEvents="none" />
            )}

            <path d={areaPath(cumulative, scale.max, g)} fill={`url(#${gradientId}-fill)`} pointerEvents="none" />
            <path d={linePath(cumulative, scale.max, g)} fill="none" stroke={RED} strokeWidth="3" strokeLinejoin="round" strokeLinecap="round" pointerEvents="none" />
            <path d={linePath(daily, scale.max, g)} fill="none" stroke={RED} strokeWidth="2.5" strokeDasharray="6 4" strokeLinejoin="round" strokeLinecap="round" opacity="0.85" pointerEvents="none" />

            {frames.map((frame, index) => {
              const isSelected = index === selectedIndex;
              const isHover = index === hover;
              if (!showAllPoints && !isSelected && !isHover) return null;
              const x = xFor(index, count, g);
              const emphasize = isSelected || isHover;
              return (
                <g key={`pt-${frame.date}-${index}`} pointerEvents="none">
                  <circle cx={x} cy={yFor(cumulative[index], scale.max, g)} r={emphasize ? 6 : 3.5} fill={RED} stroke="var(--background, #0f172a)" strokeWidth={emphasize ? 2.5 : 1.5} />
                  <circle cx={x} cy={yFor(daily[index], scale.max, g)} r={emphasize ? 5.5 : 3} fill="var(--background, #0f172a)" stroke={RED} strokeWidth={emphasize ? 2.5 : 1.5} opacity={emphasize ? 1 : 0.8} />
                </g>
              );
            })}

            {frames.map((frame, index) => {
              const isSelected = index === selectedIndex;
              if (index % labelStep !== 0 && !isSelected && index !== count - 1) return null;
              if (!isSelected && Math.abs(index - selectedIndex) * (g.innerW / Math.max(1, count - 1)) < 60) return null;
              const x = xFor(index, count, g);
              const y = g.padT + g.innerH + 22;
              return (
                <text key={`lb-${frame.date}-${index}`} x={x} y={y} textAnchor="end" transform={`rotate(-28 ${x} ${y})`} fill="currentColor" opacity={isSelected ? 0.95 : 0.65} fontSize="11" fontWeight={isSelected ? 600 : 400} pointerEvents="none">{formatDate(frame.date)}</text>
              );
            })}
            <text x={g.padL + g.innerW / 2} y={g.H - 8} textAnchor="middle" fill="currentColor" opacity="0.7" fontSize="12" fontWeight="600">Observation date</text>

            <rect
              x={g.padL} y={g.padT - 4} width={g.innerW} height={g.innerH + 8} fill="transparent" className="cursor-pointer"
              onPointerMove={(event) => setHover(indexFromPointer(event))}
              onPointerLeave={() => setHover(null)}
              onClick={onPlotClick}
            />

            {frames.map((frame, index) => changepointSet.has(frame.date) && (
              <path
                key={`cpm-${frame.date}`}
                d={`M${xFor(index, count, g)},${g.padT - 14} l7,7 l-7,7 l-7,-7Z`}
                fill={AMBER} stroke="var(--background, #0f172a)" strokeWidth="1.5" className="cursor-pointer"
                onClick={(event) => { event.stopPropagation(); onSelect(index); }}
              >
                <title>{`${formatDate(frame.date)} · changepoint`}</title>
              </path>
            ))}
          </svg>

          {hoverFrame && hover !== null && (
            <div
              role="tooltip"
              className="pointer-events-none absolute top-10 z-10 w-56 rounded-lg border border-border bg-popover/95 p-2.5 text-xs shadow-xl backdrop-blur-sm"
              style={{ left: `${tooltipX}%`, transform: `translateX(${flip ? "calc(-100% - 12px)" : "12px"})` }}
            >
              <p className="font-semibold text-foreground">{formatDate(hoverFrame.date)}</p>
              {hoverFrame.before_date && <p className="text-muted-foreground">vs {formatDate(hoverFrame.before_date)}</p>}
              <dl className="mt-2 space-y-1">
                <div className="flex items-center justify-between gap-2"><dt className="flex items-center gap-1.5 text-muted-foreground"><i className="h-2 w-2 rounded-full border border-red-500" />Relative</dt><dd className="font-semibold tabular-nums">{areaText(daily[hover] ?? 0)}</dd></div>
                <div className="flex items-center justify-between gap-2"><dt className="flex items-center gap-1.5 text-muted-foreground"><i className="h-2 w-2 rounded-full bg-red-500" />Total Change</dt><dd className="font-semibold tabular-nums">{areaText(cumulative[hover] ?? 0)}</dd></div>
                <div className="flex items-center justify-between gap-2"><dt className="text-muted-foreground">Features</dt><dd className="font-semibold tabular-nums">{hoverFrame.change_count}</dd></div>
              </dl>
              {hoverIsChangepoint && <p className="mt-2 rounded bg-amber-500/10 px-1.5 py-1 font-medium text-amber-700 dark:text-amber-300">◆ Changepoint</p>}
            </div>
          )}
        </div>
      </div>

      {selected && (
        <div className="mt-3 flex flex-wrap items-center justify-between gap-x-4 gap-y-1 rounded-lg border border-border bg-muted/40 px-3 py-2 text-xs" role="status" aria-live="polite">
          <span className="font-semibold text-foreground">
            {formatDate(selected.date)}
            {selectedIsChangepoint && <span className="ml-2 font-medium text-amber-700 dark:text-amber-300">◆ changepoint</span>}
          </span>
          <span className="text-muted-foreground">
            Relative <span className="font-semibold tabular-nums text-foreground">{areaText(selectedDaily)}</span>
            {" · "}Total Change <span className="font-semibold tabular-nums text-foreground">{areaText(selectedCumulative)}</span>
            {" · "}{selected.change_count} feature{selected.change_count === 1 ? "" : "s"}
          </span>
        </div>
      )}
    </section>
  );

  if (!expanded) return section;
  return createPortal(
    <div
      role="dialog" aria-modal="true" aria-label="Expanded change trend graph"
      className="fixed inset-0 z-[100] flex bg-background/80 p-3 backdrop-blur-sm sm:p-6"
      onMouseDown={(event) => { if (event.target === event.currentTarget) setExpanded(false); }}
    >
      <div className="mx-auto flex h-full w-full max-w-[1500px] flex-col">{section}</div>
    </div>,
    document.body,
  );
}
