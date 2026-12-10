import { useEffect, useRef } from 'react'
import { createParentBridge } from './bridge'
import styles from './SocialMonitor.module.css'

/**
 * Isolated host for a fixture-verified frame document. Its response must also
 * carry `Content-Security-Policy: sandbox allow-scripts`; this component never
 * adds allow-same-origin, forms, popups, or navigation permissions.
 */
export default function SocialMonitorFrame({
  src,
  capability,
  platformToken,
  frameId,
  onConnected,
  onPlatformUnauthorized,
}) {
  const iframeRef = useRef(null)
  const callbacksRef = useRef({ onConnected, onPlatformUnauthorized })
  callbacksRef.current = { onConnected, onPlatformUnauthorized }

  useEffect(() => {
    const iframe = iframeRef.current
    if (!iframe || !src || !capability || !platformToken || !frameId) return undefined
    const bridge = createParentBridge({
      iframe,
      capability,
      platformToken,
      frameId,
      onPlatformUnauthorized: () => callbacksRef.current.onPlatformUnauthorized?.(),
      onConnected: () => {
        callbacksRef.current.onConnected?.()
      },
    })
    // Install the source-bound load listener before navigation begins.
    iframe.src = src
    return () => {
      bridge.close()
      iframe.removeAttribute('src')
    }
  }, [src, capability, platformToken, frameId])

  return (
    <iframe
      ref={iframeRef}
      className={styles.frame}
      title="Social Monitoring isolated application"
      sandbox="allow-scripts"
      referrerPolicy="no-referrer"
    />
  )
}
