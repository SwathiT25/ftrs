import { useEffect } from 'react'
import { resolveEventUrl, urlKey } from './eventUrl'
import { TIER_COLOR } from './tierColor'
import { eventClassForSelection } from './lib/eventClass'
import { actorsLine } from './lib/actors'
import { domainChip } from './lib/alertsV41'
import { isFinished } from './lib/validation'
import { splitAlertRows } from './lib/alertCell'
import { formatDateTime } from '../../lib/dateFormat'
import styles from './S2EventPopup.module.css'

const hostOf = url => {
  try { return new URL(url).hostname.replace(/^www\./, '') } catch { return url }
}

/**
 * The events & URLs behind a clicked grid cell or dot, shown in a popup next to it (see S2Map's popup slot).
 * Rows are the same events the left-hand list used to show; clicking a row still picks that event for the metrics rail,
 * the link opens the article. The list scrolls inside the popup.
 */
export default function S2EventPopup({
  selection, events, distinctUrlTotal, eventsLoading, eventsLoaded, eventsError, onRetryEvents,
  canLoadMoreEvents, onLoadMoreEvents, selectedEventId, highlightIds, highlightUrls, onSelectEvent, onClose, isV41 = false, selectedTaxa = [],
  validated = {}, onValidate,
}) {
  // An event tracked from an alert: bring its row into view once the popup has it.
  useEffect(() => {
    if (selectedEventId == null) return
    const row = document.querySelector(`[data-testid="s2-popup-body"] [data-gid="${String(selectedEventId).replace(/"/g, '')}"]`)
    row?.scrollIntoView({ block: 'center', behavior: 'smooth' })
  }, [selectedEventId, events.length])
  // An alert's articles: bring the first marked row into view once the popup lists it.
  const alertKey = `${(highlightIds || []).length}:${(highlightUrls || []).length}`
  useEffect(() => {
    if (alertKey === '0:0') return
    const box = document.querySelector('[data-testid="s2-popup-alert-items"]')
    if (box) { box.scrollIntoView({ block: 'start', behavior: 'smooth' }); return }
    document.querySelector('[data-testid="s2-popup-body"] [data-in-alert="true"]')?.scrollIntoView({ block: 'center', behavior: 'smooth' })
  }, [alertKey, events.length])
  if (!selection) return null
  const shown = events.length
  const total = distinctUrlTotal
  const truncated = total !== null && total > shown
  const isCell = selection.kind === 'cell'
  const place = isCell ? `S2 cell ${selection.cell.token}` : selection.point.place
  const sev = isCell ? selection.cell.sev : selection.point.sev
  const growing = isCell ? selection.cell.growing : selection.point.growing
  const sub = isCell
    ? `${Number(selection.cell.n_loc).toLocaleString()} location${selection.cell.n_loc === 1 ? '' : 's'} · severity ${sev}`
    : `${selection.point.lat.toFixed(3)}, ${selection.point.lon.toFixed(3)} · severity ${sev}`

  // What the map drew for the cell (or dot) this popup belongs to; the validation drawer records it next to the
  // analyst's expected colours.
  const gridInfo = isCell
    ? { kind: 'cell', token: selection.cell.token, band: selection.cell.tier, sev: selection.cell.sev }
    : { kind: 'point', band: selection.point.tier, sev: selection.point.sev }

  const inAlert = new Set((highlightIds || []).map(String))
  const alertUrls = new Set((highlightUrls || []).map(urlKey).filter(Boolean))
  const isAlertRow = ev => inAlert.has(String(ev.globaleventid)) || alertUrls.has(urlKey(resolveEventUrl(ev)))
  const pick = ev => onSelectEvent?.(String(selectedEventId) === String(ev.globaleventid) ? null : ev.globaleventid)
  // The alert's own articles sit in the red box (with Validate); the list below holds the rest, so no article shows twice.
  const { boxRows, rest } = isCell ? splitAlertRows(selection.alertItems, events) : { boxRows: [], rest: events }

  const validateButton = (ev, url) => (onValidate && url ? (
    <button
      type="button"
      className={`${styles.validate} ${isFinished(validated[url]) ? styles.validated : ''}`}
      onClick={e => { e.stopPropagation(); onValidate(ev, gridInfo) }}
      onKeyDown={e => e.stopPropagation()}
      title={isFinished(validated[url]) ? 'You have validated this article. Open to review or edit.' : 'Validate this article'}
      data-testid="s2-popup-validate"
    >{isFinished(validated[url]) ? '✓ Validated' : 'Validate'}</button>
  ) : null)

  return (
    <div className={styles.inner} data-testid="s2-event-popup">
      <div className={styles.head}>
        <div className={styles.headText}>
          <h3 className={styles.title}>{place}</h3>
          <p className={styles.sub}>{sub}{growing ? ' · growing' : ''}</p>
        </div>
        <span className={styles.badge} data-testid="s2-popup-count">
          {eventsLoading || total === null ? '…' : `${Number(total).toLocaleString()} source${total === 1 ? '' : 's'}`}
        </span>
        <button type="button" className={styles.close} onClick={onClose} aria-label="Close events popup" title="Close">✕</button>
      </div>

      <div className={styles.body} data-testid="s2-popup-body">
        {eventsLoading && <p className={styles.note}>loading events & URLs…</p>}
        {eventsError && (
          <p className={styles.error} role="alert">
            Selected events: {eventsError}{eventsLoaded && ' Showing the last successful result.'}
            <button type="button" disabled={eventsLoading} onClick={onRetryEvents}>Retry</button>
          </p>
        )}
        {!eventsLoading && truncated && !canLoadMoreEvents && <p className={styles.note}>Showing the top {shown.toLocaleString()} by severity / mentions.</p>}

        {boxRows.length > 0 && (
          <section className={styles.alertBox} data-testid="s2-popup-alert-items" aria-label="Articles that triggered this alert">
            <h4 className={styles.alertBoxTitle}>Triggered this alert · {boxRows.length}</h4>
            {boxRows.map(({ key, item: it, ev, link }) => (
              <div
                key={key}
                role="button"
                tabIndex={0}
                className={`${styles.row} ${styles.rowAlert} ${String(selectedEventId) === String(ev.globaleventid) ? styles.rowOn : ''}`}
                data-testid="s2-popup-alert-item"
                data-gid={ev.globaleventid}
                onClick={() => pick(ev)}
                onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(ev) } }}
              >
                <span className={styles.dot} style={{ background: TIER_COLOR[it.band] }} />
                <div className={styles.main}>
                  <div className={styles.headline}>{it.title || ev.title || it.event_type || 'Event'}</div>
                  {domainChip(it) && (
                    <div className={styles.chips}>
                      <span className={`${styles.chip} ${styles.domainChip}`} data-testid="s2-popup-alert-domain" title="Domain">
                        {domainChip(it).code && <span className={styles.chipCode}>{domainChip(it).code}</span>}{domainChip(it).name}
                      </span>
                    </div>
                  )}
                  <div className={styles.meta}>
                    {[it.place, it.event_time && formatDateTime(it.event_time)].filter(Boolean).join(' · ')}
                  </div>
                  {link && (
                    <div className={styles.linkRow}>
                      <a className={styles.link} href={link} target="_blank" rel="noopener noreferrer" title={link} onClick={e => e.stopPropagation()}>↗ {hostOf(link)}</a>
                      {validateButton(ev, link)}
                    </div>
                  )}
                </div>
              </div>
            ))}
          </section>
        )}

        {!eventsLoading && rest.map((ev, idx) => {
          const url = resolveEventUrl(ev)
          const cls = isV41 ? eventClassForSelection(ev, selectedTaxa) : null
          return (
            <div
              key={ev.globaleventid || idx}
              role="button"
              tabIndex={0}
              data-gid={ev.globaleventid}
              className={`${styles.row} ${String(selectedEventId) === String(ev.globaleventid) ? styles.rowOn : ''} ${isAlertRow(ev) ? styles.rowAlert : ''}`}
              data-in-alert={isAlertRow(ev) ? 'true' : undefined}
              onClick={() => pick(ev)}
              onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(ev) } }}
              data-testid="s2-popup-row"
            >
              <span className={styles.dot} style={{ background: TIER_COLOR[ev.tier] }} />
              <div className={styles.main}>
                <div className={styles.headline}>{ev.title || (isV41 ? cls.name : ev.description) || 'Event'}</div>
                <div className={styles.chips}>
                  <span className={styles.chip} title={isV41 ? eventClassForSelection(ev).path : undefined}>
                    <span className={styles.chipCode}>{isV41 ? cls.code : ev.eventcode}</span>{isV41 ? cls.name : (ev.description || '')}
                  </span>
                  {ev.decay_state === 'growing' && <span className={`${styles.chip} ${styles.growing}`}>growing</span>}
                  {ev.cas_kill ? <span className={styles.chip}>killed {ev.cas_kill}</span> : null}
                  {ev.cas_wound ? <span className={styles.chip}>wounded {ev.cas_wound}</span> : null}
                </div>
                <div className={styles.meta}>
                  {isCell && ev.fullname ? `${ev.fullname} · ` : ''}
                  {ev.dateadded_ts ? formatDateTime(ev.dateadded_ts) : 'time unknown'}
                  {' · '}tone {Number(ev.tone_mean ?? 0).toFixed(1)} · {ev.n_mentions} mention{ev.n_mentions === 1 ? '' : 's'}
                  {actorsLine(ev) ? ` · ${actorsLine(ev)}` : ''}
                </div>
                {url
                  ? (
                    <div className={styles.linkRow}>
                      <a className={styles.link} href={url} target="_blank" rel="noopener noreferrer" title={url} onClick={e => e.stopPropagation()}>↗ {hostOf(url)}</a>
                      {validateButton(ev, url)}
                    </div>
                  )
                  : <div className={styles.noLink}>No source URL available for this event.</div>}
              </div>
            </div>
          )
        })}

        {!eventsLoading && truncated && canLoadMoreEvents && (
          <button type="button" className={styles.more} onClick={onLoadMoreEvents}>
            Load more (showing {shown.toLocaleString()} of {Number(total).toLocaleString()})
          </button>
        )}
      </div>
    </div>
  )
}
