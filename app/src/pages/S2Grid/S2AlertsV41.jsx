import { useEffect, useMemo, useRef, useState } from 'react'
import { buildIndex, labelFor } from './lib/taxonomyTree'
import { DELIVERY_INSTANT_TEXT, SEVERITY_CHOICES, SEVERITY_LEGEND, V41_ALERT_TYPES, V41_ALERT_WHEN, deliveryText, intervalMinutes, severitiesOf, articlesOf, contextLine, digestView, domainText, evidenceLine, eventTitle, harmLine, regionText, whatLine } from './lib/alertsV41'
import S2TaxonomyFilter from './S2TaxonomyFilter'
import S2CountryFilter from './S2CountryFilter'
import { formatDateTime, isoDayIn } from '../../lib/dateFormat'
import styles from './S2Grid.module.css'

const bandClass = band => (band === 'red' ? styles.sevRed : band === 'yellow' ? styles.sevYellow : '')
const when = value => (value ? formatDateTime(value) : '')

const domainNamerCache = new WeakMap()
/** id -> name for the domains, from the taxonomy tree, for notifications saved before they carried the domain name. */
function domainNamer(tree) {
  if (!tree) return undefined
  if (!domainNamerCache.has(tree)) {
    const index = buildIndex(tree)
    domainNamerCache.set(tree, id => { const l = labelFor(id, index); return l === id ? '' : l })
  }
  return domainNamerCache.get(tree)
}

/** Everything that contributed to one notified event: headline, DOMAIN (never topic/category), what and who, place, times,
 * harm, evidence and every linked article with its publisher and link. */
function SourceItem({ it, nameOf, onTrack }) {
  const arts = articlesOf(it)
  const total = Math.max(Number(it.n_linked) || 0, arts.length)
  return (
    <li
      className={`${styles.srcItem} ${onTrack ? styles.srcClickable : ''}`}
      data-testid="v41-source"
      role={onTrack ? 'button' : undefined}
      tabIndex={onTrack ? 0 : undefined}
      title={onTrack ? 'Show this event on the map' : undefined}
      onClick={onTrack ? () => onTrack(it) : undefined}
      onKeyDown={onTrack ? e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onTrack(it) } } : undefined}
    >
      <div className={styles.srcTitle}>
        <span className={bandClass(it.band)}>{it.band}</span> {eventTitle(it, nameOf)}
        {onTrack && <span className={styles.srcTrack}>Show on map ›</span>}
      </div>
      <div className={styles.srcMeta} data-testid="v41-domain">Domain: {domainText(it, nameOf)}</div>
      {whatLine(it) && <div className={styles.srcMeta}>What: {whatLine(it)}</div>}
      <div className={styles.srcMeta}>Where: {[it.place, it.country].filter(Boolean).join(', ') || 'unknown place'}</div>
      <div className={styles.srcMeta}>Event {when(it.event_time)}{it.labelled_at ? ` · labelled ${when(it.labelled_at)}` : ''}</div>
      {harmLine(it) && <div className={styles.srcMeta}>Harm: {harmLine(it)}</div>}
      {contextLine(it) && <div className={styles.srcMeta}>{contextLine(it)}</div>}
      <div className={styles.srcMeta}>{evidenceLine(it)}</div>
      {arts.length > 0 && (
        <details className={styles.srcArticles} data-testid="v41-articles" onClick={e => e.stopPropagation()}>
          <summary>{total} linked article{total === 1 ? '' : 's'}{total > arts.length ? ` (${arts.length} listed)` : ''}</summary>
          <ul className={styles.bellUrlsList}>
            {arts.map(a => (
              <li key={a.url} className={styles.srcMeta}>
                {a.title ? `${a.title} — ` : ''}
                <a href={a.url} target="_blank" rel="noreferrer" onClick={e => e.stopPropagation()}>{a.source || a.url}</a>
                {a.mentioned_at ? ` · ${when(a.mentioned_at)}` : ''}
              </li>
            ))}
          </ul>
        </details>
      )}
      {it.also_events > 0 && <div className={styles.srcMeta}>{it.also_events} other event{it.also_events === 1 ? '' : 's'} from the same article {it.also_events === 1 ? 'is' : 'are'} part of this alert</div>}
    </li>
  )
}

/** The events of an alert that sit in the cell the click flies to: their ids and every article link, so the popup can mark
 * those articles (it lists one row per article, so an event's own id is not always the row that shows its article). */
function alertTargets(view) {
  const token = view.navigate?.cell_token
  const cells = view.items.filter(it => !token || it.cell_token === token)
  const events = view.tier ? cells.flatMap(c => c.events || []) : cells
  return {
    eventIds: events.map(e => e.globaleventid).filter(id => id != null),
    urls: events.flatMap(e => [e.url, ...(e.articles || []).map(a => a.url)]).filter(Boolean),
    // the alert's own snapshot of each event, for the popup's "Triggered this alert" list (the live map data may have moved on)
    items: events.map(e => ({
      globaleventid: e.globaleventid, url: e.url, title: e.title, source: e.source, place: e.place, event_time: e.event_time,
      band: e.band, event_type: e.event_type, actor1: e.actor1, actor2: e.actor2, domain: e.domain, domain_id: e.domain_id,
      category_id: e.category_id, category_path: e.category_path,
      articles: (e.articles || []).slice(0, 3),
    })),
  }
}

/** One notification: ONE digest per rule per run, with each listed event's source details expandable. */
export function V41DigestEntry({ entry, onNavigate, emailEnabled = false, onResendEmail, taxaTree, onOpened, onTrack, dayOf }) {
  const [open, setOpen] = useState(false)
  // The map shows the day the alert was raised on (S2 days are IST days unless the caller says how to cut them).
  const alertDay = entry.triggered_at ? (dayOf || (iso => isoDayIn(iso, 'Asia/Kolkata')))(entry.triggered_at) : null
  const view = digestView(entry)
  const nameOf = domainNamer(taxaTree)
  return (
    <div className={styles.bellEntry} data-testid="v41-digest">
      <button
        type="button"
        className={styles.bellItem}
        onClick={() => { if (view.navigate) onNavigate?.({ ...view.navigate, day: alertDay, ...alertTargets(view) }); if (entry.seen === false) onOpened?.(entry) }}
      >
        <div className={styles.bellItemTop}>
          <span className={styles.bellRule}>{view.title}</span>
          <span className={styles.bellTime}>{when(entry.triggered_at)}</span>
        </div>
        <div className={styles.bellItemBody}>
          {view.kind === 'stalled' ? view.line : <span className={bandClass(view.band)}>{view.line}</span>}
          {entry.seen === false && <span className={styles.typeBadge}>new</span>}
          {view.tier && <span className={styles.typeBadge}>colour</span>}
          {view.instant && <span className={styles.typeBadge}>instant</span>}
          {view.owner && <span className={styles.ownerBadge} title="Set by">{view.owner}</span>}
        </div>
      </button>
      {view.kind === 'digest' && (
        <div className={styles.srcMeta} style={{ padding: '2px 6px' }} data-testid="v41-email-status">
          {view.emailStatus === 'sent' && 'E-mail: sent'}
          {view.emailStatus === 'failed' && `E-mail: failed${view.emailError ? ` (${view.emailError})` : ''}`}
          {view.emailStatus === 'disabled' && 'E-mail: not sent (e-mail alerts are off on this server)'}
          {view.emailStatus === 'no_recipient' && 'E-mail: not sent (no address on this alert)'}
          {view.emailStatus === 'no_smtp' && 'E-mail: not sent (mail server not configured)'}
          {emailEnabled && view.emailStatus !== 'sent' && onResendEmail && (
            <> · <button type="button" className={styles.ghost} onClick={() => onResendEmail(entry.id)}>send e-mail</button></>
          )}
          {emailEnabled && view.emailStatus === 'sent' && onResendEmail && (
            <> · <button type="button" className={styles.ghost} onClick={() => onResendEmail(entry.id)}>send again</button></>
          )}
        </div>
      )}
      {view.items.length > 0 && (
        <>
          <button type="button" className={styles.bellUrlsToggle} onClick={() => { if (!open && entry.seen === false) onOpened?.(entry); setOpen(o => !o) }}>
            {open ? '▾' : '▸'} {view.tier
              ? `${view.shown} cell${view.shown === 1 ? '' : 's'} with the events behind them`
              : `${view.shown} event${view.shown === 1 ? '' : 's'} with sources${view.more ? ` (+${view.more} more)` : ''}`}
          </button>
          {open && (view.tier ? (
            <ul className={styles.bellUrlsList}>
              {view.items.map(c => (
                <li key={c.cell_token} data-testid="v41-cell-change">
                  <div className={styles.srcTitle}>
                    Cell {c.cell_token}: <span>{c.tier_from}</span> → <span className={bandClass(c.tier_to)}>{c.tier_to}</span>
                    {c.n_events != null ? <span className={styles.srcMeta}> · {c.n_events} events today</span> : null}
                  </div>
                  <ul className={styles.bellUrlsList}>{(c.events || []).map(it => <SourceItem key={it.globaleventid} it={it} nameOf={nameOf} onTrack={onTrack} />)}</ul>
                </li>
              ))}
            </ul>
          ) : (
            <ul className={styles.bellUrlsList}>
              {view.items.map(it => <SourceItem key={it.globaleventid} it={it} nameOf={nameOf} onTrack={onTrack} />)}
            </ul>
          ))}
        </>
      )}
    </div>
  )
}

function scopeText(rule, index, names) {
  const taxa = (rule.taxa || []).map(c => (index ? labelFor(c, index) : c))
  return {
    taxa: taxa.length ? taxa.join(', ') : 'any category',
    region: regionText({ countries: rule.countries || [], nCells: (rule.cell_tokens || []).length, names }),
  }
}

/** The taxonomy alert builder + rule list. Taxonomy and countries are picked INSIDE the form. */
export function V41AlertBuilder({ alerts, taxa, countries, countriesLoading }) {
  const taxaTree = taxa?.tree
  const index = useMemo(() => (taxaTree ? buildIndex(taxaTree) : null), [taxaTree])
  const draft = alerts.draft
  const editing = alerts.editingId !== null
  const isTier = draft.alertType === 'tier'
  const picked = (draft.taxa || []).length
  const pickedCountries = (draft.countries || []).length
  const countryNames = useMemo(() => Object.fromEntries((countries || []).map(c => [c.code, c.description || c.name || c.code])), [countries])
  const formNotice = alerts.notice && (alerts.notice.id == null || !alerts.rules.some(r => r.id === alerts.notice.id)) ? alerts.notice : null

  // The form. Creating shows it at the top; EDITING shows it inside the card of the alert being edited, right where
  // the Edit button was clicked (and scrolls it into view), so nobody has to scroll up to find it.
  const formRef = useRef(null)
  useEffect(() => {
    if (editing && formRef.current) formRef.current.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
  }, [editing, alerts.editingId])
  const formNode = (
    <div ref={formRef} data-testid="v41-alert-form" className={editing ? styles.editInline : undefined}>
      <div className={styles.labelRow}>
        <span>{editing ? 'Edit alert' : 'Set an alert'}</span>
        {editing && <button type="button" className={styles.ghost} onClick={alerts.onCancelEdit}>cancel edit</button>}
      </div>
      <div className={styles.typeToggle} role="group" aria-label="Alert type" data-testid="v41-type-toggle">
        {V41_ALERT_TYPES.map(t => (
          <button
            key={t.id}
            type="button"
            className={draft.alertType === t.id ? styles.typeOn : ''}
            disabled={editing && draft.alertType !== t.id}
            title={t.hint}
            onClick={() => alerts.onDraftChange({ alertType: t.id })}
          >{t.label}</button>
        ))}
      </div>
      <p className={styles.hint} data-testid="v41-type-hint">
        {isTier
          ? <>Alerts when the <b>colour</b> of a grid cell in your region gets worse ({SEVERITY_LEGEND}), using the same
              colours as the map. No taxonomy needed. The first check only records the current colours; improvements never alert.</>
          : <>Alerts on <b>new</b> events only (newly labelled, label agreement ≥ 0.8) anywhere in your region, for the
              categories you choose, at or above the severity below.</>}
        {' '}Your <b>region</b> is the whole countries you tick <b>plus</b> the grid cells you pick on the map; a cell inside a
        ticked country is already covered by it. {V41_ALERT_WHEN} You are notified here, and by e-mail when it is on.
      </p>

      <input
        type="text"
        placeholder="alert name (optional)"
        value={draft.name || ''}
        onChange={e => alerts.onDraftChange({ name: e.target.value })}
        aria-label="Alert name"
      />

      <details className={styles.alertPick} open>
        <summary data-testid="v41-pick-summary">
          {isTier ? 'Region to watch' : `What to watch: ${picked ? `${picked} taxonomy node${picked === 1 ? '' : 's'}` : 'any category'}`}
          {' · '}{regionText({ countries: draft.countries || [], nCells: alerts.selectedTokens.length, names: countryNames })}
        </summary>
        {!isTier && (
          <div data-testid="v41-pick-taxonomy">
            <S2TaxonomyFilter
              tree={taxaTree}
              loading={taxa?.loading}
              error={taxa?.error}
              value={draft.taxa || []}
              onChange={v => alerts.onDraftChange({ taxa: v })}
              inputId="s2-alert-taxa-search"
            />
          </div>
        )}
        <p className={styles.hint}>Countries below are watched completely: every event or grid cell in them counts.</p>
        <div data-testid="v41-pick-countries">
          <S2CountryFilter
            items={countries || []}
            loading={countriesLoading}
            value={draft.countries || []}
            onChange={v => alerts.onDraftChange({ countries: v })}
            inputId="s2-alert-country-search"
            showCounts={false}
          />
        </div>
      </details>

      <label className={styles.hint} htmlFor="s2-alert41-user">Alert recipient</label>
      <select
        id="s2-alert41-user"
        value={draft.recipient}
        onChange={e => alerts.onDraftChange({ recipient: e.target.value })}
      >
        <option value="">{alerts.usersLoading ? 'loading recipients…' : alerts.usersError ? 'Recipients unavailable — retry above' : alerts.users.length ? 'select a recipient…' : 'No recipients available'}</option>
        {alerts.users.map(u => (
          <option key={`u:${u.id}`} value={`u:${u.id}`}>{u.email ? `${u.name} (${u.email})` : u.name}</option>
        ))}
      </select>
      <input
        type="text"
        placeholder="also notify (emails, comma-separated)…"
        value={draft.extraEmailsText || ''}
        onChange={e => alerts.onDraftChange({ extraEmailsText: e.target.value })}
        aria-label="Additional recipient emails"
      />

      <div className={styles.hint}>Severity (tick the ones to be alerted about)</div>
      <div data-testid="v41-severity">
        {SEVERITY_CHOICES.map(([k, label]) => {
          const off = isTier && k === 'green'
          return (
            <label key={k} className={styles.alertCheck} title={off ? 'A grid cell cannot turn Normal: it only alerts when it gets worse' : undefined} style={off ? { opacity: 0.5 } : undefined}>
              <input type="checkbox" checked={!off && Boolean(draft.sev?.[k])} disabled={off} data-testid={`v41-sev-${k}`}
                onChange={e => alerts.onDraftChange({ sev: { ...draft.sev, [k]: e.target.checked } })} />{label}
            </label>
          )
        })}
      </div>
      <p className={styles.hint} data-testid="v41-severity-legend">Severity: {SEVERITY_LEGEND}.</p>

      <div className={styles.hint}>How often to receive alerts</div>
      <div data-testid="v41-delivery">
        <label className={styles.alertCheck}><input type="radio" name="v41-mode" checked={draft.deliveryMode !== 'interval'} onChange={() => alerts.onDraftChange({ deliveryMode: 'instant' })} data-testid="v41-mode-instant" />{DELIVERY_INSTANT_TEXT}</label>
        <label className={styles.alertCheck}><input type="radio" name="v41-mode" checked={draft.deliveryMode === 'interval'} onChange={() => alerts.onDraftChange({ deliveryMode: 'interval' })} data-testid="v41-mode-interval" />Time interval: the gap between one alert and the next</label>
        {draft.deliveryMode === 'interval' && (
          <div className={styles.alertInline}>
            <label className={styles.hint}><input type="number" min={0} max={24} value={draft.hours ?? 1} onChange={e => alerts.onDraftChange({ hours: e.target.value })} aria-label="Hours" data-testid="v41-hours" /> hours</label>
            <label className={styles.hint}><input type="number" min={0} max={59} value={draft.minutes ?? 0} onChange={e => alerts.onDraftChange({ minutes: e.target.value })} aria-label="Minutes" data-testid="v41-minutes" /> minutes</label>
            {intervalMinutes(draft.hours, draft.minutes) == null && <span className={styles.errorText}>between 1 minute and 24 hours</span>}
          </div>
        )}
        <label className={styles.hint}>Most per day <input type="number" min={1} max={500} value={draft.dailyCap ?? 50} onChange={e => alerts.onDraftChange({ dailyCap: e.target.value })} aria-label="Most alerts per day" data-testid="v41-daily-cap" style={{ width: 80 }} /></label>
        <p className={styles.hint}>Each event is sent once, never repeated{draft.deliveryMode === 'interval' ? '; what is found between two alerts is sent together in the next one' : ''}.</p>
      </div>

      <button type="button" className={alerts.selecting ? styles.ghostFullOn : styles.ghostFull} onClick={alerts.onToggleSelecting}>
        {alerts.selecting ? 'Done picking cells' : (alerts.selectedTokens.length ? 'Add more grid cells' : 'Add grid')}
      </button>
      <p className={styles.hint}>
        {alerts.selectedTokens.length
          ? `${alerts.selectedTokens.length} cell(s) selected${pickedCountries ? '; cells entirely inside a ticked country are dropped when you save, the country covers them' : ''}.`
          : (alerts.selecting ? 'click cells on the map to add them' : (pickedCountries ? 'no extra cells: the whole country is watched.' : 'no cells selected yet: pick cells on the map or tick a country.'))}
      </p>

      {alerts.selectedTokens.length > 0 && (
        <div className={styles.cellChips} data-testid="v41-cell-chips">
          {alerts.selectedTokens.map(t => <button key={t} type="button" className={styles.cellChip} onClick={() => alerts.onToggleCellToken(t)} title="Remove this cell">cell {t} ✕</button>)}
        </div>
      )}

      <button type="button" className={styles.primaryBtn} disabled={!alerts.canSave || alerts.saving} onClick={alerts.onSave}>
        {alerts.saving ? 'Saving…' : (editing ? 'Save changes' : (isTier ? 'Create grid instability alert' : 'Create taxonomy alert'))}
      </button>
      {alerts.error && <p className={styles.errorText}>{alerts.error}</p>}
      {formNotice && <p className={styles.v41Notice} role="status" data-testid="v41-notice">{formNotice.text}</p>}
    </div>
  )

  // One rule card (shared by the "Your alerts" and "Everyone's alerts" lists).
  const renderRule = (rule) => {
    const s = scopeText(rule, index, countryNames)
    const ruleNotice = alerts.notice && alerts.notice.id === rule.id ? alerts.notice : null
    return (
      <div
        key={rule.id}
        className={`${styles.ruleItem} ${rule.active === false ? styles.ruleItemInactive : ''} ${alerts.editingId === rule.id ? styles.ruleItemEditing : ''}`}
        onClick={() => alerts.onToggleExpandRule(rule.id)}
        data-testid="v41-rule"
      >
        <div className={styles.ruleRow1}>
          <div className={styles.ruleName}>
            {rule.name}
            {rule.alert_type === 'tier' && <span className={styles.typeBadge}>grid</span>}
            {rule.active === false && <span className={styles.typeBadge}>paused</span>}
          </div>
          <span className={styles.userBadge} title={rule.mine ? 'You set this alert' : 'Set by'}>{rule.mine ? 'you' : (rule.owner_name || 'unknown')}</span>
        </div>
        {alerts.expandedRuleId === rule.id && (
          <div className={styles.ruleDetail} onClick={e => e.stopPropagation()}>
            {rule.alert_type === 'tier' ? (
              <>
                <p className={styles.hint}>Grid instability: alerts when a cell of the region turns {severitiesOf(rule).map(x => ({ red: 'Critical', yellow: 'Elevated' })[x]).filter(Boolean).join(' or ')} (map colours: yellow ≥ {rule.hybrid_yellow}, red ≥ {rule.hybrid_red}, {rule.agg_mode === 'count' ? 'count' : 'mean'} aggregation). Not scoped by category.</p>
                <p className={styles.hint}>Region: {s.region}</p>
              </>
            ) : (
              <>
                <p className={styles.hint}>Category: {s.taxa}</p>
                <p className={styles.hint}>Region: {s.region}</p>
                <p className={styles.hint}>Severity: {severitiesOf(rule).map(x => ({ red: 'Critical', yellow: 'Elevated', green: 'Normal' })[x]).join(', ')} · label agreement ≥ {rule.min_agreement}</p>
              </>
            )}
            <p className={styles.hint}>Delivery: {deliveryText(rule)} · most {rule.daily_cap} per day</p>
            <p className={styles.hint}>Grid cells at S2 level {rule.cell_level}{rule.last_run_at ? '' : ' · first check pending'}</p>
            <p className={styles.hint}>Notifies: {rule.user_name || 'no account'}{rule.extra_emails?.length ? `, ${rule.extra_emails.join(', ')}` : ''}</p>
            {rule.last_run_at && <p className={styles.hint}>Last run {when(rule.last_run_at)}</p>}
            {rule.last_error && <p className={styles.errorText}>Last check failed: {rule.last_error}</p>}
          </div>
        )}
        {alerts.editingId === rule.id && <div onClick={e => e.stopPropagation()}>{formNode}</div>}
        {ruleNotice && <p className={styles.v41Notice} role="status" data-testid="v41-notice">{ruleNotice.text}</p>}
        {rule.can_edit && (
          <div className={styles.ruleActions} onClick={e => e.stopPropagation()}>
            <button type="button" disabled={alerts.runningId === rule.id || rule.active === false} onClick={() => alerts.onRunRule(rule.id)} title="Check the latest data now and notify">
              {alerts.runningId === rule.id ? 'running…' : 'run now'}
            </button>
            <button type="button" disabled={alerts.testingId === rule.id || rule.active === false} onClick={() => alerts.onTestRule(rule.id)} title="Show what would alert, without sending anything">
              {alerts.testingId === rule.id ? 'checking…' : 'preview'}
            </button>
            <button type="button" onClick={() => alerts.onEditRule(rule)}>edit</button>
            <button type="button" onClick={() => alerts.onToggleRuleActive(rule)}>{rule.active === false ? 'resume' : 'pause'}</button>
            <button type="button" onClick={() => alerts.onDeleteRule(rule.id)}>delete</button>
          </div>
        )}
      </div>
    )
  }
  const list = (title, rules, empty, testId) => (
    <section data-testid={testId}>
      <div className={styles.labelRow}><span>{title} <span className={styles.hint}>({rules.length})</span></span></div>
      <div className={styles.ruleList}>
        {alerts.rulesLoading && !alerts.rulesLoaded && <p className={styles.hint}>loading alerts…</p>}
        {!alerts.rulesLoading && !alerts.rulesError && alerts.rulesLoaded && !rules.length && <p className={styles.hint}>{empty}</p>}
        {rules.map(renderRule)}
      </div>
    </section>
  )
  const mine = alerts.rules.filter(r => r.mine)
  const others = alerts.rules.filter(r => !r.mine)

  return (
    <div className={styles.alertBuilder} data-testid="v41-alert-builder">
      {!editing && <div className={styles.alertScroll} data-testid="v41-form-scroll">{formNode}</div>}

      <div className={styles.alertListScroll} data-testid="v41-lists-scroll">
        {list('Your alerts', mine, 'You have not set any alert yet.', 'v41-my-alerts')}
        {alerts.isAdmin && list("Everyone's alerts", others, "Nobody else has set an alert.", 'v41-all-alerts')}
      </div>
    </div>
  )
}
