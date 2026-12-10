import AccessibleModal from './AccessibleModal'

/** Reusable confirmation dialog. Feature owners may adopt after their files are released. */
export default function ConfirmAction({
  open,
  title = 'Confirm action',
  children,
  confirmLabel = 'Confirm',
  cancelLabel = 'Cancel',
  danger = false,
  busy = false,
  onConfirm,
  onCancel,
}) {
  const footer = <>
    <button type="button" disabled={busy} onClick={onCancel}>{cancelLabel}</button>
    <button type="button" className={danger ? 'ui-confirm-danger' : ''} disabled={busy} onClick={onConfirm}>
      {busy ? 'Working…' : confirmLabel}
    </button>
  </>
  return <AccessibleModal open={open} title={title} onClose={busy ? undefined : onCancel} closeDisabled={busy} footer={footer}>{children}</AccessibleModal>
}
