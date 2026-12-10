import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import styles from './EvgPage.module.css'
import EvgMap from './EvgMap'
import EvgPopup, { Articles } from './EvgPopup'
import EvgAlertPanel from './EvgAlertPanel'
import EventsPanel from './EventsPanel'
import { ArticleProvider } from './ArticleModal'
import { WatchProvider } from './WatchProvider'
import TrackingPanel from './TrackingPanel'
import EventTracker from './EventTracker'
import { ScopedMetrics } from './MetricsPanel'
import StoryTracker from './StoryTracker'
import { ActorsPanel } from './OtherPanels'
import { useWatch } from './watchContext'
import { useEvgResource } from './useEvg'
import { evgUrl } from './api'
import { LANES, filtersToParams, selectionParams, selectionLabel, PAST_NOTE } from './lib/evg'
import { dataDays, defaultRange } from './lib/evgDates'
import TopBar from '../../layout/TopBar'
import AlertBell from '../S2Grid/AlertBell'
import AlertCenter from '../S2Grid/AlertCenter'
import AlertPopup from '../S2Grid/AlertPopup'
import TrendingIcon from '../S2Grid/TrendingIcon'
import { S2_ENDPOINTS, S2_REPORT_ALERTS, s2Query } from '../S2Grid/api'
import { useS2Resource } from '../S2Grid/useS2Data'
import { isEvgEntry, isEvgEventId } from '../S2Grid/lib/alertSource'
import { MODULES } from '../../data/modules'
import DashboardFrame from '../S2Grid/DashboardFrame'
import { useRailFrame } from '../S2Grid/useRailFrame'
import { activePreset, normaliseRange, presetRange, rangeLabel, shiftRange } from '../S2Grid/lib/dateRange'
import s2 from '../S2Grid/S2Grid.module.css'
import EvgLeftPanel from './EvgLeftPanel'
import { useDateFormat } from '../../lib/timezone'

const MODULE_ID = 8
// The same duration buttons as the Instability Analysis Metrics panel; each one fills the From/To range (days ending on the To date).
const SPANS = [['1d', 'Event day'], ['7d', '1 wk'], ['14d', '2 wk'], ['21d', '3 wk'], ['1m', '1 mo'], ['2m', '2 mo'], ['3m', '3 mo']]
const DEFAULT_FILTERS = { hours: 72, lanes: LANES.map(l => l.code), taxa: [], bands: ['green', 'yellow', 'red'], countries: [], countryList: 'events', hideLowTime: false, pointsOnly: false, pastMode: 'hide', storiesOnly: false, q: '', dateFrom: '', dateTo: '' }

function useDebounced(value, ms) {
  const [v, setV] = useState(value)
  useEffect(() => { const t = setTimeout(() => setV(value), ms); return () => clearTimeout(t) }, [value, ms])
  return v
}

/** One tick box of the "Show" block under the date filter, drawn like the "S2 cells" one. */
function TickRow({ checked, onChange, label, title, testId }) {
  return (
    <label className={s2.tickRow} title={title}>
      <input type="checkbox" checked={checked} onChange={onChange} data-testid={testId} /><span className={s2.tickName}>{label}</span>
    </label>
  )
}

/** The "Tracked" tick: shows how many events the viewer has pinned with the star. Needs the WatchProvider above it. */
function TrackedTick({ checked, onChange }) {
  const { watch } = useWatch()
  const n = (watch?.ids || []).length
  return <TickRow checked={checked} onChange={onChange} testId="evg-open-board" label={`Tracked${n ? ` (${n} pinned)` : ''}`}
    title="Only the tracked events (growing events and the ones you pinned with the star) are on the grid. Its filters open in the right panel" />
}

export default function EvgPage({ sourceSwitch = null, notif, onAlertToClassic, pendingAlert = null, onAlertConsumed = null }) {
  const fmt = useDateFormat()
  const [filters, setFilters] = useState(DEFAULT_FILTERS)
  const [viewport, setViewport] = useState(null)         // {n,s,e,w,zoom} reported by the map
  const [showCells, setShowCells] = useState(true)
  const [selection, setSelection] = useState(null)        // {kind:'cell'|'location', cell|point, level, anchor} -- a place on the map: opens the popup and scopes the right rail's metrics
  const [story, setStory] = useState(null)                // {kind:'story', story_id, title}: the followed storyline (opened from an event's Storyline chip in the popup). Its tracker takes the right rail
  const [showBoard, setShowBoard] = useState(false)       // the tracking board (events the viewer follows), opened by the "Tracked" button in the right rail
  const [trackedIds, setTrackedIds] = useState(null)      // the events the board lists (null: not open or not loaded yet): the map shows only them while it is open
  const [trackDetail, setTrackDetail] = useState(null)    // the event whose tracker fills the right rail (opened from the popup or the board)
  const [articlesFor, setArticlesFor] = useState(null)    // the event whose articles (and actors) fill the right rail (the popup's Articles pill)
  const [flyTo, setFlyTo] = useState(null)
  const [alertsOpen, setAlertsOpen] = useState(false)    // the Alert setting panel: while it is open it is the only thing in the left rail
  const [alertSaved, setAlertSaved] = useState('')
  const [ruleHl, setRuleHl] = useState(null)             // Alert setting: the saved alert the viewer clicked: its cells ({cells, tokens}) are outlined on the map
  const [alertGrid, setAlertGrid] = useState({ picking: false, tokens: [], level: null, polys: {} })      // Alert setting -> Add grid: the cells picked on the map for the alert
  const [noLoc, setNoLoc] = useState(null)               // the left-hand panel of events without a location: null = closed, {event: id|null} = open (an event shows its news)
  const [newSince, setNewSince] = useState(null)
  const [runToast, setRunToast] = useState(null)
  const prevRun = useRef(null)

  const frame = useRailFrame()
  const module = MODULES.find(m => m.id === MODULE_ID)
  const meta = useEvgResource(evgUrl('meta'), { pollMs: 30000 })
  const days = useMemo(() => dataDays(meta.data), [meta.data])          // {date_min, date_max}: the IST days the data covers
  // The page opens on the last 3 days of data (the old 72 h window), as a From-To range like the S2 grid's.
  useEffect(() => {
    if (!days) return
    setFilters(f => { if (f.dateFrom || f.dateTo) return f; const r = defaultRange(days); return r ? { ...f, dateFrom: r.from, dateTo: r.to } : f })
  }, [days])
  const params = useMemo(() => filtersToParams(filters), [filters])
  const dateRangeOn = !!(filters.dateFrom || filters.dateTo)
  // The taxonomy tree and the country list count what is in the date range and the other filters; their own ticks are left out so every option stays visible.
  const taxaParams = useMemo(() => { const { taxa: _t, domain: _d, ...rest } = params; return rest }, [params])
  const taxaRes = useEvgResource(evgUrl('taxa', taxaParams), { enabled: dateRangeOn })
  const countryParams = useMemo(() => { const { country: _c, ...rest } = params; return { ...rest, country_list: filters.countryList } }, [params, filters.countryList])
  const countriesRes = useEvgResource(evgUrl('countries', countryParams), { enabled: dateRangeOn })
  const boardOpen = showBoard            // Tracked is ON: the map stays on the tracked events (and their filters) until it is switched off, whatever the right panel shows
  const board = useMemo(() => (boardOpen && trackedIds ? { kind: 'tracked', ids: trackedIds } : null), [boardOpen, trackedIds])      // the board scopes the map and the popup
  const scoped = useMemo(() => ({ ...params, ...selectionParams(board), ...selectionParams(selection) }), [params, board, selection])
  const storyScoped = useMemo(() => ({ ...params, ...selectionParams(story) }), [params, story])      // a followed storyline only fills the right rail: the map and the popup stay as they are
  // The map is always viewport-wide (like the S2 grid); only the right rail and the popup follow the selection.
  // (while the board is open but not loaded yet, the map keeps what it shows)
  const mapUrl = useDebounced(viewport && dateRangeOn && !(boardOpen && !board) ? evgUrl('map', { ...params, ...selectionParams(board), ...viewport }) : null, 100)
  const mapRes = useEvgResource(mapUrl, { enabled: !!mapUrl })
  const storyCount = useEvgResource(evgUrl('events', { ...params, stories: '1', limit: 1 }), { enabled: dateRangeOn })      // how many events are in a storyline with the other filters on (the "Storylines" button)
  const noLocCount = useEvgResource(evgUrl('events', { ...params, located: '0', limit: 1 }), { enabled: dateRangeOn })      // how many events the map cannot place (the "No location" button)
  const [mapData, setMapData] = useState(null)
  useEffect(() => { if (mapRes.data) setMapData(mapRes.data) }, [mapRes.data])
  const map = { data: mapData, loading: mapRes.loading, error: mapRes.error, reload: mapRes.reload }

  // A new successful run since the last poll: highlight what it changed until the viewer marks it seen.
  const runId = meta.data?.last_run?.run_id ?? null
  useEffect(() => {
    if (runId == null) return
    if (prevRun.current != null && runId !== prevRun.current) {
      setNewSince(meta.data?.last_run?.started_at || null)
      setRunToast(`Run ${runId} finished (${meta.data?.last_run?.counts?.items_new ?? 0} new items). Events it changed are outlined.`)
      map.reload()
    }
    prevRun.current = runId
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId])

  const selectCell = useCallback((cell, level, ll) => { setSelection({ kind: 'cell', cell, level, anchor: { lat: ll.lat, lng: ll.lng } }); setTrackDetail(null) }, [])      // a click on the map opens the popup and shows that place's metrics in the right rail
  const selectLocation = useCallback((point, ll) => { setSelection({ kind: 'location', point, anchor: { lat: ll.lat, lng: ll.lng } }); setTrackDetail(null) }, [])
  const clearSelection = useCallback(() => setSelection(null), [])      // the place only: a followed storyline stays
  // An event's "Storyline" chip: the storyline's tracker takes the right rail; the map (zoom, cells) and the popup do not change; "back" returns to the metrics.
  const selectStory = useCallback((st) => {
    setTrackDetail(null)
    setArticlesFor(null)
    setStory(st ? { kind: 'story', story_id: st.story_id, title: st.title } : null)
  }, [])
  const stopFollowing = useCallback(() => { setStory(null); setTrackDetail(null) }, [])
  // An event's tracker (from the popup row or the board): in the right rail, with "back"; the map does not change.
  const openTracker = useCallback((id) => { setStory(null); setArticlesFor(null); setTrackDetail(id) }, [])      // the event's tracker takes the right rail (a storyline that was open there is replaced)
  // An EVG alert clicked in the bell: show its day, fly to its place and open the event's tracker in the right panel.
  const openEvgAlert = useCallback((entry, eventId) => {
    const day = entry.day || null
    if (day) { const r = normaliseRange(day, day, days); if (r) setFilters(f => ({ ...f, dateFrom: r.from, dateTo: r.to })) }
    const lat = Number(entry.lat), lon = Number(entry.lon)
    if (Number.isFinite(lat) && Number.isFinite(lon)) setFlyTo({ lat, lon, t: Date.now() })
    setSelection(null); setStory(null); setArticlesFor(null)
    if (eventId) setTrackDetail(String(eventId))
  }, [days])
  useEffect(() => {
    if (!pendingAlert || !days) return
    openEvgAlert(pendingAlert.target, pendingAlert.kind === 'track' ? pendingAlert.target.globaleventid : pendingAlert.target.eventIds?.[0])
    onAlertConsumed?.()
  }, [pendingAlert, days, openEvgAlert, onAlertConsumed])
  const openArticles = useCallback((id) => { setTrackDetail(null); setStory(null); setArticlesFor(id) }, [])
  const openStory = useCallback((st) => selectStory(st), [selectStory])
  // The popup's pills and rows TOGGLE: the first click fills the right panel, a second click on the same one closes it and the rail is back to the normal metrics of the
  // place (no "back" button to hunt for). The other ways in (an alert, the article reader, the board) keep using the plain openers above.
  const toggleTracker = useCallback((id) => { if (trackDetail === id && !story) setTrackDetail(null); else openTracker(id) }, [trackDetail, story, openTracker])
  const toggleArticles = useCallback((id) => { if (articlesFor === id) setArticlesFor(null); else openArticles(id) }, [articlesFor, openArticles])
  const toggleStory = useCallback((st) => { if (story && st && story.story_id === st.story_id) { setStory(null); setTrackDetail(null) } else selectStory(st) }, [story, selectStory])

  useEffect(() => {
    if (!alertSaved) return undefined
    const t = window.setTimeout(() => setAlertSaved(''), 8000)
    return () => window.clearTimeout(t)
  }, [alertSaved])
  // While 'Add grid' is on, the S2 grid of the view is fetched and drawn on the map (the server picks the level from the zoom); a click toggles a cell.
  const gridUrl = alertsOpen && alertGrid.picking && viewport ? `${S2_ENDPOINTS.grid}${s2Query(viewport)}` : null
  const gridRes = useS2Resource(gridUrl, { enabled: !!gridUrl })
  const gridLevel = gridRes.data?.level ?? null
  const [gridNote, setGridNote] = useState('')
  const toggleGridCell = useCallback((token) => {
    setAlertGrid(g => {
      if (g.tokens.includes(token)) { setGridNote(''); const { [token]: _gone, ...polys } = g.polys; return { ...g, tokens: g.tokens.filter(t => t !== token), polys } }
      if (g.tokens.length && g.level != null && gridLevel != null && g.level !== gridLevel) {
        setGridNote(`Every cell of one alert must be at the same grid level: your cells are level ${g.level}, the grid shown is level ${gridLevel}. Zoom to level ${g.level}, or remove the cells first.`)
        return g
      }
      setGridNote('')
      return { ...g, tokens: [...g.tokens, token], level: gridLevel ?? g.level ?? 4, polys: { ...g.polys, [token]: gridRes.data?.cells?.find(c => c.token === token)?.poly } }
    })
  }, [gridLevel, gridRes.data])
  useEffect(() => { if (!alertsOpen) { setAlertGrid({ picking: false, tokens: [], level: null, polys: {} }); setGridNote(''); setRuleHl(null) } }, [alertsOpen])
  const set = (patch) => setFilters(f => ({ ...f, ...patch }))
  const setRange = (from, to) => { const r = normaliseRange(from, to, days); if (r) set({ dateFrom: r.from, dateTo: r.to }) }
  const shiftDay = (dir) => { const r = shiftRange(filters.dateFrom, filters.dateTo, dir, days); if (r) set({ dateFrom: r.from, dateTo: r.to }) }
  const preset = (key) => { const r = presetRange(key, filters.dateTo || days?.date_max, days); if (r) set({ dateFrom: r.from, dateTo: r.to }) }
  const resetFilters = () => { const r = defaultRange(days); setFilters({ ...DEFAULT_FILTERS, dateFrom: r?.from || '', dateTo: r?.to || '' }) }
  // newest arrival while ingestion is stopped: the hourly activity view ends there
  const dataEnd = meta.data?.ingestion_stalled ? Object.values(meta.data.newest_ingested || {}).filter(Boolean).sort().pop() || null : null
  const lr = meta.data?.last_run

  const scopeLabel = `${rangeLabel(filters.dateFrom, filters.dateTo)} · all sources`
  const notes = (
    <>
    </>
  )
  const status = (
    <>
      {lr && <div>last run #{lr.run_id} · {fmt.dateTime(lr.ended_at)}</div>}
      {meta.data?.horizon && <div>data to {fmt.dateTime(meta.data.horizon)}</div>}
      {meta.data?.counts && <div>{meta.data.counts.ev} events · {meta.data.counts.it} items · {meta.data.counts.st} storylines</div>}
      {meta.data?.counts?.hidden > 0 && <div data-testid="evg-hidden" title="Events made only of passages that unrelated pages also carry (a teaser or sidebar line). They say nothing about an event, so they are left out of the list, map and counts.">{meta.data.counts.hidden} hidden (shared passage)</div>}
      {meta.data?.counts?.past > 0 && <div data-testid="evg-past" title={PAST_NOTE}>{meta.data.counts.past} past events {filters.pastMode === 'hide' ? 'hidden' : 'in the list only'}</div>}
      {meta.error && <div className={s2.errorText}>meta: {meta.error}</div>}
    </>
  )
  const activeKey = activePreset(filters.dateFrom, filters.dateTo, days)
  // the Classic panel's Metrics: tiles + hourly charts for what the filters (and a picked place) select
  const metricsParams = useMemo(() => ({ ...scoped, filtered: '1' }), [scoped])
  const railDetail = story ? 'story' : trackDetail ? 'event' : articlesFor ? 'articles' : null

  const quickActions = (
    <div className={s2.filterBlock} data-testid="evg-quick-actions">
      <div className={s2.labelRow}><label>Quick filters</label></div>
      <TickRow checked={!!filters.storiesOnly} onChange={(e) => set({ storiesOnly: e.target.checked })} testId="evg-stories-only"
        label={`Storylines${storyCount.data?.total_events != null ? ` (${storyCount.data.total_events})` : ''}`}
        title="Only events that belong to a storyline: a chain of related events over several days (same actors and places). Everything else is hidden" />
      <TickRow checked={!!noLoc} onChange={(e) => setNoLoc(e.target.checked ? { event: null } : null)} testId="evg-open-noloc"
        label={`No location${noLocCount.data?.total_events != null ? ` (${noLocCount.data.total_events})` : ''}`}
        title="Events without a location: no place could be found for them, so they are not on the grid. Their news opens on the left, their metrics on the right" />
      <TrackedTick checked={boardOpen} onChange={() => { setTrackDetail(null); setArticlesFor(null); setStory(null); setShowBoard(v => !v) }} />
    </div>
  )

  return (
    <WatchProvider>
    <ArticleProvider filter={{ codes: filters.taxa || [] }} rightInset={frame.rails.right ? 0 : frame.rightWidth} onOpen={(articleId, ctx) => { if (ctx?.eventId && !ctx.stay) openTracker(ctx.eventId) }}>
    <div className={s2.shell} data-testid="evg-page">
      <TopBar
        pageTitle={module?.name || 'Instability Analysis'}
        moduleId={MODULE_ID}
        module={module}
        actions={<><AlertBell count={notif.todayUnread} onClick={notif.onBellClick} open={Boolean(notif.popup) || notif.center.open} /><TrendingIcon /></>}
      />
      {notif.v41 ? (notif.center.open && (
        <AlertCenter
          center={notif.centerHook}
          reason={notif.center.reason}
          onClose={notif.closeCenter}
          onNavigate={entry => { notif.closeCenter(); if (isEvgEntry(entry)) openEvgAlert(entry, entry.eventIds?.[0]); else onAlertToClassic('navigate', entry) }}
          onTrackEvent={t => { notif.closeCenter(); if (isEvgEventId(t?.globaleventid)) openEvgAlert(t, t.globaleventid); else onAlertToClassic('track', t) }}
          reportEndpoint={S2_REPORT_ALERTS.run}
          emailEnabled={false}
          taxaTree={taxaRes.data}
        />
      )) : (
        <AlertPopup popup={notif.popup} onDismiss={notif.onDismissPopup} onView={notif.onDismissPopup} />
      )}
      {alertSaved && (
        <div className={`${styles.banner} ${styles.bannerNew}`} role="status" data-testid="evg-alert-saved">
          <span>{alertSaved}</span>
          <button className={styles.btn} onClick={() => setAlertSaved('')}>OK</button>
        </div>
      )}
      {runToast && (
        <div className={`${styles.banner} ${styles.bannerNew}`}>
          <span>{runToast}</span>
          <button className={styles.btn} onClick={() => { setRunToast(null); setNewSince(null) }}>Mark as seen</button>
        </div>
      )}
      <DashboardFrame
        frame={frame}
        left={
          <EvgLeftPanel sourceSwitch={sourceSwitch} meta={meta.data} days={days} filters={filters} set={set} taxa={taxaRes} countries={countriesRes}
            onSetRange={setRange} onShiftDay={shiftDay} showCells={showCells} onShowCells={setShowCells} onReset={resetFilters} notes={notes} status={status} actions={quickActions}
            alertsOpen={alertsOpen} onToggleAlerts={() => setAlertsOpen(v => !v)} alertPanel={<EvgAlertPanel countries={countriesRes} taxa={taxaRes} grid={alertGrid} onGrid={setAlertGrid} onHighlight={setRuleHl} onFlyTo={setFlyTo} gridLevel={gridLevel} gridLoading={gridRes.loading} gridNote={gridNote} onClose={() => setAlertsOpen(false)} onSaved={() => { setAlertsOpen(false); setAlertSaved('Alert saved. It runs when the pipeline finishes a new run; open Alert setting to preview it or use Run now.') }} />} />
        }
        center={
          <div style={{ flex: 1, minHeight: 0, position: 'relative' }}>
            <EvgMap cells={map.data?.cells} points={map.data?.points} level={map.data?.level ?? 4} showCells={showCells} selection={selection} newSince={newSince}
              onSelectCell={selectCell} onSelectLocation={selectLocation} onClear={clearSelection} onViewport={setViewport} flyTo={flyTo}
              gridPick={alertsOpen && alertGrid.picking ? { cells: gridRes.data?.cells || [], tokens: alertGrid.tokens, onToggle: toggleGridCell } : alertsOpen && alertGrid.tokens.length ? { cells: alertGrid.tokens.map(t => ({ token: t, poly: alertGrid.polys[t] })), tokens: alertGrid.tokens, onToggle: null } : alertsOpen && ruleHl?.tokens?.length ? { cells: ruleHl.cells, tokens: ruleHl.tokens, onToggle: null } : null}
              popup={selection ? <EvgPopup selection={selection} params={scoped} selected={trackDetail} articlesFor={articlesFor} storyId={story?.story_id || null} onOpenEvent={toggleTracker} onClose={clearSelection} onOpenTracker={toggleTracker} onOpenStory={toggleStory} onOpenArticles={toggleArticles} /> : null} />
            {noLoc && (
              <div className={styles.noLocPanel} data-testid="evg-noloc-panel">
                <div className={styles.popHead}>
                  <div style={{ minWidth: 0 }}>
                    <div className={styles.popTitle}>{noLoc.event ? 'News of the event' : 'Events without a location'}</div>
                    <div className={styles.muted}>{noLoc.event ? 'its metrics are on the right' : 'the map cannot place them'}</div>
                  </div>
                  <button className={styles.popClose} onClick={() => { setNoLoc(null); setTrackDetail(null) }} aria-label="Close">✕</button>
                </div>
                <div className={styles.popBody}>
                  {noLoc.event ? (
                    <>
                      <button className={styles.btn} onClick={() => { setNoLoc({ event: null }); setTrackDetail(null) }} data-testid="evg-noloc-back">← back to the list</button>
                      <Articles id={noLoc.event} />
                    </>
                  ) : (
                    <EventsPanel params={params} selectedId={null} onSelect={(id) => { if (!id) return; setNoLoc({ event: id }); setStory(null); setTrackDetail(id) }}
                      newSince={newSince} onOpenTracker={(id) => { setStory(null); setArticlesFor(null); setTrackDetail(id) }} onOpenStory={openStory}
                      onOpenArticles={(id) => { setNoLoc({ event: id }); setStory(null); setTrackDetail(id) }} onlyUnlocated />
                  )}
                </div>
              </div>
            )}
            {map.error && <div className={styles.mapNote}><span className={styles.err}>{map.error}</span></div>}
          </div>
        }
        right={
          <aside className={s2.rightPanel} data-testid="evg-right">
            <header className={s2.mxHead}>
              <div>
                <h2 className={s2.panelTitle}>Metrics</h2>
                <p className={s2.panelSub}>{scopeLabel}</p>
              </div>
            </header>
            <div className={s2.spans} role="group" aria-label="Date range presets">
              {SPANS.map(([k, label]) => (
                <button key={k} type="button" className={activeKey === k ? s2.spanOn : ''} title={k === '1d' ? 'Set the date range to the last picked day' : `Set the date range to ${label} ending on the To date`} onClick={() => preset(k)}>{label}</button>
              ))}
            </div>
            <div className={styles.panel}>
              {railDetail === 'event' && (
                <>
                  {/* a "back" button only where there is no popup pill to close it: the tracking board's list, or an event opened from the "No location" list */}
                  <EventTracker eventId={trackDetail} onBack={showBoard || !selection ? () => setTrackDetail(null) : null} onFollowStory={selectStory} backLabel={showBoard ? '← back to the board' : '← back to the metrics'} />
                  <details open className={styles.scopeMetrics} data-testid="evg-actors">
                    <summary>Actors in this event</summary>
                    <ActorsPanel params={{ event: trackDetail }} />
                  </details>
                </>
              )}
              {railDetail === 'story' && (
                <>
                  {!selection && <button className={styles.btn} onClick={stopFollowing} data-testid="evg-story-back">← back to the metrics</button>}
                  <StoryTracker storyId={story.story_id} onPickEvent={openTracker} hourly={<ScopedMetrics params={storyScoped} selection={story} dataEnd={null} />} />
                </>
              )}
              {railDetail === 'articles' && (
                <>
                  {!selection && <button className={styles.btn} onClick={() => setArticlesFor(null)} data-testid="evg-articles-back">← back to the metrics</button>}
                  <p className={styles.h3}>Articles of the event</p>
                  <Articles id={articlesFor} />
                  <details open className={styles.scopeMetrics} data-testid="evg-actors">
                    <summary>Actors in this event</summary>
                    <ActorsPanel params={{ event: articlesFor }} />
                  </details>
                </>
              )}
              {showBoard && (
                <div style={railDetail ? { display: 'none' } : undefined} data-testid="evg-board-filters">
                  {/* stays mounted behind an opened event / storyline / article so the map keeps its tracked scope */}
                  <TrackingPanel filtersOnly onFollow={(ev) => setTrackDetail(ev.event_id)} onListed={setTrackedIds} params={params} />
                </div>
              )}
              {!railDetail && (
                <>
                  {selection && (
                    <div className={styles.scope} data-testid="evg-scope">
                      <span className={styles.scopeLabel}>Showing: {selectionLabel(selection)}</span>
                      <button className={styles.btn} onClick={clearSelection} data-testid="evg-back">← back to all</button>
                    </div>
                  )}
                  <ScopedMetrics params={metricsParams} selection={selection} dataEnd={dataEnd} />
                </>
              )}
            </div>
          </aside>
        }
      />
    </div>
    </ArticleProvider>
    </WatchProvider>
  )
}
