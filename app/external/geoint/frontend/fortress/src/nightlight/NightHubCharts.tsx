/**
 * Intelligence Hub interactive SVG charts, built in the same real-pixel SVG style as medium resolution's `TrendGraph`:
 * ResizeObserver layout, nice gridlines, hover tooltips, click-to-filter, PNG download (`downloadChartPng`), and expand modal.
 */
import { Download, Maximize2, X } from "lucide-react";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { downloadChartPng } from "@/lib/chart-export";
import type { ActivityRow, RankingRow, ScatterLevel, ScatterPoint } from "./api";
import { LEVEL_META, THREAT_LEVELS, logPos, logScale, niceLinearScale } from "./dashboard-logic";
import { compact, dayText, radianceText } from "./logic";

const HIDE_SCROLLBAR = "[scrollbar-width:none] [-ms-overflow-style:none] [&::-webkit-scrollbar]:hidden";
const TOOL_BTN = "inline-flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-wait disabled:opacity-60";

function ChartFrame({
  title,
  subtitle,
  legend,
  exportName,
  svgRef,
  width,
  height,
  expanded,
  onExpandedChange,
  children,
}: {
  title: string;
  subtitle: string;
  legend?: React.ReactNode;
  exportName: string;
  svgRef: React.RefObject<SVGSVGElement | null>;
  width: number;
  height: number;
  expanded: boolean;
  onExpandedChange: (v: boolean) => void;
  children: React.ReactNode;
}) {
  const [exporting, setExporting] = useState(false);
  const [exportErr, setExportErr] = useState<string | null>(null);

  useEffect(() => {
    if (!expanded) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onExpandedChange(false); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [expanded, onExpandedChange]);

  const downloadPng = async () => {
    if (!svgRef.current) return;
    setExporting(true);
    setExportErr(null);
    try {
      await downloadChartPng(svgRef.current, width, height, `${exportName}-${new Date().toISOString().slice(0, 10)}.png`, 2);
    } catch {
      setExportErr("Could not export chart as PNG.");
    } finally {
      setExporting(false);
    }
  };

  const section = (
    <section
      aria-label={title}
      className={expanded ? "flex h-full min-h-0 flex-col rounded-xl border border-border bg-card p-4 shadow-2xl sm:p-5" : "rounded-xl border border-border bg-card p-4 shadow-sm"}
    >
      <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="text-sm font-semibold">{title}</h3>
          <p className="mt-0.5 text-xs text-muted-foreground">{subtitle}</p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {legend}
          <button type="button" title="Download as PNG" aria-label={exporting ? "Preparing graph PNG" : `Download ${title} as PNG`} onClick={() => void downloadPng()} disabled={exporting} className={TOOL_BTN}>
            <Download className="h-4 w-4" aria-hidden="true" />
          </button>
          <button type="button" title={expanded ? "Close expanded graph" : "Expand graph"} aria-label={expanded ? "Close expanded graph" : `Expand ${title}`} onClick={() => onExpandedChange(!expanded)} className={TOOL_BTN}>
            {expanded ? <X className="h-4 w-4" aria-hidden="true" /> : <Maximize2 className="h-4 w-4" aria-hidden="true" />}
          </button>
        </div>
      </div>
      {exportErr && <p role="alert" className="mb-2 rounded-md border border-destructive/30 bg-destructive/10 px-2.5 py-1.5 text-xs text-destructive">{exportErr}</p>}
      {children}
    </section>
  );

  if (!expanded) return section;
  return createPortal(
    <div role="dialog" aria-modal="true" aria-label={title} className="fixed inset-0 z-[100] flex bg-background/80 p-3 backdrop-blur-sm sm:p-6" onMouseDown={(e) => { if (e.target === e.currentTarget) onExpandedChange(false); }}>
      <div className="mx-auto flex h-full w-full max-w-[1400px] flex-col">{section}</div>
    </div>,
    document.body,
  );
}

function useContainerWidth(ref: React.RefObject<HTMLDivElement | null>, dep: unknown, initial = 520): number {
  const [width, setWidth] = useState(initial);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => { if (el.clientWidth > 0) setWidth(el.clientWidth); };
    measure();
    const o = new ResizeObserver(measure);
    o.observe(el);
    return () => o.disconnect();
  }, [ref, dep]);
  return width;
}

/* ------------------------------------------------------------------------- 1. Usual vs Peak Scatter Plot (log-log) */
export function UsualVsPeakScatterChart({
  points,
  selectedRegionId,
  onSelectRegion,
}: {
  points: ScatterPoint[];
  selectedRegionId: number | null;
  onSelectRegion: (regionId: number | null) => void;
}) {
  const frameRef = useRef<HTMLDivElement>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [hover, setHover] = useState<number | null>(null);
  const width = useContainerWidth(frameRef, expanded, 560);

  const g = useMemo(() => {
    const W = Math.max(320, Math.round(width));
    const H = expanded ? 500 : W < 460 ? 280 : 320;
    const padL = 58, padR = 20, padT = 26, padB = 46;
    return { W, H, padL, padR, padT, padB, innerW: W - padL - padR, innerH: H - padT - padB };
  }, [width, expanded]);

  const xScale = useMemo(() => logScale(points.map((p) => p.usual_nw), 0.5, 50), [points]);
  const yScale = useMemo(() => logScale(points.map((p) => p.peak_nw), 1, 100), [points]);

  const px = useCallback((v: number) => g.padL + logPos(v, xScale.minExp, xScale.maxExp, g.innerW), [g, xScale]);
  const py = useCallback((v: number) => g.padT + g.innerH - logPos(v, yScale.minExp, yScale.maxExp, g.innerH), [g, yScale]);

  const diagLine = useCallback((mult: number) => {
    const lo = Math.max(10 ** xScale.minExp, (10 ** yScale.minExp) / mult);
    const hi = Math.min(10 ** xScale.maxExp, (10 ** yScale.maxExp) / mult);
    if (lo >= hi) return null;
    return { x1: px(lo), y1: py(lo * mult), x2: px(hi), y2: py(hi * mult) };
  }, [xScale, yScale, px, py]);

  const hp = hover !== null ? points[hover] ?? null : null;
  const tipX = hp ? (px(hp.usual_nw) / g.W) * 100 : 0;

  const legend = (
    <div className="mr-1 flex flex-wrap items-center gap-2.5 text-[11px] text-muted-foreground">
      {(["NORMAL", ...THREAT_LEVELS] as ScatterLevel[]).map((lvl) => (
        <span key={lvl} className="inline-flex items-center gap-1">
          <span className="h-2 w-2 rounded-full" style={{ background: LEVEL_META[lvl].color }} />
          {LEVEL_META[lvl].label}
        </span>
      ))}
    </div>
  );

  return (
    <ChartFrame
      title="Usual brightness vs detected peak (log-log)"
      subtitle="Each dot is a region. Above the 2× line indicates elevated peaks; click a dot to filter the register."
      legend={legend}
      exportName="nightlight-usual-vs-peak-scatter"
      svgRef={svgRef}
      width={g.W}
      height={g.H}
      expanded={expanded}
      onExpandedChange={setExpanded}
    >
      {!points.length ? (
        <p className="rounded-lg border border-dashed p-8 text-center text-xs text-muted-foreground">No measured region statistics yet. Register or reprocess nights to populate the scatter plot.</p>
      ) : (
        <div ref={frameRef} className={`${expanded ? `min-h-0 flex-1 overflow-y-auto ${HIDE_SCROLLBAR}` : "overflow-hidden"} rounded-lg border border-border/80 bg-background/70`}>
          <div className="relative">
            <svg ref={svgRef} viewBox={`0 0 ${g.W} ${g.H}`} className="block w-full select-none">
              <text x={g.padL} y={16} fill="currentColor" opacity="0.65" fontSize="11" fontWeight="600">Detected peak (nW/cm²/sr)</text>

              {yScale.ticks.map((t) => (
                <g key={`y-${t}`}>
                  <line x1={g.padL} x2={g.W - g.padR} y1={py(t)} y2={py(t)} stroke="currentColor" opacity="0.1" strokeDasharray="2 4" />
                  <text x={g.padL - 8} y={py(t) + 3.5} textAnchor="end" fill="currentColor" opacity="0.65" fontSize="10">{compact(t)}</text>
                </g>
              ))}
              {xScale.ticks.map((t) => (
                <g key={`x-${t}`}>
                  <line x1={px(t)} x2={px(t)} y1={g.padT} y2={g.padT + g.innerH} stroke="currentColor" opacity="0.1" strokeDasharray="2 4" />
                  <text x={px(t)} y={g.padT + g.innerH + 16} textAnchor="middle" fill="currentColor" opacity="0.65" fontSize="10">{compact(t)}</text>
                </g>
              ))}

              {([1, 2, 5] as const).map((mult) => {
                const seg = diagLine(mult);
                if (!seg) return null;
                return (
                  <g key={mult}>
                    <line x1={seg.x1} y1={seg.y1} x2={seg.x2} y2={seg.y2} stroke="currentColor" opacity={mult === 1 ? 0.28 : 0.16} strokeDasharray={mult === 1 ? undefined : "4 4"} />
                    <text x={seg.x2 - 4} y={seg.y2 + 12} textAnchor="end" fill="currentColor" opacity="0.45" fontSize="9.5">{mult}×</text>
                  </g>
                );
              })}

              {points.map((p, i) => {
                const cx = px(p.usual_nw);
                const cy = py(p.peak_nw);
                const isSel = selectedRegionId === p.region_id;
                const isHov = hover === i;
                const c = LEVEL_META[p.level].color;
                return (
                  <circle
                    key={p.region_id}
                    cx={cx}
                    cy={cy}
                    r={isSel || isHov ? 7.5 : p.level === "NORMAL" ? 4.5 : 6}
                    fill={c}
                    fillOpacity={selectedRegionId && !isSel ? 0.3 : 0.88}
                    stroke={isSel ? "#ffffff" : "var(--background, #0f172a)"}
                    strokeWidth={isSel ? 2.5 : 1.5}
                    className="cursor-pointer transition-all"
                    onPointerEnter={() => setHover(i)}
                    onPointerLeave={() => setHover(null)}
                    onClick={() => onSelectRegion(isSel ? null : p.region_id)}
                  />
                );
              })}

              <text x={g.padL + g.innerW / 2} y={g.H - 8} textAnchor="middle" fill="currentColor" opacity="0.65" fontSize="11" fontWeight="600">Usual baseline brightness (nW/cm²/sr)</text>
            </svg>
            {hp && (
              <div
                role="tooltip"
                className="pointer-events-none absolute top-4 z-10 w-56 rounded-lg border border-border bg-popover/95 p-2.5 text-xs shadow-xl backdrop-blur-sm"
                style={{ left: `${tipX}%`, transform: `translateX(${tipX > 62 ? "calc(-100% - 12px)" : "12px"})` }}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate font-semibold">{hp.name}</span>
                  <span className="rounded px-1.5 py-0.5 text-[10px] font-semibold text-white" style={{ background: LEVEL_META[hp.level].color }}>{LEVEL_META[hp.level].label}</span>
                </div>
                <dl className="mt-1.5 space-y-0.5 text-[11px]">
                  <div className="flex justify-between"><dt className="text-muted-foreground">Usual baseline</dt><dd className="font-medium tabular-nums">{radianceText(hp.usual_nw)} nW</dd></div>
                  <div className="flex justify-between"><dt className="text-muted-foreground">Detected peak</dt><dd className="font-medium tabular-nums">{radianceText(hp.peak_nw)} nW</dd></div>
                  <div className="flex justify-between"><dt className="text-muted-foreground">Latest mean</dt><dd className="font-medium tabular-nums">{radianceText(hp.latest_mean_nw)} nW</dd></div>
                  <div className="flex justify-between"><dt className="text-muted-foreground">Latest night</dt><dd className="tabular-nums">{dayText(hp.latest_date)}</dd></div>
                </dl>
              </div>
            )}
          </div>
        </div>
      )}
    </ChartFrame>
  );
}

/* ------------------------------------------------------------------------- 2. Region Ranking (Stacked Horizontal Bars) */
export function RegionRankingChart({
  rows,
  selectedRegionId,
  onSelectRegion,
}: {
  rows: RankingRow[];
  selectedRegionId: number | null;
  onSelectRegion: (regionId: number | null) => void;
}) {
  const frameRef = useRef<HTMLDivElement>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [hover, setHover] = useState<number | null>(null);
  const width = useContainerWidth(frameRef, expanded, 480);

  const shown = useMemo(() => rows.slice(0, expanded ? 20 : 10), [rows, expanded]);
  const scale = useMemo(() => niceLinearScale(Math.max(1, ...shown.map((r) => r.total)), 4), [shown]);

  const g = useMemo(() => {
    const W = Math.max(300, Math.round(width));
    const rowH = 26;
    const padL = 128, padR = 24, padT = 20, padB = 30;
    const innerH = Math.max(120, shown.length * rowH);
    return { W, H: padT + innerH + padB, padL, padR, padT, padB, rowH, innerW: W - padL - padR, innerH };
  }, [width, shown.length]);

  const hr = hover !== null ? shown[hover] ?? null : null;

  return (
    <ChartFrame
      title="Region ranking"
      subtitle="Alerts stacked by threat level. Click a sector to filter."
      exportName="nightlight-region-ranking"
      svgRef={svgRef}
      width={g.W}
      height={g.H}
      expanded={expanded}
      onExpandedChange={setExpanded}
    >
      {!shown.length ? (
        <p className="rounded-lg border border-dashed p-8 text-center text-xs text-muted-foreground">No alerts recorded across watched regions yet.</p>
      ) : (
        <div ref={frameRef} className={`${expanded ? `min-h-0 flex-1 overflow-y-auto ${HIDE_SCROLLBAR}` : "overflow-hidden"} rounded-lg border border-border/80 bg-background/70`}>
          <div className="relative">
            <svg ref={svgRef} viewBox={`0 0 ${g.W} ${g.H}`} className="block w-full select-none">
              {scale.ticks.map((t) => {
                const x = g.padL + (t / scale.max) * g.innerW;
                return (
                  <g key={t}>
                    <line x1={x} x2={x} y1={g.padT} y2={g.padT + g.innerH} stroke="currentColor" opacity="0.12" strokeDasharray="2 4" />
                    <text x={x} y={g.padT + g.innerH + 16} textAnchor="middle" fill="currentColor" opacity="0.65" fontSize="10">{t}</text>
                  </g>
                );
              })}

              {shown.map((r, idx) => {
                const y = g.padT + idx * g.rowH + 4;
                const barH = g.rowH - 8;
                const isSel = selectedRegionId === r.region_id;
                let curX = g.padL;
                const segments = (["BLACKOUT", "FLOOD", "HIGH", "AVERAGE", "INFO"] as const).map((lvl) => {
                  const count = r[lvl.toLowerCase() as "info" | "average" | "high" | "blackout" | "flood"];
                  const w = (count / scale.max) * g.innerW;
                  const seg = { lvl, x: curX, w, color: LEVEL_META[lvl].color };
                  curX += w;
                  return seg;
                });
                return (
                  <g
                    key={r.region_id}
                    className="cursor-pointer"
                    opacity={selectedRegionId && !isSel ? 0.35 : 1}
                    onPointerEnter={() => setHover(idx)}
                    onPointerLeave={() => setHover(null)}
                    onClick={() => onSelectRegion(isSel ? null : r.region_id)}
                  >
                    <text x={g.padL - 8} y={y + barH / 2 + 3.5} textAnchor="end" fill="currentColor" opacity={isSel ? 1 : 0.85} fontSize="11" fontWeight={isSel ? 700 : 500}>
                      {r.name.length > 16 ? `${r.name.slice(0, 15)}…` : r.name}
                    </text>
                    <rect x={g.padL} y={y} width={g.innerW} height={barH} rx="3" fill="currentColor" opacity="0.04" />
                    {segments.map((s) => s.w > 0 && (
                      <rect key={s.lvl} x={s.x} y={y} width={Math.max(2, s.w)} height={barH} fill={s.color} />
                    ))}
                    <text x={Math.min(g.W - 6, curX + 6)} y={y + barH / 2 + 3.5} fill="currentColor" opacity="0.7" fontSize="10.5" fontWeight="600">{r.total}</text>
                  </g>
                );
              })}
            </svg>
            {hr && hover !== null && (
              <div className="pointer-events-none absolute right-3 top-3 z-10 w-48 rounded-lg border border-border bg-popover/95 p-2.5 text-xs shadow-xl backdrop-blur-sm">
                <p className="truncate font-semibold">{hr.name}</p>
                <p className="text-[11px] text-muted-foreground">{hr.total} alert{hr.total === 1 ? "" : "s"} · worst {hr.worst_level}</p>
                <div className="mt-1.5 grid grid-cols-2 gap-x-2 gap-y-0.5 text-[11px]">
                  {THREAT_LEVELS.map((lvl) => {
                    const c = hr[lvl.toLowerCase() as "info" | "average" | "high" | "blackout" | "flood"];
                    return c > 0 ? <span key={lvl} className="flex items-center justify-between"><span>{lvl}</span><b className="tabular-nums">{c}</b></span> : null;
                  })}
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </ChartFrame>
  );
}

/* ------------------------------------------------------------------------- 3. Per-Night Activity Chart */
export function NightActivityChart({
  rows,
  selectedNight,
  onSelectNight,
}: {
  rows: ActivityRow[];
  selectedNight: string | null;
  onSelectNight: (date: string | null) => void;
}) {
  const frameRef = useRef<HTMLDivElement>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [hover, setHover] = useState<number | null>(null);
  const width = useContainerWidth(frameRef, expanded, 480);

  const scale = useMemo(() => niceLinearScale(Math.max(1, ...rows.map((r) => r.new + r.escalated + r.faded)), 4), [rows]);
  const g = useMemo(() => {
    const W = Math.max(300, Math.round(width));
    const H = expanded ? 440 : 260;
    const padL = 44, padR = 16, padT = 24, padB = 52;
    return { W, H, padL, padR, padT, padB, innerW: W - padL - padR, innerH: H - padT - padB };
  }, [width, expanded]);

  const count = rows.length;
  const barSlot = count > 0 ? g.innerW / count : g.innerW;
  const barW = Math.max(4, Math.min(28, barSlot * 0.65));
  const labelStep = Math.max(1, Math.ceil(count / Math.max(3, Math.floor(g.innerW / 68))));
  const hr = hover !== null ? rows[hover] ?? null : null;
  const tipX = hover !== null && count > 0 ? ((g.padL + (hover + 0.5) * barSlot) / g.W) * 100 : 0;

  const legend = (
    <div className="mr-1 flex flex-wrap items-center gap-2.5 text-[11px] text-muted-foreground">
      <span className="inline-flex items-center gap-1"><span className="h-2 w-2 rounded-sm bg-amber-500" />New</span>
      <span className="inline-flex items-center gap-1"><span className="h-2 w-2 rounded-sm bg-red-500" />Escalated</span>
      <span className="inline-flex items-center gap-1"><span className="h-2 w-2 rounded-sm bg-emerald-500" />Faded</span>
    </div>
  );

  return (
    <ChartFrame
      title="Per-night activity"
      subtitle="New, escalated, and faded alerts by night. Click a bar to filter."
      legend={legend}
      exportName="nightlight-per-night-activity"
      svgRef={svgRef}
      width={g.W}
      height={g.H}
      expanded={expanded}
      onExpandedChange={setExpanded}
    >
      {!count ? (
        <p className="rounded-lg border border-dashed p-8 text-center text-xs text-muted-foreground">No night activity available yet.</p>
      ) : (
        <div ref={frameRef} className={`${expanded ? `min-h-0 flex-1 overflow-y-auto ${HIDE_SCROLLBAR}` : "overflow-hidden"} rounded-lg border border-border/80 bg-background/70`}>
          <div className="relative">
            <svg ref={svgRef} viewBox={`0 0 ${g.W} ${g.H}`} className="block w-full select-none">
              <text x={g.padL} y={15} fill="currentColor" opacity="0.65" fontSize="11" fontWeight="600">Events</text>
              {scale.ticks.map((t) => {
                const y = g.padT + g.innerH - (t / scale.max) * g.innerH;
                return (
                  <g key={t}>
                    <line x1={g.padL} x2={g.W - g.padR} y1={y} y2={y} stroke="currentColor" opacity={t === 0 ? 0.3 : 0.12} strokeDasharray={t === 0 ? undefined : "2 4"} />
                    <text x={g.padL - 8} y={y + 3.5} textAnchor="end" fill="currentColor" opacity="0.65" fontSize="10">{t}</text>
                  </g>
                );
              })}

              {rows.map((r, i) => {
                const cx = g.padL + (i + 0.5) * barSlot;
                const x = cx - barW / 2;
                const isSel = selectedNight === r.date;
                const parts = [
                  { key: "new", val: r.new, color: "#f59e0b" },
                  { key: "escalated", val: r.escalated, color: "#ef4444" },
                  { key: "faded", val: r.faded, color: "#10b981" },
                ];
                let topY = g.padT + g.innerH;
                return (
                  <g
                    key={r.date}
                    className="cursor-pointer"
                    opacity={selectedNight && !isSel ? 0.35 : 1}
                    onPointerEnter={() => setHover(i)}
                    onPointerLeave={() => setHover(null)}
                    onClick={() => onSelectNight(isSel ? null : r.date)}
                  >
                    <rect x={g.padL + i * barSlot} y={g.padT} width={barSlot} height={g.innerH} fill="transparent" />
                    {parts.map((pt) => {
                      if (pt.val <= 0) return null;
                      const h = (pt.val / scale.max) * g.innerH;
                      topY -= h;
                      return <rect key={pt.key} x={x} y={topY} width={barW} height={Math.max(2, h)} fill={pt.color} rx="1.5" />;
                    })}
                    {(i % labelStep === 0 || isSel) && (
                      <text x={cx} y={g.padT + g.innerH + 16} textAnchor="end" transform={`rotate(-28 ${cx} ${g.padT + g.innerH + 16})`} fill="currentColor" opacity={isSel ? 1 : 0.65} fontSize="10" fontWeight={isSel ? 700 : 400}>
                        {dayText(r.date)}
                      </text>
                    )}
                  </g>
                );
              })}
            </svg>
            {hr && hover !== null && (
              <div
                role="tooltip"
                className="pointer-events-none absolute top-4 z-10 w-44 rounded-lg border border-border bg-popover/95 p-2.5 text-xs shadow-xl backdrop-blur-sm"
                style={{ left: `${tipX}%`, transform: `translateX(${tipX > 62 ? "calc(-100% - 10px)" : "10px"})` }}
              >
                <p className="font-semibold">{dayText(hr.date)}</p>
                <dl className="mt-1 space-y-0.5 text-[11px]">
                  <div className="flex justify-between"><dt className="text-muted-foreground">New</dt><dd className="font-semibold tabular-nums">{hr.new}</dd></div>
                  <div className="flex justify-between"><dt className="text-muted-foreground">Escalated</dt><dd className="font-semibold tabular-nums">{hr.escalated}</dd></div>
                  <div className="flex justify-between"><dt className="text-muted-foreground">Faded</dt><dd className="font-semibold tabular-nums">{hr.faded}</dd></div>
                </dl>
              </div>
            )}
          </div>
        </div>
      )}
    </ChartFrame>
  );
}
