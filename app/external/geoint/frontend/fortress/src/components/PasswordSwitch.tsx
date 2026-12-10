import { useState, type ReactNode } from "react";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Input } from "@geoint/ui";
import { Power, ShieldCheck } from "lucide-react";
import { Badge, ErrorNote, Field, useAction } from "@app/admin/ui";

/**
 * An ON/OFF switch for something that runs by itself. It is OFF until an administrator re-enters their own password to turn it on;
 * turning it off never asks. (The server does the check: the browser only collects the password.)
 */
export function PasswordSwitch({ enabled, title, whenOn, whenOff, dialogTitle, dialogText, onEnable, onDisable, onChanged, testId, children }: {
  enabled: boolean;
  title: string;
  whenOn: string;
  whenOff: string;
  dialogTitle: string;
  dialogText: string;
  onEnable: (password: string) => Promise<unknown>;
  onDisable: () => Promise<unknown>;
  onChanged: (enabled: boolean) => void;
  testId?: string;
  children?: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const { busy, error, run, clearError } = useAction();

  const close = () => { setOpen(false); setPassword(""); clearError(); };
  const turnOn = async () => { const r = await run(() => onEnable(password)); if (r.ok) { onChanged(true); close(); } };
  const turnOff = async () => { const r = await run(() => onDisable()); if (r.ok) onChanged(false); };

  return (
    <div className="flex flex-wrap items-center gap-3 rounded-md border p-3 text-sm" data-testid={testId}>
      <Power className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
      <div className="min-w-0 flex-1">
        <div className="font-medium">{title} {enabled ? <Badge tone="warn">ON</Badge> : <Badge tone="ok">OFF</Badge>}</div>
        <p className="text-xs text-muted-foreground">{enabled ? whenOn : whenOff}</p>
        {children}
        {!open && <ErrorNote error={error} className="mt-2" />}
      </div>
      {enabled
        ? <Button size="sm" variant="outline" disabled={busy} onClick={() => void turnOff()}>{busy ? "Turning off…" : "Turn off"}</Button>
        : <Button size="sm" onClick={() => setOpen(true)}>Turn on…</Button>}
      {open && (
        <Dialog open onOpenChange={(o) => !o && !busy && close()}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle><ShieldCheck className="mr-2 inline h-4 w-4" aria-hidden="true" />{dialogTitle}</DialogTitle>
              <DialogDescription>{dialogText}</DialogDescription>
            </DialogHeader>
            <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); if (password) void turnOn(); }}>
              <Field label="Your password">{(id) => <Input id={id} type="password" autoComplete="current-password" autoFocus value={password} onChange={(e) => setPassword(e.target.value)} />}</Field>
              <ErrorNote error={error} />
              <div className="flex justify-end gap-2">
                <Button type="button" variant="outline" onClick={close} disabled={busy}>Cancel</Button>
                <Button type="submit" disabled={busy || !password}>{busy ? "Checking…" : "Turn on"}</Button>
              </div>
            </form>
          </DialogContent>
        </Dialog>
      )}
    </div>
  );
}
