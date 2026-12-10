import { useEffect, useState, type FormEvent } from "react";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Input, Label } from "@geoint/ui";
import { accessApi, setStepUpHandler } from "./client";
import { describeAuthError, ErrorLine } from "./screens";
import { S } from "./strings";

/**
 * Hosts the "confirm it's you" dialog. While mounted it owns the client's step-up handler: a sensitive call that gets a
 * `step_up_required` response awaits {@link request}, which resolves true after a successful re-verification.
 * Concurrent requests share one dialog.
 */
export function StepUpHost() {
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [waiters, setWaiters] = useState<Array<(ok: boolean) => void>>([]);

  useEffect(() => {
    setStepUpHandler(
      () =>
        new Promise<boolean>((resolve) => {
          setWaiters((w) => [...w, resolve]);
          setOpen(true);
        }),
    );
    return () => setStepUpHandler(null);
  }, []);

  function settle(ok: boolean) {
    setWaiters((w) => {
      w.forEach((r) => r(ok));
      return [];
    });
    setOpen(false);
    setValue("");
    setError(null);
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await accessApi.stepUp({ password: value });
      settle(true);
    } catch (err) {
      setError(describeAuthError(err));
      setValue("");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(o) => { if (!o) settle(false); }}>
      <DialogContent className="max-w-sm">
        <DialogHeader>
          <DialogTitle>{S.stepUpTitle}</DialogTitle>
          <DialogDescription>{S.stepUpHelpPassword}</DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="space-y-3" noValidate>
          <ErrorLine message={error} />
          <div className="space-y-1.5">
            <Label htmlFor="stepup-input">{S.password}</Label>
            <Input
              id="stepup-input"
              autoFocus
              value={value}
              onChange={(e) => setValue(e.target.value)}
              type="password"
              autoComplete="current-password"
              required
            />
          </div>
          <div className="flex justify-end gap-2">
            <Button type="button" variant="outline" onClick={() => settle(false)}>{S.cancel}</Button>
            <Button type="submit" disabled={busy || !value}>{S.verify}</Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
