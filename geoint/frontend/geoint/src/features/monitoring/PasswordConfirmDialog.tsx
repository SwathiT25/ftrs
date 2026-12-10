import { useState } from "react";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Input } from "@geoint/ui";
import { ShieldCheck } from "lucide-react";
import { ErrorNote, Field, useAction } from "../../admin/ui";

/**
 * Generic password-confirmation dialog for security-sensitive actions.
 * Prompts user for their login password before proceeding with the action.
 */
export function PasswordConfirmDialog({
  open = true,
  title,
  description,
  confirmLabel = "Confirm",
  onCancel,
  onConfirm,
}: {
  open?: boolean;
  title: string;
  description: string;
  confirmLabel?: string;
  onCancel: () => void;
  onConfirm: (password: string) => Promise<void>;
}) {
  const [password, setPassword] = useState("");
  const { busy, error, run, clearError } = useAction();

  const close = () => { onCancel(); setPassword(""); clearError(); };

  const confirm = async () => {
    if (!password) return;
    const r = await run(() => onConfirm(password));
    if (r.ok) { setPassword(""); clearError(); }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !o && !busy && close()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>
            <ShieldCheck className="mr-2 inline h-4 w-4" aria-hidden="true" />
            {title}
          </DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        <form
          className="space-y-3"
          onSubmit={(e) => { e.preventDefault(); if (password) void confirm(); }}
        >
          <Field label="Your password">
            {(id) => (
              <Input
                id={id}
                type="password"
                autoComplete="current-password"
                autoFocus
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                disabled={busy}
              />
            )}
          </Field>
          <ErrorNote error={error} />
          <div className="flex justify-end gap-2">
            <Button type="button" variant="outline" onClick={close} disabled={busy}>
              Cancel
            </Button>
            <Button type="submit" disabled={busy || !password}>
              {busy ? "Checking…" : confirmLabel}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

