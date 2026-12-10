// Browser-only fixture: actual components, in-memory requests, no email/network send.
import React, { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { AuthProvider, useAuth } from '../../src/auth/AuthContext'
import ReportGenerator from '../../src/pages/Summarizer/ReportGenerator'
import AccessibleModal from '../../src/components/ui/AccessibleModal'
import '../../src/index.css'

const originalFetch = window.fetch.bind(window)
window.__auditFetches = []
window.fetch = (url, options = {}) => {
  const path = new URL(url, location.href).pathname
  if (!['/api/summarizer/summarize', '/api/summarizer/send-report'].includes(path)) {
    return originalFetch(url, options)
  }
  // Deliberately allow settlement after abort to exercise all stale-result paths.
  // These promises never forward to a server, including the email endpoint.
  return new Promise((resolve, reject) => {
    window.__auditFetches.push({
      path, body: JSON.parse(options.body || '{}'), signal: options.signal,
      resolve: payload => resolve(new Response(JSON.stringify(payload), { status: 200, headers: { 'content-type': 'application/json' } })),
      reject: message => reject(new Error(message)),
    })
  })
}

function Fixture() {
  const { user, login, ready } = useAuth()
  const [modal, setModal] = useState(false)
  const [typed, setTyped] = useState('')
  useEffect(() => { window.__auditLogin = username => login(username, 'offline-fixture-password') }, [login])
  return <>
    <div data-testid="fixture-identity">{user?.id ?? 'signed-out'}</div>
    <button id="fixture-modal-toggle" onClick={() => setModal(true)}>Open fixture modal</button>
    <AccessibleModal open={modal} title="Offline focus fixture" onClose={() => setModal(false)}>
      <input type="hidden" value="hidden" readOnly />
      <button hidden id="fixture-hidden-first">Hidden first</button>
      <input id="fixture-modal-input" value={typed} onChange={event => setTyped(event.target.value)} />
      <button id="fixture-modal-last">Last visible control</button>
      <button style={{ display: 'none' }} id="fixture-hidden-last">Hidden last</button>
    </AccessibleModal>
    {ready && <ReportGenerator />}
  </>
}

createRoot(document.getElementById('root')).render(<AuthProvider><Fixture /></AuthProvider>)
