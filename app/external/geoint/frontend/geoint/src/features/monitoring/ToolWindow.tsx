import { useState, type KeyboardEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Button } from "@geoint/ui";
import { ChevronDown, ChevronUp, X } from "lucide-react";

/** A floating window for the Processing tools. Unlike a dialog it has no backdrop and does not trap the pointer: the map behind it stays usable (pan, zoom, switch layers, work in the
 *  review viewer), and it stays open until the person closes it. It can be folded to its title bar to see the map. */
export function ToolWindow({ title, icon, onClose, children, width = "28rem", testId }: { title: ReactNode; icon?: ReactNode; onClose: () => void; children: ReactNode; width?: string; testId?: string }) {
  const [folded, setFolded] = useState(false);
  const onKey = (e: KeyboardEvent) => { if (e.key === "Escape" && !(e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement)) onClose(); };
  return createPortal(
    <section role="dialog" aria-modal="false" aria-label={typeof title === "string" ? title : "Tool"} data-testid={testId ?? "tool-window"} onKeyDown={onKey}
      className="fixed end-3 top-14 z-40 flex max-h-[calc(100dvh-4.5rem)] flex-col overflow-hidden rounded-xl border border-border bg-card text-card-foreground shadow-2xl"
      style={{ width: `min(${width}, calc(100vw - 1.5rem))` }}>
      <div className="flex items-center justify-between gap-2 border-b border-border bg-muted/50 px-3 py-1.5">
        <h2 className="min-w-0 truncate text-sm font-semibold">{icon}{title}</h2>
        <div className="flex shrink-0 items-center gap-0.5">
          <Button type="button" size="sm" variant="ghost" className="h-7 w-7 p-0" onClick={() => setFolded((f) => !f)} aria-label={folded ? "Unfold" : "Fold to the title bar"} title={folded ? "Unfold" : "Fold to the title bar"}>
            {folded ? <ChevronDown className="h-4 w-4" /> : <ChevronUp className="h-4 w-4" />}
          </Button>
          <Button type="button" size="sm" variant="ghost" className="h-7 w-7 p-0" onClick={onClose} aria-label="Close"><X className="h-4 w-4" /></Button>
        </div>
      </div>
      <div className={folded ? "hidden" : "space-y-3 overflow-y-auto p-3"}>{children}</div>
    </section>,
    document.body,
  );
}
