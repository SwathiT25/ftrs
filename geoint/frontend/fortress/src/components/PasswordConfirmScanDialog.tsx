import { PasswordConfirmDialog } from "@app/features/monitoring/PasswordConfirmDialog";

/**
 * Password-confirmation dialog shown before a manual scan starts for region-limited users.
 * Admins (canConfigure) skip this dialog entirely — they start scans without re-entering a password.
 */
export function PasswordConfirmScanDialog({
  count,
  onCancel,
  onConfirm,
}: {
  count: number;
  onCancel: () => void;
  onConfirm: (password: string) => Promise<void>;
}) {
  return (
    <PasswordConfirmDialog
      open
      title="Confirm scan"
      description={`You are about to scan ${count} place${count === 1 ? "" : "s"}. Enter your password to confirm.`}
      confirmLabel={`Scan ${count} place${count === 1 ? "" : "s"}`}
      onCancel={onCancel}
      onConfirm={onConfirm}
    />
  );
}
