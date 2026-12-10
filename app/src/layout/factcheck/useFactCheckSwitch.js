import { useCallback, useEffect, useState } from 'react'
import { isModuleAllowed } from '../../auth/modulePermissions'

// "Apply fact-check" switch for the chat. Per person (the choice is kept in this browser under their id), off by default, and
// turning it ON always goes through a warning first because every answer then takes longer to complete.
// Only people who may use the Fake News & Propaganda module (key `propaganda-detection`) can turn it on; for everyone else it is shown disabled.
export const FACT_CHECK_MODULE = 'propaganda-detection'
const storageKey = ownerId => `fcb.factcheck.${ownerId ?? 'anon'}`

function readStored(ownerId) {
  try { return localStorage.getItem(storageKey(ownerId)) === '1' } catch { return false }
}
function writeStored(ownerId, on) {
  try { if (on) localStorage.setItem(storageKey(ownerId), '1'); else localStorage.removeItem(storageKey(ownerId)) } catch { /* private mode: the choice then lasts until reload */ }
}

// chat replies that are not an answer (a question back to the user, or a failed turn) have nothing to fact-check
export const NOT_AN_ANSWER = ['clarification_required', 'failed']

export default function useFactCheckSwitch(user) {
  const ownerId = user?.id ?? user?.user_id ?? null
  const available = !!user                                            // the switch is shown to everyone signed in...
  const allowed = available && isModuleAllowed(user, FACT_CHECK_MODULE) // ...but only works for people with the module (otherwise it is disabled and says why)
  const [enabled, setEnabled] = useState(false)
  const [asking, setAsking] = useState(false)

  // a different person on the same browser gets their own choice, never the previous person's
  useEffect(() => { setEnabled(allowed && readStored(ownerId)); setAsking(false) }, [ownerId, allowed])

  const toggle = useCallback(() => {
    if (!allowed) return
    if (enabled) { setEnabled(false); writeStored(ownerId, false) } else setAsking(true)
  }, [allowed, enabled, ownerId])
  const confirm = useCallback(() => { setAsking(false); setEnabled(true); writeStored(ownerId, true) }, [ownerId])
  const cancel = useCallback(() => setAsking(false), [])

  return { available, allowed, enabled: allowed && enabled, asking, toggle, confirm, cancel }
}
