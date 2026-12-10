import React from 'react'
import Modal from '../../components/ui/Modal'

export default function ConfirmDialog({ isOpen, onClose, onConfirm, title = 'Confirm', message, confirming, confirmLabel = 'Delete' }) {
  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title={title}
      footer={
        <>
          <button className="btn btn-outline" onClick={onClose} disabled={confirming}>Cancel</button>
          <button
            className="btn btn-primary"
            style={{ background: 'var(--accent-red)', borderColor: 'var(--accent-red)' }}
            onClick={onConfirm}
            disabled={confirming}
          >
            {confirming ? 'Working...' : confirmLabel}
          </button>
        </>
      }
    >
      <p>{message}</p>
    </Modal>
  )
}
