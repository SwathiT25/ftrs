import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { getToken } from '../../auth/api'
import styles from './customer.module.css'

const EXT_TYPES = {
  png: 'image/png',
  jpg: 'image/jpeg',
  jpeg: 'image/jpeg',
  gif: 'image/gif',
  webp: 'image/webp',
  bmp: 'image/bmp',
  svg: 'image/svg+xml',
}

function imageType(name, blobType) {
  const type = String(blobType || '').split(';')[0].trim().toLowerCase()
  if (type.startsWith('image/')) return type
  const ext = String(name || '').split('.').pop().toLowerCase()
  return EXT_TYPES[ext] || 'image/png'
}

async function errorMessage(response) {
  const text = await response.text().catch(() => '')
  if (!text) return `Could not open image (HTTP ${response.status})`
  try {
    const body = JSON.parse(text)
    const detail = body?.detail
    if (typeof detail === 'string') return detail
    if (detail && typeof detail.detail === 'string') return detail.detail
  } catch {
    /* response was not JSON */
  }
  return `Could not open image (HTTP ${response.status})`
}

export default function ImageViewer({ url, name, onClose }) {
  const [src, setSrc] = useState('')
  const [error, setError] = useState('')

  useEffect(() => {
    if (!url) return undefined
    let cancelled = false
    let objectUrl = ''
    const headers = {}
    const token = getToken()
    if (token) headers.Authorization = `Bearer ${token}`
    fetch(url, { headers })
      .then(async (response) => {
        if (!response.ok) throw new Error(await errorMessage(response))
        const blob = await response.blob()
        const typed = new Blob([blob], { type: imageType(name, blob.type) })
        objectUrl = URL.createObjectURL(typed)
        if (!cancelled) setSrc(objectUrl)
      })
      .catch((err) => {
        if (!cancelled) setError(err.message || 'Could not open image')
      })
    return () => {
      cancelled = true
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [url, name])

  useEffect(() => {
    const onKey = (event) => {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  if (!url) return null

  return createPortal(
    <div className={`${styles.backdrop} ${styles.imageViewer}`} role="presentation" onClick={onClose}>
      <div
        className={styles.imageViewerFrame}
        role="dialog"
        aria-modal="true"
        aria-label={name || 'Image'}
        onClick={(event) => event.stopPropagation()}
      >
        <div className={styles.imageViewerBar}>
          <span>{name || 'Image'}</span>
          <button type="button" className={styles.btn} onClick={onClose}>Close</button>
        </div>
        {error ? <p className={styles.empty}>{error}</p> : null}
        {!error && !src ? <p className={styles.empty}>Loading image…</p> : null}
        {src ? <img src={src} alt={name || 'Feedback image'} /> : null}
      </div>
    </div>,
    document.body,
  )
}
