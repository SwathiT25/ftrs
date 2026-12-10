import { useMemo } from 'react'
import s2 from '../S2Grid/S2Grid.module.css'
import S2CountryFilter from '../S2Grid/S2CountryFilter'
import S2TaxonomyFilter from '../S2Grid/S2TaxonomyFilter'
import DateInput from '../../components/DateInput'
import { isDay, rangeDays } from '../S2Grid/lib/dateRange'
import { formatDate } from '../../lib/dateFormat'
import { ALL_BANDS, BAND_LABEL, LANES, countryName } from './lib/evg'

/** A scrollable tick list with all / none, the same markup and classes as the S2 grid's code filters. */
function TickList({ label, items, selected, onChange, empty, showCode = true }) {
  const set = new Set(selected)
  const toggle = (code) => onChange(set.has(code) ? selected.filter(c => c !== code) : [...selected, code])
  return (
    <div className={s2.filterBlock}>
      <div className={s2.labelRow}>
        <label>{label}</label>
        <span className={s2.picks}>
          <button type="button" onClick={() => onChange(items.map(i => i.code))}>all</button>
          <button type="button" onClick={() => onChange([])}>none</button>
        </span>
      </div>
      <div className={s2.tickList}>
        {!items.length && <p className={s2.hint}>{empty}</p>}
        {items.map(item => (
          <label key={item.code} className={s2.tickRow} title={item.title}>
            <input type="checkbox" checked={set.has(item.code)} onChange={() => toggle(item.code)} />
            {item.swatch && <i className={`${s2.sw} ${item.swatch}`} />}
            {showCode && <span className={s2.tickCode}>{item.code}</span>}
            <span className={s2.tickName}>{item.name}</span>
            {item.n != null && <span className={s2.tickCount}>{Number(item.n).toLocaleString()}</span>}
          </label>
        ))}
      </div>
    </div>
  )
}

/**
 * The EVG source's filter rail, laid out like the Instability Analysis one: title with the data window, the Source switch, the same Date block
 * (From / To, ‹ › stepping by the range's own length, "N days"), Country, Domain, then Quality, and a Severity legend. Controls that only
 * exist for the GDELT map (severity formula, thresholds, aggregation, alert rules) are left out, with a line saying why.
 */
export default function EvgLeftPanel({
  sourceSwitch, meta, days, filters, set, taxa, countries: countriesRes, onSetRange, onShiftDay, showCells, onShowCells, onReset, notes, status,
  alertsOpen = false, onToggleAlerts, alertPanel = null, actions = null,
}) {
  const countries = useMemo(() => (countriesRes?.data?.countries || []).map(c => ({ code: c.code, description: countryName(c.code), n_events: c.n_events })), [countriesRes?.data])
  // ticked countries that have no events in the range right now (the picker says so instead of silently showing an empty map)
  const emptyTicks = useMemo(() => (filters.countries || []).filter(c => !(countries.find(i => i.code === c)?.n_events > 0)), [countries, filters.countries])
  const lanes = LANES.map(l => ({ code: l.code, name: l.label }))
  const severities = ALL_BANDS.map(b => ({ code: b, name: BAND_LABEL[b], swatch: b === 'green' ? s2.swGreen : b === 'yellow' ? s2.swYellow : s2.swRed }))
  const from = filters.dateFrom, to = filters.dateTo
  const len = isDay(from) && isDay(to) ? rangeDays(from, to) : 1
  const counts = meta?.counts
  return (
    <aside className={s2.leftPanel} data-testid="evg-left">
      <header className={s2.panelHeader}>
        <div>
          <h1 className={s2.panelTitle}>INSTABILITY ANALYSIS <span className={s2.panelTitleSub}>Event intelligence</span></h1>
          <p className={s2.panelSub}>
            {days && counts
              ? `${Number(counts.ev || 0).toLocaleString()} events · ${formatDate(days.date_min)} → ${formatDate(days.date_max)}`
              : 'loading data window…'}
          </p>
        </div>
        <button type="button" className={s2.bellBtn} onClick={onToggleAlerts} aria-pressed={alertsOpen} title="Alert setting: be told about new and worsening events from all sources" aria-label="Alert setting">
          Alert setting
        </button>
      </header>
      {alertsOpen && alertPanel}
      {!alertsOpen && (<>
      {sourceSwitch}
      {notes}

      <section className={s2.filters}>
        <S2CountryFilter items={countries} loading={!countriesRes?.data} value={filters.countries} onChange={v => set({ countries: v })}
          listMode={filters.countryList} onListModeChange={m => set({ countryList: m })} emptyTicks={emptyTicks} />

        <S2TaxonomyFilter tree={taxa?.data} loading={taxa?.loading} error={taxa?.error} value={filters.taxa} onChange={v => set({ taxa: v })} />

        <TickList label="Source lane" items={lanes} selected={filters.lanes} onChange={v => set({ lanes: v })} empty="" showCode={false} />

        <div className={s2.filterBlock} data-testid="evg-date-filter">
          <div className={s2.labelRow}><label htmlFor="evg-date-from">Date range</label></div>
          <div className={s2.rangeRow}>
            <label htmlFor="evg-date-from">From</label>
            <DateInput id="evg-date-from" type="date" value={from} min={days?.date_min} max={days?.date_max}
              onChange={e => { if (e.target.value) onSetRange(e.target.value, e.target.value > to ? e.target.value : to) }} />
          </div>
          <div className={s2.rangeRow}>
            <label htmlFor="evg-date-to">To</label>
            <DateInput id="evg-date-to" type="date" value={to} min={days?.date_min} max={days?.date_max}
              onChange={e => { if (e.target.value) onSetRange(e.target.value < from ? e.target.value : from, e.target.value) }} />
          </div>
          <div className={s2.datePick}>
            <button type="button" onClick={() => onShiftDay(-1)} title={len > 1 ? `Previous ${len} days` : 'Previous day'} aria-label="Previous range">‹</button>
            <span className={s2.rangeLen}>{to ? (len > 1 ? `${len} days` : '1 day') : '…'}</span>
            <button type="button" onClick={() => onShiftDay(1)} title={len > 1 ? `Next ${len} days` : 'Next day'} aria-label="Next range">›</button>
          </div>
          <p className={s2.hint}>
            Events active during these days (an event still running counts). Days are IST. The map, the list and the Metrics all follow this range. Up to 92 days
            {days ? `; data from ${formatDate(days.date_min)} to ${formatDate(days.date_max)}.` : '.'}
          </p>
        </div>

        {actions}

        <div className={s2.filterBlock}>
          <div className={s2.labelRow}><label>Map</label></div>
          <label className={s2.tickRow}><input type="checkbox" checked={showCells} onChange={e => onShowCells(e.target.checked)} /><span className={s2.tickName}>S2 cells</span></label>
        </div>

        <div className={s2.filterBlock}>
          <div className={s2.labelRow}><label htmlFor="evg-search">Search</label></div>
          <input id="evg-search" type="text" value={filters.q} onChange={e => set({ q: e.target.value })} placeholder="headline or summary" />
        </div>
      </section>

      <section className={s2.legend} data-testid="evg-severity-filter">
        <TickList label="Severity" items={severities} selected={filters.bands || ALL_BANDS} onChange={v => set({ bands: ALL_BANDS.filter(b => v.includes(b)) })} empty="" showCode={false} />
        <p className={s2.hint} data-testid="evg-severity-hint">Only the ticked severities are shown on the grid, in the lists and in the metrics. Untick all and nothing is shown.</p>
      </section>

      <p className={s2.hint} style={{ padding: '0 14px' }}>Click a dot or grid cell on the map: its events open in a popup next to it.</p>
      <div style={{ padding: '4px 14px 12px' }}>
        <button type="button" className={s2.ghost} onClick={onReset}>Reset filters</button>
      </div>
      <footer className={s2.statusFooter}>{status}</footer>
      </>)}
    </aside>
  )
}
