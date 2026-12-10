import { useEffect, useState } from 'react'
import { LATEST_RELEASE_ID } from '../data/releaseNotes'

// Which release each account has read, kept in this browser (localStorage, best-effort: with storage
// blocked the panel simply opens again). Shared by the panel (layout/ReleaseNotes.jsx) and TopBar's dot.

export const OPEN_RELEASE_NOTES = 'open-release-notes'
const SEEN_EVENT = 'release-notes-seen'
const seenKey = userId => `release_notes_seen:${userId}`

export function hasUnseenRelease(userId) {
  if (userId == null || !LATEST_RELEASE_ID) return false
  try { return localStorage.getItem(seenKey(userId)) !== LATEST_RELEASE_ID } catch { return false }
}

export function markReleaseSeen(userId) {
  if (userId == null || !LATEST_RELEASE_ID) return
  try { localStorage.setItem(seenKey(userId), LATEST_RELEASE_ID) } catch { /* best-effort */ }
  window.dispatchEvent(new CustomEvent(SEEN_EVENT))
}

/** Re-renders when the release notes are marked read, so a badge can clear. */
export function useUnseenRelease(userId) {
  const [unseen, setUnseen] = useState(() => hasUnseenRelease(userId))
  useEffect(() => {
    const update = () => setUnseen(hasUnseenRelease(userId))
    update()
    window.addEventListener(SEEN_EVENT, update)
    return () => window.removeEventListener(SEEN_EVENT, update)
  }, [userId])
  return unseen
}
