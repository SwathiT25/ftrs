import { useEffect, useMemo, useState } from 'react'
import styles from './PlatformHandlePicker.module.css'
import { ENDPOINTS } from './socialApiConfig'
import { authFetch } from '../../../auth/api'

/*
 * Platform picker, shared by the Social Report Generator, Social Daily Digest and Social Alert
 * Sessions. Styled on S2Grid's own filter-rail components (S2TaxonomyFilter.module.css /
 * S2CountryFilter.module.css: compact uppercase labels, ghost text-button actions, bg-surface
 * list boxes) rather than the heavier mono-everything look the first version of this component
 * borrowed from ReportGenerator.module.css -- matches the reference "Social Media Insights" app
 * (http://10.10.116.215:8085/) UI this was ported from.
 *
 * Two variants, because the reference app itself uses two different layouts depending on context:
 *   - variant="grid" (default; Report Generator, Daily Digest): a flat 3-column PLATFORMS
 *     checkbox grid with `all`/`none`, handle library collapsed behind "Browse saved handles".
 *   - variant="list" (Alert Sessions' create/edit modal): the reference's own two-pane
 *     "PLATFORMS (14)" scrollable list on the left (click a row to make it active; its own
 *     checkbox toggles that platform in `channels` independently of which row is active) next to
 *     a "{PLATFORM} HANDLES CHECKLIST" scrollable list on the right for whichever platform is
 *     active, with "Select all" / "Deselect all" scoped to just that platform. The library loads
 *     immediately in this variant (it's the primary flow here, not a collapsed extra).
 *
 * Either way, `channels` is the only thing a plain checkbox grid would cover. Handles are
 * additionally typed straight into a Keywords & Handles field by the pages that use this picker
 * (@handle tokens -- the backend already extracts them from that text, see
 * services/summarizer_service.py's keyword parsing) -- this component's `handles`/
 * `onHandlesChange` is only for picks from the saved library.
 */

const PLATFORMS = [
  { key: 'twitter', label: 'Twitter' },
  { key: 'linkedin', label: 'LinkedIn' },
  { key: 'snapchat', label: 'Snapchat' },
  { key: 'instagram', label: 'Instagram' },
  { key: 'mastodon', label: 'Mastodon' },
  { key: 'truthsocial', label: 'Truth Social' },
  { key: 'facebook', label: 'Facebook' },
  { key: 'whatsapp', label: 'WhatsApp' },
  { key: 'tiktok', label: 'TikTok' },
  { key: 'youtube', label: 'YouTube' },
  { key: 'telegram', label: 'Telegram' },
  { key: 'baidu', label: 'Baidu' },
  { key: 'reddit', label: 'Reddit' },
  { key: 'pinterest', label: 'Pinterest' },
]
const PLATFORM_KEYS = PLATFORMS.map(p => p.key)

let libraryPromise = null
function loadLibrary() {
  if (!libraryPromise) {
    libraryPromise = authFetch(ENDPOINTS.handles).catch(err => {
      libraryPromise = null
      throw err
    })
  }
  return libraryPromise
}

export default function PlatformHandlePicker({
  channels,
  onChannelsChange,
  handles,
  onHandlesChange,
  disabled = false,
  variant = 'grid',
  keyword,
  onKeywordChange,
}) {
  const isList = variant === 'list'
  const [browsing, setBrowsing] = useState(false)
  const [library, setLibrary] = useState(null)
  const [error, setError] = useState(null)
  const [activePlatform, setActivePlatform] = useState(PLATFORM_KEYS[0])
  const [filter, setFilter] = useState('')
  const [newHandle, setNewHandle] = useState('')
  const [adding, setAdding] = useState(false)

  // The "list" variant shows the library immediately (it's the primary flow there); the "grid"
  // variant only fetches once the user opens "Browse saved handles".
  useEffect(() => {
    if ((!browsing && !isList) || library !== null) return
    loadLibrary().then(data => setLibrary(data?.handles || [])).catch(err => {
      console.error('Failed to load handle library:', err)
      setError('Handle library could not be loaded.')
      setLibrary([])
    })
  }, [browsing, isList, library])

  const selectedChannels = useMemo(() => new Set(channels || []), [channels])
  const selectedHandles = useMemo(() => new Set(handles || []), [handles])

  const toggleChannel = (key) => {
    if (disabled) return
    const next = new Set(selectedChannels)
    if (next.has(key)) next.delete(key); else next.add(key)
    onChannelsChange([...next])
  }

  const byPlatform = useMemo(() => {
    const map = new Map(PLATFORM_KEYS.map(k => [k, []]))
    for (const item of library || []) {
      if (map.has(item.platform)) map.get(item.platform).push(item)
    }
    return map
  }, [library])

  const activeList = activePlatform === 'all' ? (library || []) : (byPlatform.get(activePlatform) || [])
  const q = filter.trim().toLowerCase()
  const visibleList = q
    ? activeList.filter(h => (h.handle || '').toLowerCase().includes(q) || (h.display_name || '').toLowerCase().includes(q))
    : activeList

  const toggleHandle = (value) => {
    if (disabled) return
    const next = new Set(selectedHandles)
    if (next.has(value)) next.delete(value); else next.add(value)
    onHandlesChange([...next])
  }

  const handleAdd = async () => {
    const value = newHandle.trim().replace(/^@/, '')
    if (!value || adding) return
    setAdding(true)
    try {
      const targetPlat = activePlatform === 'all' ? 'twitter' : activePlatform
      const res = await authFetch(ENDPOINTS.addCustomHandle, {
        method: 'POST',
        body: JSON.stringify({ platform: targetPlat, handle: value }),
      })
      setLibrary(prev => [...(prev || []), res.handle])
      onHandlesChange([...new Set([...selectedHandles, res.handle.handle])])
      setNewHandle('')
    } catch (err) {
      console.error('Failed to add handle:', err)
      setError(err.message || 'Failed to add handle.')
    } finally {
      setAdding(false)
    }
  }

  const selectAllOnActive = () => {
    if (disabled) return
    const next = new Set(selectedHandles)
    activeList.forEach(h => next.add(h.handle))
    onHandlesChange([...next])
  }
  const deselectAllOnActive = () => {
    if (disabled) return
    const next = new Set(selectedHandles)
    activeList.forEach(h => next.delete(h.handle))
    onHandlesChange([...next])
  }

  if (isList) {
    const activeLabel = activePlatform === 'all'
      ? 'ALL'
      : (activePlatform === 'twitter'
          ? 'TWITTER / X'
          : (PLATFORMS.find(p => p.key === activePlatform)?.label.toUpperCase() || activePlatform.toUpperCase()))

    return (
      <div className={styles.listWrap}>
        <div className={styles.listCol}>
          <div className={styles.head}>
            <label className={styles.headLabel}>2. PLATFORMS ({PLATFORM_KEYS.length})</label>
            <div className={styles.picks}>
              <button type="button" className={styles.ghost} onClick={() => !disabled && onChannelsChange([...PLATFORM_KEYS])}>all</button>
              <span className={styles.sep}>/</span>
              <button type="button" className={styles.ghost} onClick={() => !disabled && onChannelsChange([])}>none</button>
            </div>
          </div>
          <div className={styles.platformList}>
            {PLATFORMS.map(p => (
              <div
                key={p.key}
                className={`${styles.platformRow} ${activePlatform === p.key ? styles.platformRowActive : ''}`}
                onClick={() => { setActivePlatform(p.key); setFilter('') }}
              >
                <input
                  type="checkbox"
                  checked={selectedChannels.has(p.key)}
                  disabled={disabled}
                  onClick={e => e.stopPropagation()}
                  onChange={() => toggleChannel(p.key)}
                />
                <span>{p.label}</span>
              </div>
            ))}
            <div
              className={`${styles.platformRow} ${activePlatform === 'all' ? styles.platformRowActive : ''}`}
              onClick={() => { setActivePlatform('all'); setFilter('') }}
            >
              <span style={{ fontWeight: 600 }}>All Platforms</span>
            </div>
          </div>
        </div>

        <div className={styles.listCol}>
          <div className={styles.head}>
            <label className={styles.headLabel}>3. {activeLabel} HANDLES CHECKLIST</label>
            <div className={styles.picks}>
              <button type="button" className={styles.ghost} onClick={selectAllOnActive} disabled={disabled || activeList.length === 0}>Select all</button>
              <span className={styles.sep}>/</span>
              <button type="button" className={styles.ghost} onClick={deselectAllOnActive} disabled={disabled}>Deselect all</button>
            </div>
          </div>
          <div className={styles.tickList}>
            {library === null && error === null && <div className={styles.hint}>Loading handle library…</div>}
            {error && library === null && <div className={styles.hint}>{error}</div>}
            {library !== null && activeList.length === 0 && <div className={styles.hint}>No saved handles for this platform yet.</div>}
            {library !== null && activeList.map(h => {
              const clean = h.handle ? `@${String(h.handle).replace(/^@+/, '')}` : (h.display_name || '')
              return (
                <label key={h.id || h.handle} className={styles.tickRow}>
                  <input type="checkbox" checked={selectedHandles.has(h.handle)} disabled={disabled} onChange={() => toggleHandle(h.handle)} />
                  <span className={styles.tickName}>{clean}</span>
                </label>
              )
            })}
          </div>
          <div className={styles.addRow}>
            <input
              className={styles.search}
              type="text"
              placeholder={`+ add a ${activePlatform === 'all' ? 'Twitter' : (PLATFORMS.find(p => p.key === activePlatform)?.label || activePlatform)} handle…`}
              value={newHandle}
              disabled={disabled || adding}
              onChange={e => setNewHandle(e.target.value)}
              onKeyDown={e => e.key === 'Enter' && handleAdd()}
            />
            <button type="button" className={styles.ghost} onClick={handleAdd} disabled={disabled || adding || !newHandle.trim()}>
              {adding ? 'adding…' : '+ add'}
            </button>
          </div>

          {(onKeywordChange || keyword !== undefined) && (
            <div className={styles.directKeywords}>
              <label className={styles.directKeywordsLabel}>KEYWORDS &amp; HANDLES — TYPE DIRECTLY (OPTIONAL)</label>
              <input
                className={styles.directKeywordsInput}
                type="text"
                placeholder="@anshu217, @mfa_china, nepal floods"
                value={keyword !== undefined ? keyword : ''}
                disabled={disabled}
                onChange={e => onKeywordChange && onKeywordChange(e.target.value)}
              />
              <div className={styles.hint}>
                Comma-separate items. Prefix handles with @ (e.g. "@war_monitor"). Plain text is treated as a keyword. You can use this instead of or alongside the checklist above.
              </div>
            </div>
          )}
        </div>
      </div>
    )
  }

  return (
    <div className={styles.wrap}>
      <div className={styles.head}>
        <label>Platforms</label>
        <div className={styles.picks}>
          <button type="button" className={styles.ghost} onClick={() => !disabled && onChannelsChange([...PLATFORM_KEYS])}>all</button>
          <button type="button" className={styles.ghost} onClick={() => !disabled && onChannelsChange([])}>none</button>
        </div>
      </div>
      <div className={styles.grid}>
        {PLATFORMS.map(p => (
          <label key={p.key} className={styles.gridItem}>
            <input
              type="checkbox"
              checked={selectedChannels.has(p.key)}
              disabled={disabled}
              onChange={() => toggleChannel(p.key)}
            />
            {p.label}
          </label>
        ))}
      </div>

      <button type="button" className={styles.browseToggle} onClick={() => setBrowsing(v => !v)}>
        {browsing ? '▾' : '▸'} Browse saved handles{selectedHandles.size > 0 ? ` (${selectedHandles.size} picked)` : ''}
      </button>

      {browsing && (
        <div className={styles.browsePanel}>
          {error && library === null && <div className={styles.hint}>{error}</div>}
          {library === null && error === null && <div className={styles.hint}>Loading handle library…</div>}
          {library !== null && (
            <>
              <div className={styles.platformTabs}>
                {PLATFORMS.map(p => (
                  <button
                    key={p.key}
                    type="button"
                    className={`${styles.platformTab} ${activePlatform === p.key ? styles.platformTabActive : ''}`}
                    onClick={() => { setActivePlatform(p.key); setFilter('') }}
                  >
                    {p.label}
                  </button>
                ))}
              </div>
              <input
                className={styles.search}
                type="text"
                placeholder={`Filter ${PLATFORMS.find(p => p.key === activePlatform)?.label} handles…`}
                value={filter}
                onChange={e => setFilter(e.target.value)}
              />
              <div className={styles.tickList}>
                {visibleList.length === 0 && (
                  <div className={styles.hint}>{q ? 'No matching handles.' : 'No saved handles for this platform yet.'}</div>
                )}
                {visibleList.map(h => {
                  const clean = h.handle ? `@${String(h.handle).replace(/^@+/, '')}` : (h.display_name || '')
                  return (
                    <label key={h.id || h.handle} className={styles.tickRow}>
                      <input type="checkbox" checked={selectedHandles.has(h.handle)} disabled={disabled} onChange={() => toggleHandle(h.handle)} />
                      <span className={styles.tickName}>{clean}</span>
                    </label>
                  )
                })}
              </div>
              <div className={styles.addRow}>
                <input
                  className={styles.search}
                  type="text"
                  placeholder="+ add a handle…"
                  value={newHandle}
                  disabled={disabled || adding}
                  onChange={e => setNewHandle(e.target.value)}
                  onKeyDown={e => e.key === 'Enter' && handleAdd()}
                />
                <button type="button" className={styles.ghost} onClick={handleAdd} disabled={disabled || adding || !newHandle.trim()}>
                  {adding ? 'adding…' : '+ add'}
                </button>
              </div>
            </>
          )}
        </div>
      )}
    </div>
  )
}
