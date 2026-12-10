import { useMemo, useState } from 'react'
import { FALLBACK_TIERS } from './tierColor'
import S2TaxonomyFilter from './S2TaxonomyFilter'
import S2CountryFilter from './S2CountryFilter'
import ColourCountryFilter from './ColourCountryFilter'
import { matchesColourCountries } from './lib/alertsV41'
import { withDay, withRange } from './lib/params'
import { normaliseRange, rangeDays } from './lib/dateRange'
import { canSave, priorityState, savedWithoutArticles } from './lib/sourcePriority'
import { alertCountryList, tickedWithoutEvents } from './lib/countries'
import GoldsteinThresholdBar from './GoldsteinThresholdBar'
import WeightedThresholdBar from './WeightedThresholdBar'
import AggregationThresholdBar from './AggregationThresholdBar'
import { V41AlertBuilder, V41DigestEntry } from './S2AlertsV41'
import DateInput from '../../components/DateInput'
import { formatDate, formatDateTime } from '../../lib/dateFormat'
import { useAuth } from '../../auth/AuthContext'
import styles from './S2Grid.module.css'

/**
 * A scrollable tick list with all/none shortcuts -- the shape all three code
 * filters share. Counts come from the backend and are for the selected day, so
 * an option offered here can never produce an empty map.
 */
function TickList({ label, items, selected, onChange, empty = 'loading…', loading }) {
  const selectedSet = new Set(selected)

  const toggle = (code) => {
    onChange(selectedSet.has(code)
      ? selected.filter(c => c !== code)
      : [...selected, code])
  }

  return (
    <div className={styles.filterBlock}>
      <div className={styles.labelRow}>
        <label>{label}</label>
        <span className={styles.picks}>
          <button type="button" onClick={() => onChange(items.map(i => i.code))}>all</button>
          <button type="button" onClick={() => onChange([])}>none</button>
        </span>
      </div>
      <div className={styles.tickList}>
        {loading && !items.length && <p className={styles.hint}>{empty}</p>}
        {!loading && !items.length && <p className={styles.hint}>{empty}</p>}
        {items.map(item => (
          <label key={item.code} className={styles.tickRow} title={item.description}>
            <input
              type="checkbox"
              checked={selectedSet.has(item.code)}
              onChange={() => toggle(item.code)}
            />
            <span className={styles.tickCode}>{item.code}</span>
            <span className={styles.tickName}>{item.description || item.name || ''}</span>
            <span className={styles.tickCount}>{Number(item.n_events || 0).toLocaleString()}</span>
          </label>
        ))}
      </div>
    </div>
  )
}

export default function S2LeftPanel({
  headerExtra = null,
  meta,
  isV41 = false,
  taxa,
  roots, rootsLoading,
  codes, codesLoading,
  countries, countriesLoading,
  alertCountryItems = [], alertCountriesLoading = false,
  sources = [], sourcesLoading = false,
  filters,
  onFiltersChange,
  onShiftDay,
  priority = null,
  alerts,
  onNavigateAlert,
  status,
  freshness,
}) {
  const { user } = useAuth()
  // The From-To range (taxonomy v4.1): `filters.date` is its last day, `filters.dateFrom` its first ('' = a single day).
  const rangeFrom = filters.dateFrom || filters.date
  const rangeLen = filters.date && rangeFrom ? rangeDays(rangeFrom, filters.date) : 1
  const setRange = (from, to) => {
    const next = normaliseRange(from, to, meta)
    if (next) onFiltersChange(previous => withRange(previous, next.from, next.to))
  }
  // S2 rules/log are deliberately shared: the backend has no creator/owner
  // field and its authenticated-user contract permits analysts to manage
  // them. Keep this aligned with the auth-only API guard (not admin-only).
  const canManageAlerts = Boolean(user?.id)
  const set = (patch) => onFiltersChange(previous => ({ ...previous, ...patch }))
  // Alert rules are offered EVERY country by name (a rule watches future events, so it must not depend on the selected day or
  // on which countries have events today). Until that list loads, or if it fails, fall back to the countries with events.
  const alertList = alertCountryList({ isV41, names: alertCountryItems, countries })
  const alertCountries = alertList.items
  const alertCountriesBusy = alertList.ready ? false : (alertCountriesLoading || countriesLoading)

  return (
    <aside className={styles.leftPanel}>
      <header className={styles.panelHeader}>
        <div>
          <h1 className={styles.panelTitle}>INSTABILITY ANALYSIS <span className={styles.panelTitleSub}>Global Events</span></h1>
          <p className={styles.panelSub}>
            {meta
              ? `${Number(meta.n_events || 0).toLocaleString()} mappable events · ${formatDate(meta.date_min)} → ${formatDate(meta.date_max)}`
              : 'loading data window…'}
          </p>
        </div>
        <button
          type="button"
          className={`${styles.bellBtn} ${alerts.unreadCount > 0 ? styles.bellBtnUnread : ''}`}
          onClick={alerts.onTogglePanel}
          title="Alert setting"
          aria-label={`Alert setting${alerts.unreadCount > 0 ? `, ${alerts.unreadCount} new` : ''}`}
        >
          Alert setting
        </button>
      </header>
      {!alerts.panelOpen && headerExtra}

      {alerts.panelOpen && (
        <AlertPanel alerts={alerts} onNavigateAlert={onNavigateAlert} meta={meta} countries={alertCountries} roots={roots} canManageAlerts={canManageAlerts} isV41={isV41} taxa={taxa} countriesLoading={alertCountriesBusy} />
      )}

      {!alerts.panelOpen && (<>
      <section className={styles.filters}>
        {isV41 ? (
          <S2CountryFilter
            items={countries}
            loading={countriesLoading}
            value={filters.countries}
            onChange={v => set({ countries: v })}
            listMode={filters.countryList || 'events'}
            onListModeChange={m => set({ countryList: m })}
            emptyTicks={tickedWithoutEvents(countries, filters.countries)}
          />
        ) : (
          <TickList
            label="Country"
            items={countries}
            selected={filters.countries}
            onChange={v => set({ countries: v })}
            loading={countriesLoading}
          />
        )}

        {isV41 && priority && (
          <SourcePriorityRow priority={priority} filters={filters} sources={sources} />
        )}

        {isV41 && (
          <S2CountryFilter
            label="Source"
            listLabel="Sources"
            placeholder="search source (site)…"
            inputId="s2-source-search"
            showCode={false}
            items={sources}
            loading={sourcesLoading}
            value={filters.sources || []}
            onChange={v => set({ sources: v })}
            mode={filters.sourceMode || 'in'}
            onModeChange={m => set({ sourceMode: m })}
            scopeNote={`${sources.length.toLocaleString()} ${filters.allDates ? 'on all dates' : (isV41 && rangeFrom && rangeFrom !== filters.date ? `in ${formatDate(rangeFrom)} → ${formatDate(filters.date)}` : `on ${filters.date ? formatDate(filters.date) : '…'}`)}`}
          />
        )}

        {isV41 ? (
          <S2TaxonomyFilter
            tree={taxa?.tree}
            loading={taxa?.loading}
            error={taxa?.error}
            value={filters.taxa}
            onChange={v => set({ taxa: v })}
          />
        ) : (
          <>
            <TickList
              label="Thematic root codes"
              items={roots}
              selected={filters.roots}
              onChange={v => set({ roots: v, codes: [] })}
              loading={rootsLoading}
            />

            <TickList
              label="Thematic event codes"
              items={codes}
              selected={filters.codes}
              onChange={v => set({ codes: v })}
              loading={codesLoading}
              empty="tick a root code first."
            />
          </>
        )}

        <div className={styles.filterBlock}>
          {isV41 ? (
            <>
              <div className={styles.labelRow}><label htmlFor="s2-date-from">Date range</label></div>
              <div className={styles.rangeRow}>
                <label htmlFor="s2-date-from">From</label>
                <DateInput
                  id="s2-date-from"
                  type="date"
                  value={rangeFrom}
                  min={meta?.date_min || undefined}
                  max={meta?.date_max || undefined}
                  onChange={e => { if (e.target.value) setRange(e.target.value, e.target.value > filters.date ? e.target.value : filters.date) }}
                  disabled={filters.allDates}
                />
              </div>
              <div className={styles.rangeRow}>
                <label htmlFor="s2-date-to">To</label>
                <DateInput
                  id="s2-date-to"
                  type="date"
                  value={filters.date}
                  min={meta?.date_min || undefined}
                  max={meta?.date_max || undefined}
                  onChange={e => { if (e.target.value) setRange(e.target.value < rangeFrom ? e.target.value : rangeFrom, e.target.value) }}
                  disabled={filters.allDates}
                />
              </div>
              <div className={styles.datePick}>
                <button type="button" onClick={() => onShiftDay(-1)} title={rangeLen > 1 ? `Previous ${rangeLen} days` : 'Previous day'} disabled={filters.allDates}>‹</button>
                <span className={styles.rangeLen}>{filters.date ? (rangeLen > 1 ? `${rangeLen} days` : '1 day') : '…'}</span>
                <button type="button" onClick={() => onShiftDay(1)} title={rangeLen > 1 ? `Next ${rangeLen} days` : 'Next day'} disabled={filters.allDates}>›</button>
              </div>
            </>
          ) : (
            <>
              <div className={styles.labelRow}><label htmlFor="s2-date">Date</label></div>
              <div className={styles.datePick}>
                <button type="button" onClick={() => onShiftDay(-1)} title="Previous day">‹</button>
                <DateInput
                  id="s2-date"
                  type="date"
                  value={filters.date}
                  min={meta?.date_min || undefined}
                  max={meta?.date_max || undefined}
                  onChange={e => onFiltersChange(previous => withDay(previous, e.target.value))}
                  disabled={filters.allDates}
                />
                <button type="button" onClick={() => onShiftDay(1)} title="Next day">›</button>
              </div>
            </>
          )}
          <p className={styles.hint}>
            {filters.allDates
              ? 'Showing every day in the loaded window.'
              : `Anchored on DATEADDED (detection time), not the event date. ${isV41 ? 'Days are IST. The map, the counts on the left and the Metrics all follow this range.' : ''}`}
          </p>
        </div>
      </section>

      <section className={styles.legend}>
        <h2>Severity</h2>

        <div className={styles.typeToggle} title="Which formula decides each event's colour. Goldstein scale uses the full -10..+10 conflict<->cooperation range; Algorithm Based is the pipeline's own harm score.">
          <button
            type="button"
            className={filters.colorMode === 'goldstein' ? styles.typeOn : ''}
            onClick={() => set({ colorMode: 'goldstein' })}
          >Goldstein scale</button>
          {/* The original harm-weighted blend ('weighted') is kept ONLY for the thematic backend (rollback path); the
              taxonomy view hides it. S2Grid.jsx maps a saved/default 'weighted' to 'hybrid' when meta.source === 'v41'. */}
          {!isV41 && (
            <button
              type="button"
              className={filters.colorMode === 'weighted' ? styles.typeOn : ''}
              onClick={() => set({ colorMode: 'weighted' })}
            >Algorithm Based</button>
          )}
          {/* Taxonomy view: the tmc v1.3 harm score ('hybrid' on the wire), shown under the name "Algorithm Based". */}
          {isV41 && (
            <button
              type="button"
              className={filters.colorMode === 'hybrid' ? styles.typeOn : ''}
              onClick={() => set({ colorMode: 'hybrid' })}
            >Algorithm Based</button>
          )}
        </div>

        {filters.colorMode === 'goldstein' && (
          <GoldsteinThresholdBar
            red={filters.goldsteinRed}
            green={filters.goldsteinGreen}
            defaults={meta?.goldstein_defaults}
            onChange={({ red, green }) => set({ goldsteinRed: red, goldsteinGreen: green })}
          />
        )}

        {isV41 && filters.colorMode === 'hybrid' && (
          <WeightedThresholdBar
            yellow={filters.hybridYellow}
            red={filters.hybridRed}
            defaults={meta?.hybrid_defaults}
            onChange={({ yellow, red }) => set({ hybridYellow: yellow, hybridRed: red })}
            label="Algorithm score"
          />
        )}

        {filters.colorMode === 'weighted' && (
          <WeightedThresholdBar
            yellow={filters.weightedYellow}
            red={filters.weightedRed}
            defaults={meta?.weighted_defaults}
            onChange={({ yellow, red }) => set({ weightedYellow: yellow, weightedRed: red })}
          />
        )}

        <div className={styles.typeToggle} title="How a cell/dot's many events combine into one colour. Average (mean) colours by the group's mean severity -- many routine events can dilute a few critical ones. Aggregation colours the whole group red/amber once enough events individually qualify as critical/elevated, no matter how many routine events surround them.">
          <button
            type="button"
            className={filters.aggMode === 'mean' ? styles.typeOn : ''}
            onClick={() => set({ aggMode: 'mean' })}
          >Average (mean)</button>
          <button
            type="button"
            className={filters.aggMode === 'count' ? styles.typeOn : ''}
            onClick={() => set({ aggMode: 'count' })}
          >Aggregation</button>
        </div>

        {filters.aggMode === 'count' && (
          <AggregationThresholdBar
            criticalMin={filters.aggCriticalMin}
            elevatedMin={filters.aggElevatedMin}
            defaults={meta?.agg_defaults}
            onChange={({ criticalMin, elevatedMin }) =>
              set({ aggCriticalMin: criticalMin, aggElevatedMin: elevatedMin })}
          />
        )}

        <ul>
          {filters.colorMode === 'goldstein' ? <>
            <li><i className={`${styles.sw} ${styles.swGreen}`} /> Normal <span className={styles.cut}>severity &gt; {filters.goldsteinGreen} (Goldstein)</span></li>
            <li><i className={`${styles.sw} ${styles.swYellow}`} /> Elevated <span className={styles.cut}>{filters.goldsteinRed} – {filters.goldsteinGreen} (Goldstein)</span></li>
            <li><i className={`${styles.sw} ${styles.swRed}`} /> Critical <span className={styles.cut}>severity &lt; {filters.goldsteinRed} (Goldstein)</span></li>
          </> : <>
            <li><i className={`${styles.sw} ${styles.swGreen}`} /> Normal <span className={styles.cut}>&lt; {meta?.tiers?.yellow ?? FALLBACK_TIERS.yellow} (0–1 risk)</span></li>
            <li><i className={`${styles.sw} ${styles.swYellow}`} /> Elevated <span className={styles.cut}>{meta?.tiers?.yellow ?? FALLBACK_TIERS.yellow} – {meta?.tiers?.red ?? FALLBACK_TIERS.red} (0–1 risk)</span></li>
            <li><i className={`${styles.sw} ${styles.swRed}`} /> Critical <span className={styles.cut}>≥ {meta?.tiers?.red ?? FALLBACK_TIERS.red} (0–1 risk)</span></li>
          </>}
        </ul>
        <p className={styles.hint}>
          <span className={styles.swHalo} /> A wider translucent ring means the events there are still growing
          (e.g. a protest that keeps accelerating), not decaying.
        </p>
      </section>

      <p className={styles.hint} style={{ padding: '0 14px' }}>Click a dot or grid cell on the map: its events &amp; URLs open in a popup next to it.</p>

      <footer className={styles.statusFooter}>
        {freshness?.text && (
          <div role="status" data-freshness={freshness.level}
            style={{ marginBottom: 4, color: freshness.level === 'ok' ? 'inherit' : freshness.level === 'halted' ? '#e5484d' : '#d9a300' }}>
            {freshness.text}
          </div>
        )}
        {status?.error ? <><span className={styles.errorText}>{status.error}</span>{status.retry && <button type="button" onClick={status.retry}>Retry</button>}</> : (status?.text || '—')}
      </footer>
      </>)}
    </aside>
  )
}

function tierOf(sev, meta) {
  const y = meta?.tiers?.yellow ?? FALLBACK_TIERS.yellow, r = meta?.tiers?.red ?? FALLBACK_TIERS.red
  return sev >= r ? 'red' : (sev >= y ? 'yellow' : 'green')
}

const sevClass = tier => (tier === 'red' ? styles.sevRed : tier === 'yellow' ? styles.sevYellow : '')

/** Best-effort code -> name: reads it off whichever tick list happens to be
 * loaded (reliable for countries/root codes, best-effort for event codes,
 * whose list only ever holds whatever root is currently ticked). */
function codeName(items, code) {
  const item = items.find(i => String(i.code) === String(code))
  return item?.description || item?.name || null
}

function fmtCodes(items, codes) {
  if (!codes?.length) return 'any'
  return codes.map(c => {
    const name = codeName(items, c)
    return name ? `${c} · ${name}` : c
  }).join(', ')
}

/** Recent fired alerts, plus the rule builder for a picked set of grid cells. */
function AlertPanel({ alerts, onNavigateAlert, meta, countries, countriesLoading, roots, canManageAlerts, isV41 = false, taxa }) {
  // Which log entry's unique-URL list (tier_urls, see s2grid_backend/service.py's
  // check_tier_rules) is expanded -- at most one at a time, collapsed by default so the bell
  // list stays scannable for entries nobody's drilling into.
  const [expandedLogId, setExpandedLogId] = useState(null)
  // Colour-change alerts only: keep those with an event in the ticked countries (taxonomy alerts are never narrowed).
  const [colourCountries, setColourCountries] = useState([])
  const countryNames = useMemo(() => Object.fromEntries((countries || []).map(c => [c.code, c.description || c.name || c.code])), [countries])
  const shownLog = useMemo(() => alerts.log.filter(e => matchesColourCountries(e, colourCountries)), [alerts.log, colourCountries])

  return (
    <div className={styles.bellPanel}>
      <div className={styles.labelRow}>
        <h2 className={styles.bellPanelTitle} style={{ margin: 0 }}>Alert setting</h2>
        <button type="button" onClick={alerts.onTogglePanel} aria-label="Close alert setting" title="Close: back to the filters" data-testid="alert-panel-close">✕ Close</button>
      </div>
      {alerts.v41 ? (
        canManageAlerts
          ? <V41AlertBuilder alerts={alerts} taxa={taxa} countries={countries} countriesLoading={countriesLoading} />
          : <p className={styles.hint}>Sign in to manage shared alert rules.</p>
      ) : isV41 ? (
        <p className={styles.hint} data-testid="v41-alerts-note">
          Alerts for the taxonomy view are coming soon. Existing rules keep running on the thematic codes until they
          are replaced.
        </p>
      ) : canManageAlerts ? <div className={styles.alertBuilder}>
        <div className={styles.labelRow}><span>Set an alert</span></div>

        <div className={styles.typeToggle}>
          <button
            type="button"
            className={alerts.draft.alertType === 'event' ? styles.typeOn : ''}
            onClick={() => alerts.onDraftChange({ alertType: 'event' })}
          >New events</button>
          <button
            type="button"
            className={alerts.draft.alertType === 'tier' ? styles.typeOn : ''}
            onClick={() => alerts.onDraftChange({ alertType: 'tier' })}
          >Colour change</button>
        </div>

        <p className={styles.hint}>
          {alerts.draft.alertType === 'event'
            ? 'Scoped to whichever country / root codes / event codes are ticked in the filters below, plus the grid cells you pick on the map. Nothing ticked in a dimension means "any" for it. Fires only on data newer than the last check, checked every 5 min.'
            : 'Watches the grid cells you pick for their day\'s severity colour worsening — green to yellow, or yellow to red — versus the last colour seen. Code ticks do not apply, since cell colour is never filtered. It fires on its own, checked every 5 min.'}
        </p>

        <label className={styles.hint} htmlFor="s2-alert-user">Alert recipient</label>
        <select
          id="s2-alert-user"
          value={alerts.draft.recipient}
          onChange={e => alerts.onDraftChange({ recipient: e.target.value, extraEmails: [] })}
        >
          <option value="">{alerts.usersLoading || alerts.tempRecipientsLoading ? 'loading recipients…' : alerts.usersError || alerts.tempRecipientsError ? 'Some recipients unavailable — retry above' : alerts.users.length || alerts.tempRecipients.length ? 'select a recipient…' : 'No saved recipients available'}</option>
          {alerts.users.map(u => (
            <option key={`u:${u.id}`} value={`u:${u.id}`}>{u.email ? `${u.name} (${u.email})` : u.name}</option>
          ))}
          {alerts.tempRecipients.map(t => (
            <option key={`t:${t.id}`} value={`t:${t.id}`}>{t.email}</option>
          ))}
        </select>

        {/* Ad-hoc recipients: an email with no account behind it at all. Typing
            more than one address here (comma/semicolon-separated) and hitting
            "add" makes the first one the rule's primary and folds the rest
            into extra_emails automatically -- see onAddTempRecipient. */}
        <div className={styles.inlineRow}>
          <input
            type="text"
            placeholder="add email(s), comma-separated…"
            value={alerts.newRecipientEmail}
            onChange={e => alerts.onNewRecipientEmailChange(e.target.value)}
          />
          <button
            type="button"
            className={styles.ghost}
            disabled={!alerts.newRecipientEmail.trim() || alerts.addingRecipient}
            onClick={alerts.onAddTempRecipient}
          >
            {alerts.addingRecipient ? 'adding…' : 'add'}
          </button>
        </div>
        {Boolean(alerts.draft.extraEmails?.length) && (
          <p className={styles.hint}>Also notifying: {alerts.draft.extraEmails.join(', ')}</p>
        )}

        {/* No name field: a rule's name IS its scope description, computed
            once at save time (scopeLabel() in S2Grid.jsx) -- there is nothing
            to type, same as the standalone UI. */}

        <button type="button" className={alerts.selecting ? styles.ghostFullOn : styles.ghostFull} onClick={alerts.onToggleSelecting}>
          {alerts.selecting ? 'Done picking cells' : 'Select grid cells on map'}
        </button>
        <p className={styles.hint}>
          {alerts.selectedTokens.length
            ? `${alerts.selectedTokens.length} cell(s) selected.`
            : (alerts.selecting ? 'click cells on the map to add them' : 'no cells selected yet.')}
        </p>

        <button
          type="button"
          className={styles.primaryBtn}
          disabled={!alerts.canSave || alerts.saving}
          onClick={alerts.onSave}
        >
          {alerts.saving ? 'Saving…' : (alerts.draft.alertType === 'tier' ? 'Create colour-change alert' : 'Create alert for this region')}
        </button>
        {alerts.error && <p className={styles.errorText}>{alerts.error}</p>}

        <div className={styles.ruleList}>
          {alerts.rulesLoading && !alerts.rulesLoaded && <p className={styles.hint}>loading alert rules…</p>}
          {!alerts.rulesLoading && !alerts.rulesError && alerts.rulesLoaded && !alerts.rules.length && <p className={styles.hint}>no alert rules yet.</p>}
          {alerts.rules.map(rule => (
            <div
              key={rule.id}
              className={`${styles.ruleItem} ${rule.active === false ? styles.ruleItemInactive : ''}`}
              onClick={() => alerts.onToggleExpandRule(rule.id)}
            >
              <div className={styles.ruleRow1}>
                <div className={styles.ruleName}>
                  {rule.name}
                  {rule.alert_type === 'tier' && <span className={styles.typeBadge}>colour</span>}
                </div>
                <span className={styles.userBadge}>{rule.user_name || '?'}</span>
              </div>

              {alerts.expandedRuleId === rule.id && (
                <div className={styles.ruleDetail} onClick={e => e.stopPropagation()}>
                  {rule.alert_type === 'tier' ? (
                    <>
                      <p className={styles.hint}>Watches this region's raw severity colour -- not scoped by country, root or event code -- and fires on green → yellow or yellow → red.</p>
                      <p className={styles.hint}>{(rule.cell_tokens || []).length} cell{(rule.cell_tokens || []).length === 1 ? '' : 's'} at S2 level {rule.cell_level}</p>
                    </>
                  ) : (
                    <>
                      <p className={styles.hint}>Country: {fmtCodes(countries, rule.countries)}</p>
                      <p className={styles.hint}>Root code: {fmtCodes(roots, rule.root_codes)}</p>
                      <p className={styles.hint}>Event code: {rule.event_codes?.length ? rule.event_codes.join(', ') : 'any'}</p>
                      <p className={styles.hint}>{(rule.cell_tokens || []).length} cell{(rule.cell_tokens || []).length === 1 ? '' : 's'} at S2 level {rule.cell_level}</p>
                    </>
                  )}
                  {Boolean(rule.extra_emails?.length) && (
                    <p className={styles.hint}>Also notifying: {rule.extra_emails.join(', ')}</p>
                  )}
                  {rule.bbox_n == null && <p className={styles.hint}>created before map preview existed -- no highlight.</p>}
                </div>
              )}

              <div className={styles.ruleActions} onClick={e => e.stopPropagation()}>
                {rule.alert_type !== 'tier' && (
                  <button type="button" disabled={alerts.testingId === rule.id} onClick={() => alerts.onTestRule(rule.id)}>
                    {alerts.testingId === rule.id ? 'testing…' : 'test now'}
                  </button>
                )}
                <button type="button" onClick={() => alerts.onDeleteRule(rule.id)}>delete</button>
              </div>
            </div>
          ))}
        </div>
      </div> : <p className={styles.hint}>Sign in to manage shared alert rules.</p>}

      <div className={styles.labelRow}>
        <span>Recent alerts</span>
        <span className={styles.hint}>New since last viewed on this browser: {alerts.unreadCount}</span>
      </div>
      {alerts.unreadError && <p className={styles.errorText}>Unread count could not refresh; showing the last successful count.</p>}
      {alerts.resourceErrors.map(item => <p key={item.label} className={styles.errorText} role="alert">{item.label}: {item.error}{item.retained && ' Showing the last successful result for this account.'} <button type="button" disabled={item.loading} onClick={item.reload}>Retry</button></p>)}
      {alerts.v41 && <ColourCountryFilter entries={alerts.log} names={countryNames} value={colourCountries} onChange={setColourCountries} inputId="s2-log-country-search" />}
      <div className={styles.bellList}>
        {alerts.logLoading && !alerts.logLoaded && <p className={styles.hint}>loading recent alerts…</p>}
        {!alerts.logLoading && !alerts.logError && alerts.logLoaded && !alerts.log.length && <p className={styles.hint}>nothing triggered yet.</p>}
        {alerts.log.length > 0 && !shownLog.length && <p className={styles.hint}>No colour-change alert has an event in the chosen countries.</p>}
        {shownLog.map(entry => {
          if (alerts.v41) return <V41DigestEntry key={entry.id} entry={entry} onNavigate={onNavigateAlert} emailEnabled={alerts.emailEnabled} onResendEmail={alerts.onResendEmail} taxaTree={taxa?.tree} onOpened={e => alerts.onMarkSeen([e.id])} />
          const urls = entry.tier_urls || []
          return (
            <div key={entry.id} className={styles.bellEntry}>
              <button
                type="button"
                className={styles.bellItem}
                onClick={() => onNavigateAlert?.(entry)}
              >
                <div className={styles.bellItemTop}>
                  <span className={styles.bellRule}>{entry.rule_name}</span>
                  <span className={styles.bellTime}>{formatWhen(entry.triggered_at)}</span>
                </div>
                <div className={styles.bellItemBody}>
                  {entry.tier_from
                    ? <><span className={sevClass(entry.tier_from)}>{entry.tier_from}</span> → <span className={sevClass(entry.tier_to)}>{entry.tier_to}</span> in {entry.place || '?'}</>
                    : <><span className={sevClass(tierOf(entry.severity, meta))}>{entry.event_code || '?'}</span> in {entry.place || entry.country || '?'}</>}
                </div>
              </button>
              {urls.length > 0 && (
                <>
                  <button
                    type="button"
                    className={styles.bellUrlsToggle}
                    onClick={() => setExpandedLogId(id => (id === entry.id ? null : entry.id))}
                  >
                    {expandedLogId === entry.id ? '▾' : '▸'} {urls.length} unique article{urls.length === 1 ? '' : 's'}
                    {entry.tier_to === 'red' ? ' (critical)' : ' (elevated)'}
                  </button>
                  {expandedLogId === entry.id && (
                    <ul className={styles.bellUrlsList}>
                      {urls.map((u, i) => (
                        <li key={i}>
                          <a href={u.url} target="_blank" rel="noreferrer">{u.url}</a>
                          <span className={styles.bellUrlsTime}>{formatDateTime(u.detected_at)}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </>
              )}
            </div>
          )
        })}
      </div>

    </div>
  )
}

// dd/mm/yyyy HH:mm <zone>, in the module's chosen zone (src/lib/dateFormat.js).
function formatWhen(value) {
  return formatDateTime(value)
}


/**
 * The account's own priority sources: a switch that starts/stops using them, plus Save / Clear. The list is stored per
 * account on the server (S2Grid's useSourcePriority); editing it means ticking sources in the Source picker below and
 * pressing Save, so there is one way to choose sources, not two.
 */
function SourcePriorityRow({ priority, filters, sources }) {
  const { saved, failed, error, saving, saveError, onSave, onClear, onOn, onOff } = priority
  const state = priorityState(filters, saved)
  const missing = savedWithoutArticles(saved, sources)
  const allowSave = canSave(filters, saved) && !saving
  const inOutMode = (filters.sourceMode || 'in') === 'out'
  return (
    <div className={styles.priorityRow} data-testid="source-priority">
      <div className={styles.priorityHead}>
        <span>My priority sources{saved.length ? ` · ${saved.length}` : ''}</span>
        {saved.length > 0 && (
          <span className={styles.priorityToggle} role="group" aria-label="Priority sources">
            <button type="button" className={state === 'on' ? styles.spanOn : ''} onClick={onOn} disabled={saving}>On</button>
            <button type="button" className={state === 'off' ? styles.spanOn : ''} onClick={onOff} disabled={saving}>Off</button>
          </span>
        )}
      </div>
      {failed && <p className={styles.errorText} role="alert">Could not read your priority sources ({error}); showing every source.</p>}
      {!failed && saved.length === 0 && (
        <p className={styles.hint}>Tick the sources you follow below, then press Save. They will be your starting filter every time you sign in. Only your account sees them.</p>
      )}
      {state === 'on' && <p className={styles.hint}>Showing only your {saved.length} priority source{saved.length === 1 ? '' : 's'}.</p>}
      {state === 'custom' && saved.length > 0 && <p className={styles.hint}>This selection differs from your saved priority sources.</p>}
      {missing.length > 0 && state === 'on' && (
        <p className={styles.hint}>No articles in this date range from: {missing.slice(0, 6).join(', ')}{missing.length > 6 ? ` +${missing.length - 6} more` : ''}.</p>
      )}
      <div className={styles.priorityActions}>
        <button type="button" onClick={() => onSave(filters.sources || [])} disabled={!allowSave}
          title={inOutMode ? 'Switch the Source filter to "Only these" to save a priority list' : 'Save the ticked sources as your priority sources'}>
          {saving ? 'Saving…' : 'Save as my priority'}
        </button>
        <button type="button" onClick={onClear} disabled={saving || !saved.length}>Clear priority</button>
      </div>
      {saveError && <p className={styles.errorText} role="alert">Could not save: {saveError}</p>}
    </div>
  )
}
