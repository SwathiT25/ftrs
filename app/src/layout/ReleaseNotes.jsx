import { useEffect, useState } from 'react'
import { useAuth } from '../auth/AuthContext'
import AccessibleModal from '../components/ui/AccessibleModal'
import { RELEASES } from '../data/releaseNotes'
import { OPEN_RELEASE_NOTES, hasUnseenRelease, markReleaseSeen } from '../lib/releaseNotesSeen'

/* "What's New": the release notes in src/data/releaseNotes.js. Mounted once in AppLayout so it works on
   every page (ADS-B has no TopBar); TopBar's button opens it with the OPEN_RELEASE_NOTES event. It opens
   by itself once per signed-in user for each new release (lib/releaseNotesSeen.js). */

// Release dates are calendar days: shown as DD-MM-YYYY (Keshav, 2026-10-27) without any time-zone shift.
function releaseDate(value) {
  const [y, m, d] = String(value || '').split('-')
  return y && m && d ? `${d}-${m}-${y}` : ''
}

export default function ReleaseNotes() {
  const { user } = useAuth()
  const userId = user?.id ?? null
  const [open, setOpen] = useState(false)

  useEffect(() => {
    const show = () => setOpen(true)
    window.addEventListener(OPEN_RELEASE_NOTES, show)
    return () => window.removeEventListener(OPEN_RELEASE_NOTES, show)
  }, [])

  // Once per account per release, after sign-in.
  useEffect(() => {
    if (hasUnseenRelease(userId)) setOpen(true)
  }, [userId])

  useEffect(() => {
    if (open) markReleaseSeen(userId)
  }, [open, userId])

  if (userId == null) return null
  return (
    <AccessibleModal open={open} title="What's New" onClose={() => setOpen(false)} closeLabel="Close release notes">
      <div className="rn-list">
        {RELEASES.map(release => (
          <article key={release.id} className="rn-release">
            <h3 className="rn-release-date">Release {releaseDate(release.date)}</h3>
            {release.features?.length > 0 && (
              <section>
                <h4 className="rn-group rn-group--new">New features</h4>
                <ul className="rn-items">{release.features.map(item => <li key={item}>{item}</li>)}</ul>
              </section>
            )}
            {release.fixes?.length > 0 && (
              <section>
                <h4 className="rn-group rn-group--fix">Bug fixes</h4>
                <ul className="rn-items">{release.fixes.map(item => <li key={item}>{item}</li>)}</ul>
              </section>
            )}
          </article>
        ))}
      </div>
    </AccessibleModal>
  )
}
