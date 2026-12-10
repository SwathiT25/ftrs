/**
 * A confirmation question that works everywhere, including inside SNSF's frame.
 *
 * The browser's own `window.confirm()` is blocked in that frame (it is sandboxed without permission for pop-ups) and silently answers "no", so a
 * button that relied on it would do nothing. This opens a normal in-app window instead and resolves to true (confirmed) or false (cancelled).
 * It mounts itself the first time it is used, so any screen can call it.
 */
import { useSyncExternalStore } from "react";
import { createRoot, type Root } from "react-dom/client";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@geoint/ui";

export interface AskOptions {
  title: string;
  message: string;
  confirmLabel?: string;
  /** The label of the "no" button (default "Cancel"). */
  cancelLabel?: string;
  /** Only an OK button (a notice, not a question). */
  noCancel?: boolean;
}

type Pending = (AskOptions & { resolve: (ok: boolean) => void }) | null;
let pending: Pending = null;
const listeners = new Set<() => void>();
const notify = () => listeners.forEach((l) => l());
const subscribe = (l: () => void) => { listeners.add(l); return () => { listeners.delete(l); }; };
const get = () => pending;

function settle(ok: boolean): void {
  const p = pending;
  pending = null;
  notify();
  p?.resolve(ok);
}

function Host() {
  const a = useSyncExternalStore(subscribe, get, get);
  if (!a) return null;
  return (
    <Dialog open onOpenChange={(open) => { if (!open) settle(false); }}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>{a.title}</DialogTitle>
          <DialogDescription className="whitespace-pre-line">{a.message}</DialogDescription>
        </DialogHeader>
        <div className="flex justify-end gap-2">
          {a.noCancel ? null : <Button type="button" variant="outline" onClick={() => settle(false)}>{a.cancelLabel ?? "Cancel"}</Button>}
          <Button type="button" autoFocus onClick={() => settle(true)}>{a.confirmLabel ?? "OK"}</Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

let root: Root | null = null;
function ensureHost(): void {
  if (root || typeof document === "undefined") return;
  const el = document.createElement("div");
  el.setAttribute("data-confirm-host", "");
  document.body.appendChild(el);
  root = createRoot(el);
  root.render(<Host />);
}

export function askConfirm(options: AskOptions): Promise<boolean> {
  ensureHost();
  if (pending) settle(false);                     // a newer question replaces an unanswered one
  return new Promise<boolean>((resolve) => { pending = { ...options, resolve }; notify(); });
}
