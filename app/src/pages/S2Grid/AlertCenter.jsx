import { useEffect, useState } from 'react'
import AlertIcon from './AlertIcon'
import { V41DigestEntry } from './S2AlertsV41'
import ColourCountryFilter from './ColourCountryFilter'
import { matchesColourCountries } from './lib/alertsV41'
import ReportViewer from './ReportViewer'
import DateInput from '../../components/DateInput'
import { formatDateTime } from '../../lib/dateFormat'
import { CENTER_TABS, EMPTY_HIDE_MS, SOURCES, centerSubtitle, countBySource, dayLabel, filterSource, latestDayOf, shouldAutoHide, trackTarget } from './lib/alertCenter'
import { countLabel, sourceLabel } from './lib/reportViewer'
import styles from './S2Grid.module.css'

const STATE_TEXT = { loading: 'Loading…', error: 'Could not load alerts. Try again in a moment.' }

/** A Report Generator alert in a list: its name, when, what kind, how many, and the start of its summary. */
function ReportCard({ item, onOpen, active }) {
  const r = item.raw
  return (
    <button
      type="button"
      className={`${styles.reportCard} ${active ? styles.reportCardOn : ''}`}
      data-seen={item.seen ? 'true' : 'false'}
      onClick={() => onOpen(item)}
      data-testid="report-entry"
    >
      <span className={styles.reportCardTop}>
        <strong>{r.name}</strong>
        <time>{formatDateTime(r.run_at)}</time>
      </span>
      <span className={styles.reportCardBadges}>
        <i className={styles.viewerKind} data-source={r.source}>{sourceLabel(r.source)} report</i>
        <span>{countLabel(r.source, r.count)}</span>
        {!item.seen && <i className={styles.typeBadge}>new</i>}
      </span>
      {r.excerpt && <span className={styles.reportCardText}>{r.excerpt}</span>}
      <span className={styles.reportCardOpen}>Open summary and references ›</span>
    </button>
  )
}

/**
 * The top-right notification centre. Three sessions: Unseen (today's alerts waiting), Seen (today's you have opened) and
 * By date (every alert of one day, any day). Instability-analysis alerts and Report Generator alerts share it. An alert
 * becomes seen when you open it or press "Mark all as seen"; that is kept on your account. Older alerts are not listed
 * under Unseen / Seen: they are under By date.
 */
export default function AlertCenter({ center, reason, onClose, onNavigate, onTrackEvent, emailEnabled, onResendEmail, taxaTree, reportEndpoint, note, countryNames }) {
  const { tab, selectTab, data, status, selectedDay, selectDay, today, dayOf, markSeen, markDay, refresh } = center
  const [touched, setTouched] = useState(false)
  const [viewer, setViewer] = useState(null)               // the Report Generator alert open in the side panel
  const [source, setSource] = useState('all')              // Unseen / Seen: which kind of alert the lists show
  const [dateKind, setDateKind] = useState('s2')            // By date: the layer you are in, instability analysis or report generator
  const [countryCodes, setCountryCodes] = useState([])    // colour-change alerts: only those with an event in these countries
  const unseenCount = data.unseenCount
  // The country filter narrows colour-change digests only; report alerts and taxonomy digests always stay.
  const byCountry = rows => (countryCodes.length ? rows.filter(r => r.kind !== 's2' || matchesColourCountries(r.raw, countryCodes)) : rows)
  const s2Raws = rows => rows.filter(r => r.kind === 's2').map(r => r.raw)
  const countryFilter = (rows, id) => (
    <ColourCountryFilter entries={s2Raws(rows)} names={countryNames} value={countryCodes} onChange={setCountryCodes} inputId={id} />
  )

  useEffect(() => { if (tab === 'date' && !selectedDay) selectDay(today) }, [tab, selectedDay, today, selectDay])   // By date opens on today
  useEffect(() => { refresh() }, []) // eslint-disable-line react-hooks/exhaustive-deps -- once, when the centre opens
  useEffect(() => {
    if (!shouldAutoHide({ reason, unseenCount, touched }) || status.unseen !== 'done') return undefined
    const t = window.setTimeout(onClose, EMPTY_HIDE_MS)
    return () => window.clearTimeout(t)
  }, [reason, unseenCount, touched, status.unseen, onClose])

  const openReport = item => {
    setTouched(true)
    setViewer({ source: item.raw.source, id: item.raw.run_id, name: item.raw.name, key: item.key })
    if (!item.seen) markSeen([item.key])
  }
  const track = (item, entryItem) => {
    const t = trackTarget(item, dayOf)
    if (!t) return
    if (entryItem && entryItem.seen === false) markSeen([entryItem.key])
    onTrackEvent?.(t)
  }

  const entry = e => (
    e.kind === 'report'
      ? <ReportCard key={e.key} item={e} onOpen={openReport} active={viewer?.key === e.key} />
      : (
        <div key={e.key} className={styles.centerEntry} data-seen={e.seen === false ? 'false' : 'true'} data-testid="center-entry">
          {e.seen === false && <i className={styles.unseenDot} title="Unseen" aria-label="Unseen" />}
          <V41DigestEntry
            entry={{ ...e.raw, seen: e.seen }}
            onNavigate={onNavigate}
            dayOf={dayOf}
            onTrack={item => track(item, e)}
            emailEnabled={emailEnabled}
            onResendEmail={onResendEmail}
            taxaTree={taxaTree}
            onOpened={() => markSeen([e.key])}
          />
        </div>
      )
  )
  // Where to look when a kind has nothing in a today-only list: its latest day under By date.
  const latestHint = rows => {
    if (!['all', 's2', 'report'].includes(source) || status.days !== 'done') return null
    const kinds = source === 'all' ? ['s2', 'report'] : [source]
    const missing = kinds.filter(k => !rows.some(r => r.kind === k))
    return missing.map(k => {
      const last = latestDayOf(data.days, k, today)
      const name = k === 's2' ? 'instability-analysis' : 'Report Generator'
      return (
        <p key={k} className={styles.hint} data-testid={`center-none-${k}`}>
          No {name} alerts today.{' '}
          {last
            ? <>Latest: {dayLabel(last.day)} ({last.count}).</>
            : 'None in the last 30 days.'}
        </p>
      )
    })
  }
  const sourceBar = n => {
    return (
      <div className={styles.sourceBar} role="group" aria-label="Kind of alert" data-testid="source-bar">
        {SOURCES.map(s => (
          <button key={s.id} type="button" className={source === s.id ? styles.sourceOn : undefined} onClick={() => { setTouched(true); setSource(s.id) }} data-testid={`source-${s.id}`}>
            {s.label}<b>{n[s.id]}</b>
          </button>
        ))}
      </div>
    )
  }
  const list = (kind, empty) => {
    const all = data[kind]
    const rows = byCountry(filterSource(all, source))
    return (
      <>
        {sourceBar(countBySource(all))}
        {source !== 'report' && countryFilter(all, `center-country-${kind}`)}
        {rows.length === 0 && <p className={styles.hint}>{STATE_TEXT[status[kind]] || empty}</p>}
        {rows.map(entry)}
        {status[kind] === 'done' && latestHint(rows)}
      </>
    )
  }
  // By date: first the day (calendar), then the kind. The kind buttons count the chosen day's alerts.
  const kindLabel = SOURCES.find(k => k.id === dateKind)?.label || ''
  const kindName = dateKind === 's2' ? 'instability-analysis' : 'Report Generator'
  const dayRows = byCountry(filterSource(data.dayItems, dateKind))
  const dayHasUnseen = dayRows.some(i => i.seen === false)
  const dayCounts = countBySource(data.dayItems)
  const dayLoading = status.day === 'loading'

  return (
    <>
      {viewer && (
        <ReportViewer
          endpoint={reportEndpoint}
          source={viewer.source}
          runId={viewer.id}
          name={viewer.name}
          onClose={() => setViewer(null)}
        />
      )}
      <div className={styles.alertCenter} role="dialog" aria-label="Alerts" data-testid="alert-center" data-unseen={unseenCount > 0 ? 'true' : 'false'} onMouseDown={() => setTouched(true)}>
        <div className={styles.alertPopupHead}>
          <span className={styles.alertPopupIcon}><AlertIcon size={14} /></span>
          <div className={styles.alertPopupTitles}>
            <strong>Alerts</strong>
            <span data-testid="center-subtitle">{centerSubtitle(unseenCount)}</span>
          </div>
          <button type="button" className={styles.alertPopupClose} onClick={onClose} aria-label="Close alerts">×</button>
        </div>
        {note && <p className={styles.centerNote} role="status" data-testid="center-note">{note}</p>}

        <div className={styles.centerTabs} role="tablist" aria-label="Alert sessions">
          {CENTER_TABS.map(t => (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={tab === t.id}
              className={tab === t.id ? styles.centerTabOn : undefined}
              onClick={() => { setTouched(true); selectTab(t.id) }}
              data-testid={`center-tab-${t.id}`}
            >
              {t.label}{t.id === 'unseen' && unseenCount > 0 ? <span className={styles.centerCount}>{unseenCount}</span> : null}
            </button>
          ))}
        </div>

        <div className={styles.centerBody} data-testid={`center-body-${tab}`}>
          {tab === 'unseen' && (
            <>
              {unseenCount > 0 && <button type="button" className={styles.ghostFull} onClick={() => markDay(today)} data-testid="mark-all-seen">Mark all as seen</button>}
              {list('unseen', 'No unseen alerts of this kind today. Earlier alerts are under By date.')}
            </>
          )}
          {tab === 'seen' && list('seen', 'Nothing of this kind seen yet today. Alerts you open appear here; earlier ones are under By date.')}
          {tab === 'date' && (
            <>
              {/* layer 1: the day, picked on the calendar */}
              <label className={styles.dayPick}>
                <span>Date</span>
                <DateInput value={selectedDay} onChange={e => selectDay(e.target.value)} max={today} />
              </label>
              {/* layer 2: that day's two kinds of alert, kept apart */}
              <div className={styles.kindRow} role="group" aria-label="Kind of alert" data-testid="date-kinds">
                {SOURCES.filter(k => k.id !== 'all').map(k => {
                  const unseen = data.dayItems.filter(i => i.kind === k.id && i.seen === false).length
                  return (
                    <button
                      key={k.id}
                      type="button"
                      className={dateKind === k.id ? styles.kindOn : undefined}
                      onClick={() => { setTouched(true); setDateKind(k.id) }}
                      data-testid={`date-kind-${k.id}`}
                    >
                      <span>{k.label}</span>
                      <b>{dayLoading ? '…' : dayCounts[k.id]}</b>
                      {unseen > 0 && <i className={styles.unseenDot} aria-label={`${unseen} unseen`} />}
                    </button>
                  )
                })}
              </div>
              {/* layer 3: that day's alerts of the chosen kind only */}
              {dateKind === 's2' && countryFilter(data.dayItems, 'center-country-day')}
              {!selectedDay && <p className={styles.hint}>Pick a day to see the {kindName} alerts shown on it.</p>}
              {selectedDay && (
                <>
                  <p className={styles.hint} data-testid="center-day-title">
                    {kindLabel} on {dayLabel(selectedDay)} · {dayRows.length}
                    {dayHasUnseen && <> · <button type="button" className={styles.linkBtn} onClick={() => markDay(selectedDay, dateKind)}>Mark this day as seen</button></>}
                  </p>
                  {dayRows.length === 0
                    ? <p className={styles.hint}>{STATE_TEXT[status.day] || `No ${kindName} alerts on this day.`}</p>
                    : dayRows.map(entry)}
                </>
              )}
            </>
          )}
        </div>
      </div>
    </>
  )
}
