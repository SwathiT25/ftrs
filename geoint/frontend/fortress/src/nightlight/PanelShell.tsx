import { useEffect, useState, type PointerEvent, type ReactNode } from "react";
import { PanelLeftClose, X } from "lucide-react";
import { Button } from "@geoint/ui";

const MIN_WIDTH = 240;                       // the same range and starting width as the satellite rail panels (PluginRightPanel), so the two workspaces dock alike
const MAX_WIDTH = 640;
const DEFAULT_WIDTH = 320;
const read = (key: string, fallback: number): number => { try { return Number(localStorage.getItem(key)) || fallback; } catch { return fallback; } };
const clamp = (n: number): number => Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, n));

/** The frame every night-light rail panel shares. It is the satellite rail panel's frame: a slim header (title, collapse, close), a resize edge that lights up on hover, and the content below. Width is remembered. */
export function PanelShell({ id, title, badge, actions, onClose, children, width: initial = DEFAULT_WIDTH }: { id: string; title: string; icon?: ReactNode; badge?: ReactNode; actions?: ReactNode; onClose: () => void; children: ReactNode; width?: number }) {
  const key = `nightlight-width-${id}`;
  const [width, setWidth] = useState(() => clamp(read(key, initial)));
  useEffect(() => { try { localStorage.setItem(key, String(width)); } catch { /* not remembered */ } }, [key, width]);
  const resize = (e: PointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    const el = e.currentTarget;
    el.setPointerCapture(e.pointerId);
    const x0 = e.clientX, w0 = width;
    const move = (ev: globalThis.PointerEvent) => setWidth(clamp(w0 + ev.clientX - x0));
    const end = () => { if (el.hasPointerCapture(e.pointerId)) el.releasePointerCapture(e.pointerId); el.removeEventListener("pointermove", move); el.removeEventListener("pointerup", end); el.removeEventListener("pointercancel", end); };
    el.addEventListener("pointermove", move); el.addEventListener("pointerup", end); el.addEventListener("pointercancel", end);
  };
  return (
    <aside aria-label={title} style={{ width }} className="relative flex h-full max-w-[94vw] shrink-0 flex-col border-t bg-card md:border-e md:border-t-0" data-testid={`nightlight-${id}`}>
      <div role="separator" aria-orientation="vertical" aria-label="Drag to resize the panel" onPointerDown={resize} className="absolute -end-1 top-0 z-20 hidden h-full w-2 cursor-col-resize touch-none select-none border-e border-transparent hover:border-primary md:block" />
      <div className="flex items-center justify-between border-b px-3 py-1.5">
        <span className="truncate text-sm font-semibold">{title}</span>
        <div className="flex items-center gap-1">
          {badge}{actions}
          <Button variant="ghost" size="icon" className="h-7 w-7" title="Collapse panel" aria-label="Collapse panel" onClick={onClose}><PanelLeftClose className="h-4 w-4" /></Button>
          <Button variant="ghost" size="icon" className="h-7 w-7" title="Close panel" aria-label={`Close ${title}`} onClick={onClose}><X className="h-4 w-4" /></Button>
        </div>
      </div>
      <div className="min-h-0 flex-1 space-y-3 overflow-auto p-3">{children}</div>
    </aside>
  );
}
