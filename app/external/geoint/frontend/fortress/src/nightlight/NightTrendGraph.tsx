/**
 * The night-light trend graph, drawn the way the satellite "Change trend" graph is (real-pixel layout, gridlines with nice ticks, rotated date labels, a card with a title and a hint): the chosen
 * metric of a region night by night. Click anywhere to jump to that night, arrow keys step, hover shows the night. A night with no measurement is a gap in the line, not a zero.
 */
import { Download, Maximize2, X } from "lucide-react";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { downloadChartPng } from "@/lib/chart-export";
import type { ManualTrend, Point } from "./api";
import { METRICS, compact, dayText, type MetricId } from "./logic";

const AMBER = "#f59e0b";
const CYAN = "#22d3ee";
const HIDE_SCROLLBAR = "[scrollbar-width:none] [-ms-overflow-style:none] [&::-webkit-scrollbar]:hidden";

function niceScale(maxValue: number, tickCount = 5): { max: number; ticks: number[] } {
  const rough = maxValue / tickCount;
  const magnitude = 10 ** Math.floor(Math.log10(rough));
  const residual = rough / magnitude;
  const step = (residual <= 1 ? 1 : residual <= 2 ? 2 : residual <= 2.5 ? 2.5 : residual <= 5 ? 5 : 10) * magnitude;
  const count = Math.max(1, Math.ceil(maxValue / step - 1e-9));
  return { max: step * count, ticks: Array.from({ length: count + 1 }, (_, i) => step * i) };
}

interface Layout { W: number; H: number; padL: number; padR: number; padT: number; padB: number; innerW: number; innerH: number }
function makeLayout(width: number, expanded: boolean): Layout {
  const W = Math.max(300, Math.round(width));
  const compactW = W < 520;
  const H = compactW ? 280 : expanded ? 520 : 340;
  const padL = compactW ? 52 : 72, padR = compactW ? 14 : 24, padT = 36, padB = compactW ? 58 : 62;
  return { W, H, padL, padR, padT, padB, innerW: W - padL - padR, innerH: H - padT - padB };
}

export function NightTrendGraph({
  points,
  selected,
  onSelect,
  metric,
  onMetric,
  manualTrend,
}: {
  points: Point[];
  selected: string;
  onSelect: (date: string) => void;
  metric: MetricId;
  onMetric: (m: MetricId) => void;
  manualTrend?: ManualTrend | null;
}) {
  const frame = useRef<HTMLDivElement>(null);
  const svg = useRef<SVGSVGElement>(null);
  const [width, setWidth] = useState(380);
  const [hover, setHover] = useState<number | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [exporting, setExporting] = useState(false);
  const m = METRICS.find((x) => x.id === metric) ?? METRICS[0];
  const g = useMemo(() => makeLayout(width, expanded), [width, expanded]);
  const values = useMemo(() => points.map((p) => (m.pick(p) as number | null)), [points, m]);
  const manualValues = useMemo(() => {
    if (!manualTrend || (metric !== "mean" && metric !== "median")) return points.map(() => null as number | null);
    const ptMap = new Map(manualTrend.points.map((p) => [p.date, p.value]));
    const baseMs = points.length ? Date.parse(`${points[0].date}T00:00:00Z`) : 0;
    return points.map((p) => {
      if (ptMap.has(p.date)) return ptMap.get(p.date)!;
      if (manualTrend.baseline_nw !== null && manualTrend.baseline_nw !== undefined) {
        const dDays = (Date.parse(`${p.date}T00:00:00Z`) - baseMs) / 86_400_000;
        return Math.max(0, manualTrend.baseline_nw + (manualTrend.slope_nw_per_day || 0) * dDays);
      }
      return null;
    });
  }, [manualTrend, points, metric]);
  const scale = useMemo(
    () => niceScale(Math.max(1e-6, ...[...values, ...manualValues].filter((v): v is number => v !== null && v !== undefined))),
    [values, manualValues],
  );
  const count = points.length;
  const index = Math.max(0, points.findIndex((p) => p.date === selected));
  const x = (i: number) => g.padL + (count <= 1 ? g.innerW / 2 : (i / (count - 1)) * g.innerW);
  const y = (v: number) => g.padT + g.innerH - (v / scale.max) * g.innerH;
  const labelStep = Math.max(1, Math.ceil(count / Math.max(3, Math.floor(g.innerW / 80))));

  useEffect(() => {
    const el = frame.current;
    if (!el) return;
    const measure = () => setWidth(el.clientWidth);
    measure();
    const o = new ResizeObserver(measure);
    o.observe(el);
    return () => o.disconnect();
  }, [expanded]);
  useEffect(() => { if (!expanded) return; const k = (e: KeyboardEvent) => { if (e.key === "Escape") setExpanded(false); }; document.addEventListener("keydown", k); return () => document.removeEventListener("keydown", k); }, [expanded]);

  const fromPointer = useCallback((e: React.PointerEvent | React.MouseEvent): number | null => {
    const r = svg.current?.getBoundingClientRect();
    if (!r || !count) return null;
    const px = ((e.clientX - r.left) / r.width) * g.W;
    return Math.round(Math.max(0, Math.min(1, (px - g.padL) / g.innerW)) * Math.max(0, count - 1));
  }, [count, g]);
  const pick = (i: number) => { const p = points[Math.max(0, Math.min(count - 1, i))]; if (p) onSelect(p.date); };
  const downloadPng = async () => {
    if (!svg.current || !count) return;
    setExporting(true);
    try {
      const first = points[0].date.replaceAll("-", "");
      const last = points[count - 1].date.replaceAll("-", "");
      await downloadChartPng(svg.current, g.W, g.H, `nightlight-trend-${metric}-${first}-${last}.png`, 2);
    } finally {
      setExporting(false);
    }
  };
  const onKey = (e: React.KeyboardEvent) => {
    if (!count) return;
    const go = (i: number) => { e.preventDefault(); pick(i); };
    if (e.key === "ArrowLeft" || e.key === "ArrowDown") go(index - 1);
    else if (e.key === "ArrowRight" || e.key === "ArrowUp") go(index + 1);
    else if (e.key === "Home") go(0);
    else if (e.key === "End") go(count - 1);
  };

  let line = "", pen = false;
  values.forEach((v, i) => { if (v === null || v === undefined) { pen = false; return; } line += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)} `; pen = true; });
  let manualLine = "", mPen = false;
  manualValues.forEach((v, i) => { if (v === null || v === undefined) { mPen = false; return; } manualLine += `${mPen ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)} `; mPen = true; });
  const hp = hover !== null ? points[hover] : null;
  const hManual = hover !== null ? manualValues[hover] : null;
  const tipX = hover !== null ? (x(hover) / g.W) * 100 : 0;

  const card = (
    <section aria-label="Light trend" className={expanded ? "flex h-full min-h-0 flex-col rounded-xl border border-border bg-card p-4 shadow-2xl" : "rounded-xl border border-border bg-card p-3 shadow-sm"}>
      <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="text-sm font-semibold">Light trend</h3>
          <p className="mt-0.5 text-xs text-muted-foreground">Click anywhere on the graph to jump to that night. Use ← → to step.</p>
        </div>
        <div className="flex items-center gap-1.5">
          <select aria-label="Metric" className="h-8 rounded-md border border-input bg-background px-1.5 text-xs" value={metric} onChange={(e) => onMetric(e.target.value as MetricId)}>{METRICS.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}</select>
          <button type="button" title="Download as PNG" aria-label={exporting ? "Preparing graph PNG" : "Download graph as PNG"} onClick={() => void downloadPng()} disabled={exporting || !count}
            className="inline-flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50">
            <Download className="h-4 w-4" aria-hidden="true" />
          </button>
          <button type="button" title={expanded ? "Close expanded graph" : "Expand graph"} aria-label={expanded ? "Close expanded graph" : "Expand graph"} onClick={() => setExpanded((v) => !v)}
            className="inline-flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
            {expanded ? <X className="h-4 w-4" aria-hidden="true" /> : <Maximize2 className="h-4 w-4" aria-hidden="true" />}
          </button>
        </div>
      </div>
      {!count ? <p className="rounded-lg border border-dashed p-6 text-center text-xs text-muted-foreground">No night measured for this region yet.</p> : (
        <div ref={frame} className={`${expanded ? `min-h-0 flex-1 overflow-y-auto ${HIDE_SCROLLBAR}` : "overflow-hidden"} rounded-lg border border-border/80 bg-background/70`}>
          <div className="relative">
            <svg ref={svg} viewBox={`0 0 ${g.W} ${g.H}`} className="block w-full touch-pan-y select-none rounded-lg outline-none focus-visible:ring-2 focus-visible:ring-ring" tabIndex={0} role="slider"
              aria-label={`${m.label} by night`} aria-valuemin={0} aria-valuemax={Math.max(0, count - 1)} aria-valuenow={index} aria-valuetext={`${dayText(selected)}, ${compact(values[index])} ${m.unit}`} onKeyDown={onKey}>
              <text x={g.padL} y={22} fill="currentColor" opacity="0.7" fontSize="12" fontWeight="600">{m.label} ({m.unit})</text>
              {scale.ticks.map((t) => (
                <g key={t}>
                  <line x1={g.padL} x2={g.padL + g.innerW} y1={y(t)} y2={y(t)} stroke="currentColor" opacity={t === 0 ? 0.35 : 0.12} strokeDasharray={t === 0 ? undefined : "3 4"} />
                  <text x={g.padL - 8} y={y(t) + 4} textAnchor="end" fill="currentColor" opacity="0.7" fontSize="11">{compact(t)}</text>
                </g>))}
              {count > 0 && <line x1={x(index)} x2={x(index)} y1={g.padT} y2={g.padT + g.innerH} stroke={AMBER} strokeWidth="1.25" strokeDasharray="4 4" opacity="0.8" />}
              <rect x={g.padL} y={g.padT} width={g.innerW} height={g.innerH} fill="transparent" style={{ cursor: "pointer" }}
                onClick={(e) => { const i = fromPointer(e); if (i !== null) pick(i); }} onPointerMove={(e) => setHover(fromPointer(e))} onPointerLeave={() => setHover(null)} />
              <path d={line.trim()} fill="none" stroke="hsl(var(--primary))" strokeWidth="2.5" strokeLinejoin="round" strokeLinecap="round" pointerEvents="none" />
              {manualLine && <path d={manualLine.trim()} fill="none" stroke={CYAN} strokeWidth="2" strokeDasharray="5 4" strokeLinejoin="round" strokeLinecap="round" pointerEvents="none" />}
              {points.map((p, i) => {
                const mv = manualValues[i];
                if (mv === null || mv === undefined) return null;
                return <circle key={`m-${p.date}`} cx={x(i)} cy={y(mv)} r={2.5} fill={CYAN} pointerEvents="none" />;
              })}
              {points.map((p, i) => { const v = values[i]; if (v === null || v === undefined) return null; const on = i === index; return (
                <circle key={p.date} cx={x(i)} cy={y(v)} r={on ? 5.5 : count <= 40 ? 3 : 0} fill={on ? AMBER : "var(--background, #0f172a)"} stroke={on ? AMBER : "hsl(var(--primary))"} strokeWidth={on ? 2.5 : 1.5} pointerEvents="none" />); })}
              {points.map((p, i) => (i % labelStep === 0 || i === index) && (
                <text key={`l-${p.date}`} x={x(i)} y={g.padT + g.innerH + 18} textAnchor="end" transform={`rotate(-28 ${x(i)} ${g.padT + g.innerH + 18})`} fill="currentColor" opacity={i === index ? 0.95 : 0.65} fontSize="11" fontWeight={i === index ? 700 : 400}>{dayText(p.date)}</text>))}
              <text x={g.padL + g.innerW / 2} y={g.H - 8} textAnchor="middle" fill="currentColor" opacity="0.7" fontSize="12" fontWeight="600">Night</text>
            </svg>
            {hp && hover !== null && (
              <div className="pointer-events-none absolute top-8 z-10 rounded-md border border-border bg-popover px-2.5 py-1.5 text-xs shadow-lg" style={{ left: `${tipX}%`, transform: tipX > 60 ? "translateX(calc(-100% - 10px))" : "translateX(10px)" }}>
                <p className="font-semibold">{dayText(hp.date)}</p>
                <p className="tabular-nums text-muted-foreground">Obs: {compact(values[hover])} {m.unit}</p>
                {hManual !== null && hManual !== undefined && (
                  <p className="tabular-nums text-cyan-400">Manual: {compact(hManual)} {m.unit}</p>
                )}
              </div>)}
          </div>
        </div>)}
    </section>
  );
  return expanded ? <div className="fixed inset-0 z-[80] flex bg-background/80 p-6 backdrop-blur-sm" role="dialog" aria-modal="true" aria-label="Light trend">{card}</div> : card;
}
