import * as React from "react";
import { createPortal } from "react-dom";
import type { FigureInfo } from "./types";
import { IconChevronLeft, IconChevronRight, IconClose, IconFit, IconZoomIn, IconZoomOut } from "./icons";

interface Props {
  figures: FigureInfo[];
  index: number;
  assetBase: string;
  onClose: () => void;
  onIndex: (i: number) => void;
}
interface View { scale: number; x: number; y: number }

const clamp = (v: number, a: number, b: number) => Math.min(b, Math.max(a, v));

/** Full-window image viewer: fit-to-window by default, wheel / buttons / double-click to zoom, drag to pan, arrows to browse. */
export function Lightbox({ figures, index, assetBase, onClose, onIndex }: Props) {
  const fig = figures[index];
  const stageRef = React.useRef<HTMLDivElement | null>(null);
  const rootRef = React.useRef<HTMLDivElement | null>(null);
  const [view, setView] = React.useState<View>({ scale: 1, x: 0, y: 0 });
  const [fitScale, setFitScale] = React.useState(1);
  const [loaded, setLoaded] = React.useState(false);
  const drag = React.useRef<{ px: number; py: number; x: number; y: number } | null>(null);
  const [dragging, setDragging] = React.useState(false);

  const stageSize = () => {
    const r = stageRef.current!.getBoundingClientRect();
    return { w: r.width, h: r.height, left: r.left, top: r.top };
  };
  const calcFit = React.useCallback(() => {
    if (!stageRef.current) return 1;
    const { w, h } = stageSize();
    return Math.min((w - 24) / fig.w, (h - 24) / fig.h);
  }, [fig.w, fig.h]);

  const clampView = React.useCallback((v: View): View => {
    const { w, h } = stageSize();
    const iw = fig.w * v.scale, ih = fig.h * v.scale;
    const mx = Math.max(0, (iw - w) / 2), my = Math.max(0, (ih - h) / 2);
    return { scale: v.scale, x: clamp(v.x, -mx, mx), y: clamp(v.y, -my, my) };
  }, [fig.w, fig.h]);

  // fit on open / figure change / resize (keeps "fit" state across resizes)
  const wasFit = React.useRef(true);
  React.useLayoutEffect(() => {
    const f = calcFit();
    setFitScale(f);
    setView({ scale: f, x: 0, y: 0 });
    wasFit.current = true;
    setLoaded(false);
  }, [index, calcFit]);
  React.useEffect(() => {
    const onResize = () => {
      const f = calcFit();
      setFitScale(f);
      setView((v) => (wasFit.current ? { scale: f, x: 0, y: 0 } : clampView({ ...v, scale: Math.max(v.scale, f) })));
    };
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, [calcFit, clampView]);

  const maxScale = Math.max(4, fitScale * 4);
  const zoomTo = (target: number, cx?: number, cy?: number) => {
    setView((v) => {
      const s2 = clamp(target, fitScale, maxScale);
      const { w, h, left, top } = stageSize();
      const px = (cx ?? left + w / 2) - (left + w / 2);
      const py = (cy ?? top + h / 2) - (top + h / 2);
      const k = s2 / v.scale;
      wasFit.current = Math.abs(s2 - fitScale) < 0.001;
      if (wasFit.current) return { scale: fitScale, x: 0, y: 0 };
      return clampView({ scale: s2, x: px - (px - v.x) * k, y: py - (py - v.y) * k });
    });
  };
  const goFit = () => { wasFit.current = true; setView({ scale: fitScale, x: 0, y: 0 }); };

  // keyboard
  React.useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") { e.preventDefault(); onClose(); }
      else if (e.key === "ArrowLeft" && index > 0) onIndex(index - 1);
      else if (e.key === "ArrowRight" && index < figures.length - 1) onIndex(index + 1);
      else if (e.key === "+" || e.key === "=") zoomTo(view.scale * 1.35);
      else if (e.key === "-" || e.key === "_") zoomTo(view.scale / 1.35);
      else if (e.key === "0") goFit();
      else if (e.key === "1") zoomTo(1);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  // focus management
  React.useEffect(() => {
    const prev = document.activeElement as HTMLElement | null;
    rootRef.current?.focus();
    return () => { prev?.focus?.(); };
  }, []);

  // wheel zoom (non-passive so the page behind never scrolls)
  React.useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const factor = Math.exp(-e.deltaY * 0.0015);
      setView((v) => {
        const s2 = clamp(v.scale * factor, fitScale, maxScale);
        const { w, h, left, top } = stageSize();
        const px = e.clientX - (left + w / 2), py = e.clientY - (top + h / 2);
        const k = s2 / v.scale;
        wasFit.current = Math.abs(s2 - fitScale) < 0.001;
        if (wasFit.current) return { scale: fitScale, x: 0, y: 0 };
        return clampView({ scale: s2, x: px - (px - v.x) * k, y: py - (py - v.y) * k });
      });
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [fitScale, maxScale, clampView]);

  // preload neighbours
  React.useEffect(() => {
    [index - 1, index + 1].forEach((i) => {
      if (figures[i]) { const im = new Image(); im.src = `${assetBase}/${figures[i].file}`; }
    });
  }, [index, figures, assetBase]);

  const canPan = view.scale > fitScale + 0.001;
  const onPointerDown = (e: React.PointerEvent) => {
    if (!canPan || e.button !== 0) return;
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    drag.current = { px: e.clientX, py: e.clientY, x: view.x, y: view.y };
    setDragging(true);
  };
  const onPointerMove = (e: React.PointerEvent) => {
    const d = drag.current;
    if (!d) return;
    setView((v) => clampView({ scale: v.scale, x: d.x + (e.clientX - d.px), y: d.y + (e.clientY - d.py) }));
  };
  const endDrag = () => { drag.current = null; setDragging(false); };
  const onDouble = (e: React.MouseEvent) => {
    if (canPan) goFit(); else zoomTo(Math.max(1, fitScale * 2), e.clientX, e.clientY);
  };

  const pct = Math.round(view.scale * 100);
  const atFit = !canPan;

  return createPortal(
    <div className="hc-lightbox" role="dialog" aria-modal="true" aria-label={`Figure ${fig.n}: ${fig.caption}`} tabIndex={-1} ref={rootRef}>
      <div className="hc-lb-top">
        <div className="hc-lb-title">
          <span className="hc-lb-count">{index + 1} / {figures.length}</span>
          <span className="hc-lb-caption"><strong>Figure {fig.n}</strong> — {fig.caption}</span>
        </div>
        <div className="hc-lb-tools">
          <button type="button" className="hc-lb-btn" onClick={() => zoomTo(view.scale / 1.35)} aria-label="Zoom out" title="Zoom out (−)"><IconZoomOut /></button>
          <span className="hc-lb-zoom" aria-live="polite">{atFit ? "Fit" : `${pct}%`}</span>
          <button type="button" className="hc-lb-btn" onClick={() => zoomTo(view.scale * 1.35)} aria-label="Zoom in" title="Zoom in (+)"><IconZoomIn /></button>
          <button type="button" className="hc-lb-btn" onClick={() => zoomTo(1)} aria-label="Actual size (100%)" title="Actual size (1)"><span className="hc-lb-100">1:1</span></button>
          <button type="button" className="hc-lb-btn" onClick={goFit} aria-label="Fit to window" title="Fit to window (0)"><IconFit /></button>
          <span className="hc-lb-sep" />
          <button type="button" className="hc-lb-btn hc-lb-close" onClick={onClose} aria-label="Close" title="Close (Esc)"><IconClose /></button>
        </div>
      </div>

      <div
        className={`hc-lb-stage${canPan ? " can-pan" : ""}${dragging ? " dragging" : ""}`}
        ref={stageRef}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
        onDoubleClick={onDouble}
        onClick={(e) => { if (e.target === e.currentTarget && !canPan) onClose(); }}
      >
        {!loaded && <div className="hc-lb-loading">Loading…</div>}
        <img
          key={fig.file}
          className="hc-lb-img"
          src={`${assetBase}/${fig.file}`}
          alt={fig.caption}
          width={fig.w}
          height={fig.h}
          draggable={false}
          onLoad={() => setLoaded(true)}
          style={{ transform: `translate(-50%, -50%) translate(${view.x}px, ${view.y}px) scale(${view.scale})`, opacity: loaded ? 1 : 0 }}
        />
      </div>

      {index > 0 && (
        <button type="button" className="hc-lb-nav hc-lb-prev" onClick={() => onIndex(index - 1)} aria-label="Previous figure" title="Previous (←)"><IconChevronLeft size={28} /></button>
      )}
      {index < figures.length - 1 && (
        <button type="button" className="hc-lb-nav hc-lb-next" onClick={() => onIndex(index + 1)} aria-label="Next figure" title="Next (→)"><IconChevronRight size={28} /></button>
      )}
      <div className="hc-lb-hint">Scroll to zoom · drag to pan · double-click to toggle zoom · ← → to browse · Esc to close</div>
    </div>,
    document.body
  );
}
