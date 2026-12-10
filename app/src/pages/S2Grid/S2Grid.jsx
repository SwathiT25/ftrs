import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import TopBar from '../../layout/TopBar'
import { MODULES } from '../../data/modules'
import { S2_ENDPOINTS, S2_REPORT_ALERTS, s2Post, s2Query } from './api'
import { useDebounced, useKeepWhileLoading, useS2Resource } from './useS2Data'
import { buildKey, describeFreshness } from './lib/freshness'
import DashboardFrame from './DashboardFrame'
import { useRailFrame } from './useRailFrame'
import S2LeftPanel from './S2LeftPanel'
import S2Map from './S2Map'
import S2EventPopup from './S2EventPopup'
import { alertItemLink } from './lib/alertCell'
import ValidationDrawer from './ValidationDrawer'
import AlertPopup from './AlertPopup'
import AlertBell from './AlertBell'
import TrendingIcon from './TrendingIcon'
import NewsMonitoringIcon from './NewsMonitoringIcon'
import AlertCenter from './AlertCenter'
import { useValidatedUrls } from './useValidatedUrls'
import S2MetricsPanel from './S2MetricsPanel'
import { useAuth } from '../../auth/AuthContext'
import { useSourcePriority } from './useSourcePriority'
import { priorityState, withPriorityOff, withPriorityOn } from './lib/sourcePriority'
import { dedupeEventsByUrl, resolveEventUrl } from './eventUrl'
import { buildCodeParams, dateScopeParams, sourceParams, withDay, withRange } from './lib/params'
import { activePreset, presetRange, rangeLabel, shiftRange } from './lib/dateRange'
import { cellContaining, s2TokenLevel, zoomForLevel } from './lib/cellToken'
import { countryListParams } from './lib/countries'
import { dayLabel, trackProblem } from './lib/alertCenter'
import { isEvgEntry, isEvgEventId } from './lib/alertSource'
import { buildRulePayload, canSaveV41, normalisedText, colourFromFilters, describeRun, describeTest, emailText, emptyDraft, ruleToDraft } from './lib/alertsV41'
import { formatDate } from '../../lib/dateFormat'
import styles from './S2Grid.module.css'

const MODULE_ID = 8

// Severity colour mode, remembered the same way -- 'weighted' (the original ALPHA/BETA/GAMMA
// blend) is the default; 'goldstein' is the full -10..+10 Goldstein-scale gradient (red < -2,
// amber -2..+2, green > +2). See s2grid_backend/service.py's SEV_EXPR_BY_MODE/_color_mode.
const COLOR_MODE_KEY = 's2grid.colorMode.v1'
const DEFAULT_COLOR_MODE = 'weighted'

// Taxonomy v4.1 mode only (meta.source === 'v41'): the third severity option, the tmc v1.3 score ('hybrid'
// on the wire), with its own yellow/red cuts. Defaults match HYBRID_*_DEFAULT in service_v41.py;
// meta.hybrid_defaults is the live source of truth. A persisted 'hybrid' is treated as 'weighted' against a
// backend that does not know it (thematic mode), so those request URLs stay exactly what they were.
const HYBRID_BOUNDS_KEY = 's2grid.hybridBounds.v1'
const DEFAULT_HYBRID_YELLOW = 0.12
const DEFAULT_HYBRID_RED = 0.67

// Ticked taxonomy nodes (the minimal code set from lib/taxonomyTree.js), v4.1 mode only.
const TAXA_KEY = 's2grid.taxa.v41'

// Label quality (v4.1 only): fixed at the server default, label agreement >= 0.8. There is no UI control and nothing is
// persisted, so a value saved by an earlier build cannot switch the filter off. Mirrors QUALITY_* in service_v41.py.
const DEFAULT_QUALITY = 'default'

// User-adjustable red/green thresholds for goldstein mode (GoldsteinThresholdBar.jsx),
// remembered the same way. Must match GOLDSTEIN_RED_DEFAULT/GOLDSTEIN_GREEN_DEFAULT in
// s2grid_backend/service.py -- api_meta's goldstein_defaults is the live source of truth (see
// the effect below); these are only what a first-ever visit renders before that response lands.
const GOLDSTEIN_BOUNDS_KEY = 's2grid.goldsteinBounds.v1'
const DEFAULT_GOLDSTEIN_RED = -2
const DEFAULT_GOLDSTEIN_GREEN = 2

// User-adjustable yellow/red thresholds for weighted mode (WeightedThresholdBar.jsx), remembered
// the same way as the Goldstein bounds above. Must match WEIGHTED_YELLOW_DEFAULT/
// WEIGHTED_RED_DEFAULT in s2grid_backend/service.py -- api_meta's weighted_defaults is the live
// source of truth (see the effect below); these are only what a first-ever visit renders before
// that response lands.
const WEIGHTED_BOUNDS_KEY = 's2grid.weightedBounds.v1'
const DEFAULT_WEIGHTED_YELLOW = 0.34
const DEFAULT_WEIGHTED_RED = 0.67

// Group-aggregation mode: how a cell/dot's many individual events combine into one displayed
// tier -- orthogonal to colorMode (which only picks the per-event *scoring formula*). 'mean'
// (arithmetic mean of the group's severities, the original behaviour) is the default; 'count'
// is the non-compensatory rule (one qualifying critical event colours the whole group red
// regardless of how many routine events surround it). See s2grid_backend/service.py's
// AGG_MODES/_group_tier.
const AGG_MODE_KEY = 's2grid.aggMode.v1'
const DEFAULT_AGG_MODE = 'mean'

// User-adjustable corroboration counts for 'count' mode (AggregationThresholdBar.jsx),
// remembered the same way as the Goldstein bounds above. Must match AGG_CRITICAL_MIN_DEFAULT/
// AGG_ELEVATED_MIN_DEFAULT in s2grid_backend/service.py -- api_meta's agg_defaults is the live
// source of truth (see the effect below); these are only what a first-ever visit renders
// before that response lands.
const AGG_THRESHOLDS_KEY = 's2grid.aggThresholds.v1'
const DEFAULT_AGG_CRITICAL_MIN = 1
const DEFAULT_AGG_ELEVATED_MIN = 1

// The click-through event/URL list's row-count cap -- matches api_events' own default and
// ceiling (EVENTS_MAX_LIMIT in s2grid_backend/service.py) exactly, so "LOAD MORE" always
// asks for a size the backend actually honors.
const DEFAULT_EVENTS_LIMIT = 1000
const MAX_EVENTS_LIMIT = 2000

function readColorMode() {
  try {
    const v = localStorage.getItem(COLOR_MODE_KEY)
    return v === 'goldstein' || v === 'weighted' || v === 'hybrid' ? v : DEFAULT_COLOR_MODE
  } catch {
    return DEFAULT_COLOR_MODE
  }
}

function readGoldsteinBounds() {
  try {
    const saved = JSON.parse(localStorage.getItem(GOLDSTEIN_BOUNDS_KEY))
    const red = Number(saved?.red)
    const green = Number(saved?.green)
    if (Number.isFinite(red) && Number.isFinite(green) && red < green) {
      return { goldsteinRed: red, goldsteinGreen: green }
    }
  } catch { /* private mode or malformed JSON */ }
  return { goldsteinRed: DEFAULT_GOLDSTEIN_RED, goldsteinGreen: DEFAULT_GOLDSTEIN_GREEN }
}

function readWeightedBounds() {
  try {
    const saved = JSON.parse(localStorage.getItem(WEIGHTED_BOUNDS_KEY))
    const yellow = Number(saved?.yellow)
    const red = Number(saved?.red)
    if (Number.isFinite(yellow) && Number.isFinite(red) && yellow < red) {
      return { weightedYellow: yellow, weightedRed: red }
    }
  } catch { /* private mode or malformed JSON */ }
  return { weightedYellow: DEFAULT_WEIGHTED_YELLOW, weightedRed: DEFAULT_WEIGHTED_RED }
}

function readHybridBounds() {
  try {
    const saved = JSON.parse(localStorage.getItem(HYBRID_BOUNDS_KEY))
    const yellow = Number(saved?.yellow)
    const red = Number(saved?.red)
    if (Number.isFinite(yellow) && Number.isFinite(red) && yellow < red) {
      return { hybridYellow: yellow, hybridRed: red }
    }
  } catch { /* private mode or malformed JSON */ }
  return { hybridYellow: DEFAULT_HYBRID_YELLOW, hybridRed: DEFAULT_HYBRID_RED }
}

function readTaxa() {
  try {
    const saved = JSON.parse(localStorage.getItem(TAXA_KEY))
    return Array.isArray(saved) ? saved.filter(c => typeof c === 'string') : []
  } catch {
    return []
  }
}

function readAggMode() {
  try {
    const v = localStorage.getItem(AGG_MODE_KEY)
    return v === 'mean' || v === 'count' ? v : DEFAULT_AGG_MODE
  } catch {
    return DEFAULT_AGG_MODE
  }
}

function readAggThresholds() {
  try {
    const saved = JSON.parse(localStorage.getItem(AGG_THRESHOLDS_KEY))
    const criticalMin = Number(saved?.criticalMin)
    const elevatedMin = Number(saved?.elevatedMin)
    if (Number.isInteger(criticalMin) && criticalMin >= 0
        && Number.isInteger(elevatedMin) && elevatedMin >= 0) {
      return { aggCriticalMin: criticalMin, aggElevatedMin: elevatedMin }
    }
  } catch { /* private mode or malformed JSON */ }
  return { aggCriticalMin: DEFAULT_AGG_CRITICAL_MIN, aggElevatedMin: DEFAULT_AGG_ELEVATED_MIN }
}

/**
 * S2 grid dashboard: filter rail, severity map, metrics rail.
 *
 * Deliberately not wrapped in AppShell. That component hard-wires LeftSubMenu
 * and RightMenu around its children, and this page needs its own two rails --
 * the same reason AdsBData composes its own panels. TopBar is still reused so
 * the page header matches every other module.
 *
 * State ownership: this component owns the filters, the viewport and the
 * selection; the panels are presentational and the map is driven imperatively.
 * Every request is built here as a URL string, which is what lets useS2Resource
 * abort the previous one whenever any input changes.
 */
export default function S2Grid({ sourceSwitch = null, notif, pendingAlert = null, onAlertConsumed = null, onAlertToEvg = null }) {
  const module = MODULES.find(m => m.id === MODULE_ID)

  const [filters, setFilters] = useState({
    countries: [],
    countryList: 'events',
    sources: [],
    sourceMode: 'in',
    prioritySources: [],   // the account's saved priority sources while that switch is ON, else [] (lib/sourcePriority.js)
    roots: [],
    codes: [],
    taxa: readTaxa(),
    quality: DEFAULT_QUALITY,
    date: '',
    dateFrom: '',      // first day of the From-To range (taxonomy v4.1); `date` is its last day. '' = a one-day range
    allDates: false,
    showGrid: true,
    showBorders: true,
    showPoints: true,
    growOnly: false,
    colorMode: readColorMode(),
    ...readGoldsteinBounds(),  // -> goldsteinRed, goldsteinGreen
    ...readWeightedBounds(),  // -> weightedYellow, weightedRed
    ...readHybridBounds(),  // -> hybridYellow, hybridRed (v4.1 mode only)
    aggMode: readAggMode(),
    ...readAggThresholds(),  // -> aggCriticalMin, aggElevatedMin
  })
  const [viewport, setViewport] = useState(null)
  const [span, setSpan] = useState('1d')
  const [selection, setSelection] = useState(null)
  // A clicked event row narrows the news panel to that one event without
  // disturbing the map selection the metrics panel is scoped to.
  const [newsEventId, setNewsEventId] = useState(null)
  const frame = useRailFrame()
  const { rails, toggleRail, resizeSignal } = frame
  // A clicked bell/alert-log entry: flies the map there and, once the redraw
  // lands, tries to auto-click the matching cell so the panels pick up its
  // stats too. Bumping `nonce` lets the same entry be clicked twice in a row.
  const [navigateTo, setNavigateTo] = useState(null)

  useEffect(() => {
    try { localStorage.setItem(COLOR_MODE_KEY, filters.colorMode) } catch { /* private mode */ }
  }, [filters.colorMode])

  useEffect(() => {
    try {
      localStorage.setItem(GOLDSTEIN_BOUNDS_KEY,
        JSON.stringify({ red: filters.goldsteinRed, green: filters.goldsteinGreen }))
    } catch { /* private mode */ }
  }, [filters.goldsteinRed, filters.goldsteinGreen])

  useEffect(() => {
    try {
      localStorage.setItem(WEIGHTED_BOUNDS_KEY,
        JSON.stringify({ yellow: filters.weightedYellow, red: filters.weightedRed }))
    } catch { /* private mode */ }
  }, [filters.weightedYellow, filters.weightedRed])

  useEffect(() => {
    try {
      localStorage.setItem(HYBRID_BOUNDS_KEY,
        JSON.stringify({ yellow: filters.hybridYellow, red: filters.hybridRed }))
    } catch { /* private mode */ }
  }, [filters.hybridYellow, filters.hybridRed])

  useEffect(() => {
    try { localStorage.setItem(TAXA_KEY, JSON.stringify(filters.taxa)) } catch { /* private mode */ }
  }, [filters.taxa])

  useEffect(() => {
    try { localStorage.setItem(AGG_MODE_KEY, filters.aggMode) } catch { /* private mode */ }
  }, [filters.aggMode])

  useEffect(() => {
    try {
      localStorage.setItem(AGG_THRESHOLDS_KEY,
        JSON.stringify({ criticalMin: filters.aggCriticalMin, elevatedMin: filters.aggElevatedMin }))
    } catch { /* private mode */ }
  }, [filters.aggCriticalMin, filters.aggElevatedMin])

  // ---- data window --------------------------------------------------------
  // Which backend source answers (meta.source === 'v41', else the thematic one) is only known once
  // meta lands, and useS2Resource blanks `meta` while a refetch is in flight -- so the source and the
  // last good meta are kept in state. Nothing but meta is requested before that (`ready` below).
  const [metaStable, setMetaStable] = useState(null)
  const isV41 = metaStable?.source === 'v41'
  // A persisted 'hybrid' means nothing to the thematic backend. In the taxonomy view the original 'weighted' option is
  // hidden (its button is gone), so a saved or default 'weighted' is shown and sent as 'hybrid' ("Algorithm Based").
  const colorMode = !isV41 && filters.colorMode === 'hybrid' ? DEFAULT_COLOR_MODE
    : isV41 && filters.colorMode === 'weighted' ? 'hybrid'
    : filters.colorMode
  const view = useMemo(() => (colorMode === filters.colorMode ? filters : { ...filters, colorMode }), [filters, colorMode])

  const metaUrl = `${S2_ENDPOINTS.meta}${s2Query({
    color_mode: colorMode,
    goldstein_red: filters.goldsteinRed,
    goldstein_green: filters.goldsteinGreen,
    weighted_yellow: filters.weightedYellow,
    weighted_red: filters.weightedRed,
    ...(isV41 ? { hybrid_yellow: filters.hybridYellow, hybrid_red: filters.hybridRed } : {}),
    agg_mode: filters.aggMode,
    agg_critical_min: filters.aggCriticalMin,
    agg_elevated_min: filters.aggElevatedMin,
  })}`
  const debouncedMetaUrl = useDebounced(metaUrl, 250)
  const { data: meta, error: metaError, reload: reloadMeta } = useS2Resource(debouncedMetaUrl, { enabled: metaUrl === debouncedMetaUrl })

  // The calendar defaults to the newest day with data, which is only known once
  // meta lands, and is re-clamped to [date_min, date_max] whenever meta changes (a rebuild can move the
  // window) -- a pick inside the window is never touched.
  useEffect(() => {
    if (!meta) return
    setMetaStable(meta)
    setFilters(prev => {
      if (!prev.date) return meta.date_max ? withDay(prev, meta.date_max) : prev
      if (meta.date_max && prev.date > meta.date_max) return withDay(prev, meta.date_max)
      if (meta.date_min && prev.date < meta.date_min) return withDay(prev, meta.date_min)
      if (prev.dateFrom && meta.date_min && prev.dateFrom < meta.date_min) return withRange(prev, meta.date_min, prev.date)
      return prev
    })
  }, [meta])
  const metaForUi = isV41 ? (meta ?? metaStable) : meta

  // Live data: re-read meta every 5 minutes (a new hourly build moves meta.built_at and with it every data URL, see dateParams)
  // and the pipeline status every minute for the freshness line. Both are cheap, cached/bookkeeping reads.
  useEffect(() => {
    if (!isV41) return undefined
    const t = setInterval(() => { if (!document.hidden) reloadMeta() }, 5 * 60 * 1000)
    return () => clearInterval(t)
  }, [isV41, reloadMeta])
  const { data: pipeline, reload: reloadPipeline } = useS2Resource(isV41 ? S2_ENDPOINTS.pipeline : null)
  const [clock, setClock] = useState(() => Date.now())
  useEffect(() => {
    if (!isV41) return undefined
    const t = setInterval(() => { setClock(Date.now()); if (!document.hidden) reloadPipeline() }, 60 * 1000)
    return () => clearInterval(t)
  }, [isV41, reloadPipeline])
  const freshness = useMemo(() => (isV41 ? describeFreshness(pipeline, clock) : { level: 'unknown', text: '' }), [isV41, pipeline, clock])

  // ---- shared query params ------------------------------------------------
  // Every list endpoint is scoped to the same day/window as the map, so the
  // counts beside each tick box describe exactly what ticking it would show.
  // `build` (taxonomy backend only) is the id of the last published metrics build: when the hourly pipeline publishes a new
  // one it changes, every URL below changes with it, and all panels refetch together.
  const buildId = meta?.built_at ?? metaStable?.built_at
  // v4.1 sends the From-To range (date_from/date_to); the thematic backend keeps its single `date` (lib/params.js).
  const dateParams = useMemo(() => ({
    ...dateScopeParams({ allDates: filters.allDates, date: filters.date, dateFrom: filters.dateFrom }, isV41),
    ...buildKey({ source: metaStable?.source, built_at: buildId }),
  }), [filters.allDates, filters.date, filters.dateFrom, isV41, metaStable?.source, buildId])
  // The window the Metrics preset buttons show as active. In v4.1 it follows from the range, so there is no separate
  // `span` to send (the backend would ignore it next to date_from/date_to); the thematic backend still reads `span`.
  const spanParam = isV41 ? undefined : span
  const activeSpan = isV41 ? activePreset(filters.dateFrom || filters.date, filters.date, metaForUi) : span

  const codeParams = useMemo(
    () => buildCodeParams(view, isV41, dateParams),
    [view, isV41, dateParams],
  )

  // The account's priority sources (v4.1) are the Source filter's starting value, so nothing is requested until they are
  // known -- otherwise an unfiltered map/series query would fire first and be thrown away. If they cannot be read the page
  // carries on unfiltered (a note says so in the left panel) instead of waiting forever.
  const prefs = useSourcePriority(isV41)
  const [seededFor, setSeededFor] = useState(null)
  useEffect(() => {
    if (!isV41 || prefs.userKey === null || seededFor === prefs.userKey) return
    if (!prefs.loaded && !prefs.failed) return
    setSeededFor(prefs.userKey)
    // A different account on a page that stayed mounted must not inherit the previous account's ticks.
    const switched = seededFor !== null
    setFilters(prev => (prefs.sources.length ? withPriorityOn(prev, prefs.sources) : (switched ? withPriorityOff(prev) : prev)))
  }, [isV41, prefs.userKey, prefs.loaded, prefs.failed, prefs.sources, seededFor])
  const prefsReady = !isV41 || (prefs.userKey !== null && seededFor === prefs.userKey)
  const ready = Boolean(metaStable && (filters.date || filters.allDates) && prefsReady)
  const handleSavePriority = useCallback(async list => {
    const saved = await prefs.save(list)
    if (saved) setFilters(prev => (saved.length ? withPriorityOn(prev, saved) : { ...prev, prioritySources: [] }))
  }, [prefs])
  const handleClearPriority = useCallback(async () => {
    const saved = await prefs.clear()
    if (saved) setFilters(prev => ({ ...prev, prioritySources: [] }))
  }, [prefs])
  const handlePriorityOn = useCallback(() => setFilters(prev => withPriorityOn(prev, prefs.sources)), [prefs.sources])
  const handlePriorityOff = useCallback(() => setFilters(prev => withPriorityOff(prev)), [])
  const settledCodeParams = useDebounced(codeParams, 250)

  // ---- tick lists ---------------------------------------------------------
  const nextRootsUrl = `${S2_ENDPOINTS.roots}${s2Query(dateParams)}`
  const rootsUrl = useDebounced(nextRootsUrl, 250)
  const { data: rootsData, loading: rootsLoading, error: rootsError, reload: reloadRoots } = useS2Resource(
    rootsUrl, { enabled: ready && !isV41 && rootsUrl === nextRootsUrl },
  )
  const nextCodesUrl = `${S2_ENDPOINTS.codes}${s2Query({ ...dateParams, roots: filters.roots })}`
  const codesUrl = useDebounced(nextCodesUrl, 250)
  const { data: codesData, loading: codesLoading, error: codesError, reload: reloadCodes } = useS2Resource(
    codesUrl,
    { enabled: ready && !isV41 && filters.roots.length > 0 && codesUrl === nextCodesUrl },
  )
  // v4.1: the taxonomy tree with per-node counts for the selected date + countries.
  const nextTaxaUrl = `${S2_ENDPOINTS.taxa}${s2Query({ ...dateParams, countries: filters.countries, quality: filters.quality, ...sourceParams(filters) })}`
  const taxaUrl = useDebounced(nextTaxaUrl, 250)
  const { data: taxaData, loading: taxaLoading, error: taxaError, reload: reloadTaxa } = useS2Resource(
    taxaUrl, { enabled: ready && isV41 && taxaUrl === nextTaxaUrl },
  )
  // The tree's own names, kept across refetches so chips and the domain-mix legend never blank out.
  const [taxaTree, setTaxaTree] = useState(null)
  useEffect(() => { if (taxaData) setTaxaTree(taxaData) }, [taxaData])
  const domainNames = useMemo(
    () => Object.fromEntries((taxaTree?.domains || []).map(d => [d.code, d.name])),
    [taxaTree],
  )
  const nextCountriesUrl = `${S2_ENDPOINTS.countries}${s2Query(isV41 ? { ...dateParams, quality: filters.quality, ...sourceParams(filters), ...countryListParams(filters) } : dateParams)}`
  const countriesUrl = useDebounced(nextCountriesUrl, 250)
  const { data: countriesData, loading: countriesLoading, error: countriesError, reload: reloadCountries } = useS2Resource(
    countriesUrl, { enabled: ready && countriesUrl === nextCountriesUrl },
  )
  // v4.1: EVERY country by name, independent of the day and of the map's filters. It feeds the alert rule builder: a rule
  // watches future events, so a country must be pickable on a day it has none (Maldives is mostly country-level only).
  const { data: alertCountriesData, loading: alertCountriesLoading } = useS2Resource(
    `${S2_ENDPOINTS.countries}${s2Query({ country_list: 'names' })}`, { enabled: ready && isV41 },
  )
  const alertCountryNames = useMemo(
    () => Object.fromEntries((alertCountriesData?.countries || []).map(c => [c.code, c.description || c.name || c.code])),
    [alertCountriesData],
  )
  // v4.1: the sources (site hosts) that have articles on the selected day, with the day's counts. Scoped by date, countries,
  // taxa and quality, never by the ticked sources themselves, so the list does not shrink as sources are ticked.
  const nextSourcesUrl = `${S2_ENDPOINTS.sources}${s2Query({ ...dateParams, countries: filters.countries, taxa: filters.taxa, quality: filters.quality })}`
  const sourcesUrl = useDebounced(nextSourcesUrl, 250)
  const { data: sourcesData, loading: sourcesLoading, error: sourcesError, reload: reloadSources } = useS2Resource(
    sourcesUrl, { enabled: ready && isV41 && sourcesUrl === nextSourcesUrl },
  )

  // ---- map payload --------------------------------------------------------
  // Debounced because a pan and a filter tick can land in the same frame and
  // this is by far the most expensive query on the page.
  //
  // `span` matters here too, same reasoning as seriesParams/eventsUrl below:
  // without it, _date_filter falls back to codeParams' single selected day,
  // while the metrics chart and the events/URL list it opens both followed
  // whatever duration was picked in the metrics panel (1 day/1 wk/.../3 mo,
  // default 1 month) -- so a dot's own printed count, the chart total, and
  // its event/URL list could each describe a different window. All three now
  // read the one currently-selected span.
  const mapUrl = viewport
    ? `${S2_ENDPOINTS.map}${s2Query({ ...codeParams, span: spanParam, ...viewport })}`
    : null
  // Leaflet already reports one moveend/zoomend per gesture, and useS2Resource aborts the request a newer one replaces,
  // so this only has to absorb a pan and a filter tick landing in the same frame: 100 ms is enough, 250 ms was felt as lag.
  const debouncedMapUrl = useDebounced(mapUrl, 100)
  const { data: mapData, error: mapError, loading: mapLoading, reload: reloadMap } = useS2Resource(
    debouncedMapUrl, { enabled: ready && Boolean(mapUrl) && mapUrl === debouncedMapUrl },
  )
  // A zoom changes the URL, and useS2Resource returns null until the new one lands: drawn as-is, the grid blanked on every
  // zoom. Keep the last map on screen while the next loads, but only if nothing except the viewport changed.
  const mapScope = s2Query({ ...codeParams, span: spanParam })
  const shownMap = useKeepWhileLoading(mapData, mapScope)

  // ---- metrics ------------------------------------------------------------
  // Scope follows the selection: a clicked dot narrows to that coordinate, a
  // clicked cell to that cell, and nothing selected means the whole day.
  const seriesParams = useMemo(() => {
    const base = { ...settledCodeParams, span: spanParam }
    if (selection?.kind === 'location') {
      return { ...base, lat: selection.point.lat, lon: selection.point.lon }
    }
    if (selection?.kind === 'cell') {
      return { ...base, ...cellScopeParams(selection.cell, selection.level) }
    }
    return base
  }, [settledCodeParams, spanParam, selection])

  const { data: series, error: seriesError, loading: seriesLoading, reload: reloadSeries } = useS2Resource(
    `${S2_ENDPOINTS.series}${s2Query(seriesParams)}`, { enabled: ready && settledCodeParams === codeParams },
  )

  // `span` matters here as much as it does for seriesParams above: without it
  // this list defaulted to _date_filter's no-span fallback (just the one
  // selected day, or literally everything under "all dates") instead of the
  // same multi-day window the metrics chart -- and its event count -- is
  // actually showing, so the two disagreed the moment a duration other than
  // "1 day" was picked.
  //
  // eventsLimit drives api_events' own `limit` query param (its row-count cap, default
  // 1000, server-side ceiling EVENTS_MAX_LIMIT=2000) -- "LOAD MORE" in the click-through
  // list bumps it straight to the max rather than paging incrementally, since api_events
  // already reports the true total/distinct-URL count regardless of this cap (see
  // distinctUrlTotal below), so there's nothing to page toward beyond "show more rows".
  // Reset on every new selection so a fresh dot/cell click starts back at the default,
  // not whatever an earlier selection's "load more" click left it at.
  const [eventsLimit, setEventsLimit] = useState(DEFAULT_EVENTS_LIMIT)
  useEffect(() => { setEventsLimit(DEFAULT_EVENTS_LIMIT) }, [selection])
  const handleLoadMoreEvents = useCallback(() => setEventsLimit(MAX_EVENTS_LIMIT), [])

  const eventsUrl = selection
    ? `${S2_ENDPOINTS.events}${s2Query(
        selection.kind === 'location'
          ? { ...settledCodeParams, span: spanParam, lat: selection.point.lat, lon: selection.point.lon, limit: eventsLimit }
          : { ...settledCodeParams, span: spanParam, ...cellScopeParams(selection.cell, selection.level), limit: eventsLimit },
      )}`
    : null
  const { data: eventsData, loading: eventsLoading, error: eventsError, reload: reloadEvents } = useS2Resource(
    eventsUrl, { enabled: ready && Boolean(eventsUrl) && settledCodeParams === codeParams },
  )

  // api_events dedupes at the GDELT-event grain (reciprocal actor pairs collapsed), not the
  // URL grain -- one article routinely covers several distinct events, so its raw list still
  // repeats URLs. This is the one, shared dedup pass every panel that shows a "how many URLs"
  // count reads from, so the click-through list and the counts beside it never disagree.
  //
  // The events array itself is capped at 1000 (api_events' own display limit -- see its
  // docstring), so distinctEvents.length only reflects the true distinct-URL count when a
  // selection has 1000 or fewer underlying events. api_events also returns total_events/
  // distinct_url_count computed over the FULL matching set (unbounded), which is what every
  // count display below actually uses -- distinctEvents.length is a fallback for the rare case
  // those come back null (too many uncached events to resolve on the spot, see
  // _TooManyUncachedEvents), not the source of truth.
  const distinctEvents = useMemo(
    () => dedupeEventsByUrl(eventsData?.events || []),
    [eventsData],
  )
  const distinctUrlTotal = eventsData ? (eventsData.distinct_url_count ?? distinctEvents.length) : null
  // Analyst validation: the event whose drawer is open, and which popup rows the user has already validated.
  const [validatingEv, setValidatingEv] = useState(null)
  const [validatingGrid, setValidatingGrid] = useState(null)   // the grid cell / dot colour the popup showed
  const alertItemUrls = selection?.alertItems
  const validationUrls = useMemo(
    () => (isV41
      ? [...new Set([...distinctEvents.map(resolveEventUrl), ...(alertItemUrls || []).map(alertItemLink)].filter(Boolean))]
      : []),
    [isV41, distinctEvents, alertItemUrls],
  )
  const { validated, markSaved } = useValidatedUrls(validationUrls)
  const rawEventsTotal = eventsData ? (eventsData.total_events ?? (eventsData.events?.length || 0)) : null

  // (The stored per-location metrics panel was removed from the UI; /api/s2/location is no longer requested.)

  // A new map selection drops any event picked out of the previous one --
  // the metrics rail's "event" mode it drives (see selectedEventId below)
  // would otherwise keep pointing at an event that isn't even in the newly
  // selected place.
  // (A selection made from an alert carries the event to show: see handleTrackEvent / handleNavigateAlert.)
  useEffect(() => { setNewsEventId(selection?.focusEventId != null ? String(selection.focusEventId) : null) }, [selection])

  // ---- alerts -------------------------------------------------------------
  // The hook owns the picker grid too: the cells a rule is saved against and
  // the level it is saved at both come from that one response, so splitting
  // them would mean threading the level back in from outside.
  const [savedNote, setSavedNote] = useState('')
  const alerts = useAlerts({
    filters: view, setFilters, viewport, fallbackLevel: mapData?.level,
    // The notification half (bell, popup, centre) is InstabilityPage's, so it keeps working in both data sources.
    notif,
  })

  useEffect(() => {
    if (!alerts.savedAt) return undefined
    setSavedNote('Alert saved. You will be notified when it triggers; it is listed under Alert setting.')
    const t = window.setTimeout(() => setSavedNote(''), 7000)
    return () => window.clearTimeout(t)
  }, [alerts.savedAt])

  // A bell/alert-log entry with a coordinate flies the map there; a nonce lets
  // the same entry be re-clicked (setState with an identical object is a no-op).
  // An event clicked in an alert: show its day on the map (the map's date follows an old event), fly there, select the place
  // and highlight the event in its popup. A day the map has no data for is explained instead.
  const [trackNote, setTrackNote] = useState('')
  const handleTrackEvent = useCallback(t => {
    const problem = trackProblem(t.day, metaForUi)
    setTrackNote(problem)
    if (problem) return
    if (t.day) setFilters(prev => ({ ...withDay(prev, t.day), allDates: false }))
    setNavigateTo({ lat: t.lat, lon: t.lon, token: null, nonce: Date.now() })
    setNewsEventId(t.globaleventid != null ? String(t.globaleventid) : null)
    setSelection({
      kind: 'location',
      point: { lat: t.lat, lon: t.lon, place: t.place || 'Alert event', n: 1, sev: t.w ?? 0, tier: t.band || 'green', growing: false },
      anchor: { lat: t.lat, lon: t.lon },
      focusEventId: t.globaleventid != null ? String(t.globaleventid) : null,
    })
  }, [metaForUi, setFilters])

  // An alert opened from a list: the map and the left panel move to the day it was raised on, fly to its place at the
  // grid's own zoom, and the alert's grid cell is selected (outlined, with its events popup) once that day's cells have
  // loaded. `pendingCell` holds the cell until then; it gives up after a while and says so.
  const [pendingCell, setPendingCell] = useState(null)
  const handleNavigateAlert = useCallback(entry => {
    const lat = Number(entry.lat), lon = Number(entry.lon)
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return
    const problem = trackProblem(entry.day, metaForUi)
    setTrackNote(problem)
    if (problem) return
    if (entry.day) setFilters(prev => ({ ...withDay(prev, entry.day), allDates: false }))
    const zoom = zoomForLevel(s2TokenLevel(entry.cell_token))
    setNavigateTo({ lat, lon, token: null, zoom, nonce: Date.now() })
    setPendingCell({ token: entry.cell_token || null, lat, lon, zoom, day: entry.day || null, eventIds: (entry.eventIds || []).map(String), urls: entry.urls || [], items: entry.items || [], nonce: Date.now() })
  }, [metaForUi, setFilters])
  useEffect(() => {
    if (!pendingCell) return undefined
    const giveUp = window.setTimeout(() => {
      setPendingCell(null)
      setTrackNote(`That grid cell has no events to show${pendingCell.day ? ` on ${dayLabel(pendingCell.day)}` : ''} at this zoom.`)
    }, 10000)
    return () => window.clearTimeout(giveUp)
  }, [pendingCell])
  useEffect(() => {
    if (!pendingCell || !mapData || mapLoading || mapUrl !== debouncedMapUrl) return
    if (mapData.level !== pendingCell.zoom) return     // the map has not settled at the alert's grid level yet
    // The alert's own cell; or, when the map shows another level, the cell that holds the alert's place.
    const cells = mapData.cells || []
    const cell = cells.find(c => c.token === pendingCell.token) || cellContaining(cells, pendingCell.lat, pendingCell.lon)
    if (!cell) return                                  // not loaded yet (the view may still be moving): keep waiting
    setPendingCell(null)
    setTrackNote('')
    setSelection({
      kind: 'cell', cell, level: mapData.level, anchor: { lat: pendingCell.lat, lon: pendingCell.lon },
      highlightIds: pendingCell.eventIds, highlightUrls: pendingCell.urls, alertItems: pendingCell.items, focusEventId: pendingCell.eventIds[0] ?? null,   // the alert's own articles in the popup
    })
  }, [pendingCell, mapData, mapLoading, mapUrl, debouncedMapUrl])

  // An alert clicked while the EVG view was showing arrives here once Classic has mounted and its meta has loaded.
  useEffect(() => {
    if (!pendingAlert || !metaForUi) return
    if (pendingAlert.kind === 'track') handleTrackEvent(pendingAlert.target)
    else handleNavigateAlert(pendingAlert.target)
    onAlertConsumed?.()
  }, [pendingAlert, metaForUi, handleTrackEvent, handleNavigateAlert, onAlertConsumed])

  const shiftDay = useCallback((delta) => {
    setFilters(prev => {
      if (!prev.date) return prev
      if (isV41) {
        // A single day steps by one day, a longer range by its own length; both stop at the loaded data window.
        const next = shiftRange(prev.dateFrom || prev.date, prev.date, delta, metaForUi)
        return next ? withRange(prev, next.from, next.to) : prev
      }
      const d = new Date(`${prev.date}T00:00:00Z`)
      d.setUTCDate(d.getUTCDate() + delta)
      const next = d.toISOString().slice(0, 10)
      // Clamped to the loaded window: stepping past either end would query a
      // day the backend has no data for and blank the map for no reason.
      if (metaForUi?.date_min && next < metaForUi.date_min) return prev
      if (metaForUi?.date_max && next > metaForUi.date_max) return prev
      return withDay(prev, next)
    })
  }, [metaForUi, isV41])

  // A Metrics preset button. In v4.1 it fills the From-To range (that many days ending on the current last day);
  // the thematic backend still takes it as `span`.
  const handleSpanChange = useCallback((key) => {
    if (!isV41) { setSpan(key); return }
    setFilters(prev => {
      const next = presetRange(key, prev.date, metaForUi)
      return next ? withRange(prev, next.from, next.to) : prev
    })
  }, [isV41, metaForUi])

  const handleSelectLocation = useCallback((point, anchor) => setSelection({ kind: 'location', point, anchor }), [])
  const handleSelectCell = useCallback((cell, level, anchor) => setSelection({ kind: 'cell', cell, level, anchor }), [])

  // The events popup next to the click. It is open while there is something to show (loading, an error, events) and
  // goes away on its own when the selected area turns out to have no events; a click elsewhere / its x closes it.
  const eventsBusy = eventsLoading || Boolean(selection && settledCodeParams !== codeParams)
  const selectionEmpty = Boolean(selection) && !eventsBusy && !eventsError && eventsData !== null && distinctEvents.length === 0
  const popupOpen = Boolean(selection?.anchor) && !selectionEmpty

  return (
    <div className={styles.shell}>
      <TopBar
        pageTitle={module?.name || 'Instability Analysis'}
        moduleId={MODULE_ID}
        module={module}
        actions={<><AlertBell count={alerts.todayUnread} onClick={alerts.onBellClick} open={Boolean(alerts.popup) || alerts.center.open} /><TrendingIcon /><NewsMonitoringIcon /></>}
      />
      {alerts.v41 ? (alerts.center.open && (
        <AlertCenter
          center={alerts.centerHook}
          reason={alerts.center.reason}
          onClose={alerts.closeCenter}
          onNavigate={entry => { if (isEvgEntry(entry) && onAlertToEvg) { alerts.closeCenter(); onAlertToEvg('navigate', entry) } else handleNavigateAlert(entry) }}
          onTrackEvent={t => { if (isEvgEventId(t?.globaleventid) && onAlertToEvg) { alerts.closeCenter(); onAlertToEvg('track', t) } else handleTrackEvent(t) }}
          reportEndpoint={S2_REPORT_ALERTS.run}
          note={trackNote}
          emailEnabled={alerts.emailEnabled}
          onResendEmail={alerts.onResendEmail}
          taxaTree={taxaData || taxaTree}
          countryNames={alertCountryNames}
        />
      )) : (
        <AlertPopup
          popup={alerts.popup}
          onDismiss={alerts.onDismissPopup}
          onView={() => { if (rails.left) toggleRail('left'); alerts.onViewPopup() }}
        />
      )}
      {savedNote && <div className={styles.savedNote} role="status" data-testid="alert-saved-note">{savedNote}</div>}
      <DashboardFrame
        frame={frame}
        left={
          <S2LeftPanel
            headerExtra={sourceSwitch}
            meta={metaForUi}
            isV41={isV41}
            taxa={{ tree: taxaData || taxaTree, loading: taxaLoading, error: taxaError, retry: reloadTaxa }}
            roots={rootsData?.roots || []}
            rootsLoading={rootsLoading}
            codes={codesData?.codes || []}
            codesLoading={codesLoading}
            countries={countriesData?.countries || []}
            countriesLoading={countriesLoading}
            alertCountryItems={alertCountriesData?.countries || []}
            alertCountriesLoading={alertCountriesLoading}
            sources={sourcesData?.sources || []}
            sourcesLoading={sourcesLoading}
            filters={view}
            onFiltersChange={setFilters}
            onShiftDay={shiftDay}
            priority={{
              saved: prefs.sources, failed: prefs.failed, error: prefs.error, saving: prefs.saving, saveError: prefs.saveError,
              onSave: handleSavePriority, onClear: handleClearPriority, onOn: handlePriorityOn, onOff: handlePriorityOff,
            }}
            alerts={alerts}
            onNavigateAlert={handleNavigateAlert}
            freshness={freshness}
            status={
              metaError
                ? { error: `Metadata: ${metaError}`, retry: reloadMeta }
                : mapError
                ? { error: mapError, retry: reloadMap }
                : taxaError
                ? { error: `Taxonomy: ${taxaError}`, retry: reloadTaxa }
                : rootsError
                ? { error: `Thematic roots: ${rootsError}`, retry: reloadRoots }
                : countriesError
                ? { error: `Countries: ${countriesError}`, retry: reloadCountries }
                : sourcesError
                ? { error: `Sources: ${sourcesError}`, retry: reloadSources }
                : codesError
                ? { error: `Event codes: ${codesError}`, retry: reloadCodes }
                : eventsError
                ? { error: `Selected events: ${eventsError}`, retry: reloadEvents }
                : seriesError
                ? { error: `Metrics: ${seriesError}`, retry: reloadSeries }
                : mapLoading || (ready && mapUrl !== debouncedMapUrl)
                  ? { text: 'querying…' }
                  : mapData
                    ? { text: `${Number(mapData.n_events || 0).toLocaleString()} events · `
                        + `${Number(mapData.n_locations || 0).toLocaleString()} locations`
                        + `${mapData.truncated ? ` (${mapData.points.length} drawn)` : ''} · ${mapData.ms} ms` }
                    : { text: ready ? 'Preparing map query…' : 'Loading data window…' }
            }
          />
        
        }
        center={
          <S2Map
            cells={shownMap?.cells || []}
            points={shownMap?.points || []}
            gridCells={alerts.gridCells}
            ruleHighlightCells={alerts.ruleHighlightCells}
            level={shownMap?.level}
            cellKm={shownMap?.cell_km}
            showGrid={filters.showGrid}
            showPoints={filters.showPoints}
            showBorders={filters.showBorders}
            growOnly={filters.growOnly}
            selecting={alerts.selecting}
            selectedTokens={alerts.selectedTokens}
            resizeSignal={resizeSignal}
            navigateTo={navigateTo}
            onViewportChange={setViewport}
            onSelectLocation={handleSelectLocation}
            onSelectCell={handleSelectCell}
            onClearSelection={() => setSelection(null)}
            onToggleCellToken={alerts.onToggleCellToken}
            selection={selection}
            distinctUrlCount={selection ? distinctUrlTotal : null}
            rawEventsCount={selection ? rawEventsTotal : null}
            eventsLoading={eventsLoading}
            popupOpen={popupOpen}
            popup={(
              <S2EventPopup
                selection={selection}
                events={distinctEvents}
                distinctUrlTotal={distinctUrlTotal}
                eventsLoading={eventsBusy}
                eventsLoaded={eventsData !== null}
                eventsError={eventsError}
                onRetryEvents={reloadEvents}
                canLoadMoreEvents={eventsLimit < MAX_EVENTS_LIMIT}
                onLoadMoreEvents={handleLoadMoreEvents}
                selectedEventId={newsEventId}
                highlightIds={selection?.highlightIds}
                highlightUrls={selection?.highlightUrls}
                onSelectEvent={setNewsEventId}
                onClose={() => setSelection(null)}
                isV41={isV41}
                selectedTaxa={filters.taxa}
                validated={validated}
                onValidate={isV41 ? (ev, grid) => { setValidatingEv(ev); setValidatingGrid(grid || null) } : undefined}
              />
            )}
          />
        
        }
        right={
          <S2MetricsPanel
            meta={metaForUi}
            isV41={isV41}
            domainNames={domainNames}
            dateScopeLabel={(filters.allDates ? 'all dates' : (isV41 ? rangeLabel(filters.dateFrom || filters.date, filters.date) : `date ${filters.date ? formatDate(filters.date) : 'not selected'}`))
              + (isV41 && priorityState(filters, prefs.sources) === 'on' ? ` · ${prefs.sources.length} priority source${prefs.sources.length === 1 ? '' : 's'}` : '')}
            rangeMode={isV41}
            span={activeSpan}
            onSpanChange={handleSpanChange}
            series={series}
            seriesLoading={seriesLoading}
            seriesError={seriesError}
            onRetrySeries={reloadSeries}
            selection={selection}
            onClearSelection={() => setSelection(null)}
            points={mapData?.points || []}
            selectedEventId={newsEventId}
            onSelectEvent={setNewsEventId}
            distinctUrlCount={selection ? distinctUrlTotal : null}
            rawEventsCount={selection ? rawEventsTotal : null}
          />
        
        }
      />
      {validatingEv && (
        <ValidationDrawer
          key={resolveEventUrl(validatingEv)}
          ev={validatingEv}
          grid={validatingGrid}
          taxaTree={taxaData || taxaTree}
          taxaLoading={taxaLoading}
          taxaError={taxaError}
          onClose={() => setValidatingEv(null)}
          onSaved={markSaved}
        />
      )}
    </div>
  )
}

/** Long lists (e.g. every root code ticked via "all") summarise to a count
 * instead of a comma list of everything -- more readable, and what actually
 * keeps a rule card from overflowing its box. */
function codesOrCount(codes, label) {
  if (!codes.length) return null
  return codes.length <= 3 ? `${label} ${codes.join(', ')}` : `${codes.length} ${label} codes`
}

/** A rule's name IS its scope description, computed once at creation time --
 * there is nothing to type. Matches app.js's scopeLabel() exactly. */
function scopeLabel(countries, rootCodes, eventCodes, nCells) {
  const parts = [
    countries.length
      ? (countries.length <= 3 ? `country ${countries.join(', ')}` : `${countries.length} countries`)
      : null,
    codesOrCount(rootCodes, 'root'),
    codesOrCount(eventCodes, 'event'),
  ].filter(Boolean)
  if (!parts.length) parts.push('any event')
  parts.push(`${nCells} cell${nCells === 1 ? '' : 's'}`)
  return parts.join(' · ')
}

/** The query params every per-selection endpoint (series/events/news) needs
 * to scope to one whole clicked S2 cell: `ctoken`/`clevel` name the cell, and
 * its exact (unpadded) bounding box `cn`/`cs`/`ce`/`cw` narrows the candidate
 * rows before the server re-derives cell membership from lat/lon -- see
 * s2grid_backend/service.py's `_location_or_cell_filter`/`_cell_locations`.
 * These are NOT the same names the map/grid endpoints take (`cell`/`level`) --
 * sending those instead silently falls through to an unscoped "world" query,
 * which is why every metrics/events/news request looked identical regardless
 * of which cell was clicked before this was fixed. */
function cellScopeParams(cell, level) {
  let n = -90, s = 90, e = -180, w = 180
  for (const [lat, lon] of cell.poly) {
    n = Math.max(n, lat); s = Math.min(s, lat)
    e = Math.max(e, lon); w = Math.min(w, lon)
  }
  return { ctoken: cell.token, clevel: level, cn: n, cs: s, ce: e, cw: w }
}

/** The union of the corners of every picked cell -- stored with the rule so
 * its card can pan to and highlight its region later without decoding
 * cell_tokens back to geometry server-side. */
function computeBBox(gridCells, selectedTokens) {
  const selected = new Set(selectedTokens)
  let n = -90, s = 90, e = -180, w = 180, found = false
  for (const cell of gridCells) {
    if (!selected.has(cell.token)) continue
    found = true
    for (const [lat, lon] of cell.poly) {
      n = Math.max(n, lat); s = Math.min(s, lat)
      e = Math.max(e, lon); w = Math.min(w, lon)
    }
  }
  return found ? { n, s, e, w } : null
}

// The ad-hoc "+" recipient field accepts a comma/semicolon-separated batch,
// not just one address -- split, trim, drop empties from trailing separators
// ("a@b.com, "), and dedupe case-insensitively so the same address typed
// twice doesn't produce two alerts.temp_recipients rows.
function parseEmailList(value) {
  const seen = new Set()
  const out = []
  for (const raw of value.split(/[,;]+/)) {
    const email = raw.trim()
    if (!email) continue
    const key = email.toLowerCase()
    if (!seen.has(key)) {
      seen.add(key)
      out.push(email)
    }
  }
  return out
}

/**
 * Alert rules, the fired-alert bell, and the cell picker that feeds both.
 *
 * Kept in this file rather than its own module because every piece of it is
 * only ever used by S2LeftPanel and the picker overlay on the map -- splitting
 * it would mean threading the same six values back through props anyway.
 */
function useAlerts({ filters, setFilters, viewport, fallbackLevel, notif }) {
  const { user } = useAuth()
  // The notification half (bell count, popup, centre, polling) is owned by InstabilityPage and shared by both data sources;
  // this hook keeps the rule builder and the cell picker.
  const { v41, ep, requestGuard, seenCursorKey, panelOpenRef, unreadCount, unreadError, popup, todayUnread, center, centerHook,
    closeCenter, markPanelOpened, onBellClick, onDismissPopup } = notif
  const [panelOpen, setPanelOpen] = useState(false)
  useEffect(() => { panelOpenRef.current = panelOpen }, [panelOpen, panelOpenRef])
  const [selecting, setSelecting] = useState(false)
  const [selectedTokens, setSelectedTokens] = useState([])
  const [saving, setSaving] = useState(false)
  const [savedAt, setSavedAt] = useState(0)   // set when a rule was saved: the panel closes and the page shows a note
  const [testingId, setTestingId] = useState(null)
  const [error, setError] = useState(null)
  const [expandedRuleId, setExpandedRuleId] = useState(null)
  // `recipient` encodes which of the two recipient tables a rule points at --
  // "u:<id>" for a real alerts.users row, "t:<id>" for an ad-hoc
  // alerts.temp_recipients email with no account behind it -- so the one
  // <select> in S2LeftPanel can offer both without two separate pickers.
  const [draft, setDraft] = useState(() => emptyDraft())
  // v4.1: the rule being edited (null = creating), the inline result of a preview / instant run, and the admin's
  // "everyone's alerts" vs "mine only" switch.
  const [editingId, setEditingId] = useState(null)
  const [notice, setNotice] = useState(null)
  const [runningId, setRunningId] = useState(null)
  const [ruleScope, setRuleScope] = useState('all')
  const isAdmin = user?.role === 'admin'
  const scopeParam = isAdmin ? ruleScope : 'mine'
  const [newRecipientEmail, setNewRecipientEmail] = useState('')
  const [addingRecipient, setAddingRecipient] = useState(false)

  // "Select grid cells on map" forces the S2 grid on for the duration of
  // picking (even if the user had it off), restored on exit -- but only if
  // nothing ended up picked, matching the standalone UI's regionShowGridWasOff.
  const showGridWasOffRef = useRef(false)
  // The S2 level the current selection was picked at -- if the map's
  // auto-level moves on (zoomed while picking) and a new cell is clicked, that
  // would silently mix levels a matching event could never satisfy both of.
  const pickLevelRef = useRef(null)
  const pickedCellsRef = useRef(new Map())

  useEffect(() => {
    setPanelOpen(false)
    setSelecting(false)
    setSelectedTokens([])
    setSaving(false)
    setTestingId(null)
    setError(null)
    setExpandedRuleId(null)
    setDraft(emptyDraft())
    setEditingId(null)
    setNotice(null)
    setRunningId(null)
    setNewRecipientEmail('')
    setAddingRecipient(false)
    pickLevelRef.current = null
    pickedCellsRef.current.clear()
  }, [user?.id])

  const { data: usersData, loading: usersLoading, error: usersError, reload: reloadUsers } = useS2Resource(ep.users, { enabled: panelOpen })
  const { data: tempRecipientsData, loading: tempRecipientsLoading, error: tempRecipientsError, reload: reloadTempRecipients } = useS2Resource(
    ep.tempRecipients, { enabled: panelOpen && !v41 },
  )
  const { data: rulesData, loading: rulesLoading, error: rulesError, reload: reloadRules } = useS2Resource(
    v41 ? `${ep.rules}${s2Query({ scope: scopeParam })}` : ep.rules, { enabled: panelOpen },
  )
  const { data: logData, loading: logLoading, error: logError, reload: reloadLog } = useS2Resource(v41 ? `${ep.log}${s2Query({ scope: scopeParam })}` : ep.log, { enabled: panelOpen })

  const toggleAlertPanel = useCallback(async () => {
    const opening = !panelOpen
    setPanelOpen(opening)
    if (opening) markPanelOpened()   // thematic only: opening the settings marks the alerts seen (v4.1 never does)
  }, [panelOpen, markPanelOpened])

  // An alert opened in the Alert setting list is seen too: tell the server, then re-read that list.
  const onMarkSeen = useCallback(async ids => { await centerHook.markSeen(ids); reloadLog() }, [centerHook, reloadLog])

  const onViewPopup = useCallback(() => {
    onDismissPopup()
    if (!panelOpen) toggleAlertPanel()
  }, [onDismissPopup, panelOpen, toggleAlertPanel])

  // Only fetched while picking: it is pure geometry, but at fine levels it is
  // still hundreds of polygons nobody asked for.
  const gridUrl = viewport && selecting
    ? `${S2_ENDPOINTS.grid}${s2Query(viewport)}`
    : null
  const { data: gridData, loading: gridLoading, error: gridError, reload: reloadGrid } = useS2Resource(gridUrl, { enabled: Boolean(gridUrl) })

  // The level a rule is saved at must be the level its tokens were picked at.
  // /api/s2/grid reports the level it actually used, which is authoritative;
  // the map payload's level is only a fallback for the first render.
  const level = gridData?.level ?? fallbackLevel
  const gridCells = useMemo(() => gridData?.cells || [], [gridData])

  // v4.1: pre-select the signed-in user's own account as the recipient (they can change it).
  useEffect(() => {
    if (!v41 || editingId !== null || draft.recipient || !usersData?.users?.length || !user?.email) return
    const mine = usersData.users.find(u => (u.email || '').toLowerCase() === user.email.toLowerCase())
    if (mine) setDraft(d => (d.recipient ? d : { ...d, recipient: `u:${mine.id}` }))
  }, [v41, editingId, draft.recipient, usersData, user?.email])

  const log = logData?.log || []
  const rules = rulesData?.rules || []

  // The expanded rule's own cells, highlighted on the map -- fetched at its
  // own saved cell_level and bbox, not the current viewport/zoom.
  const expandedRule = rules.find(r => r.id === expandedRuleId)
  const ruleGridUrl = expandedRule?.bbox_n != null
    ? `${S2_ENDPOINTS.grid}${s2Query({
        n: expandedRule.bbox_n, s: expandedRule.bbox_s, e: expandedRule.bbox_e, w: expandedRule.bbox_w,
        level: expandedRule.cell_level,
      })}`
    : null
  const { data: ruleGridData, loading: ruleGridLoading, error: ruleGridError, reload: reloadRuleGrid } = useS2Resource(ruleGridUrl, { enabled: Boolean(ruleGridUrl) })
  const ruleHighlightCells = expandedRule && ruleGridData
    ? ruleGridData.cells.filter(c => (expandedRule.cell_tokens || []).includes(c.token))
    : null

  const onToggleSelecting = useCallback(() => {
    const next = !selecting
    if (next) {
      setFilters(prev => {
        showGridWasOffRef.current = !prev.showGrid
        return prev.showGrid ? prev : { ...prev, showGrid: true }
      })
    } else if (showGridWasOffRef.current && selectedTokens.length === 0) {
      setFilters(prev => ({ ...prev, showGrid: false }))
    }
    setSelecting(next)
  }, [selecting, selectedTokens, setFilters])

  const onToggleCellToken = useCallback(token => {
    if (selectedTokens.length && pickLevelRef.current !== null && pickLevelRef.current !== level) {
      const ok = window.confirm(
        `Your selection so far is at S2 level ${pickLevelRef.current}. Picking a cell at `
        + `level ${level} will clear it and start over here. Continue?`,
      )
      if (!ok) return
      pickLevelRef.current = level
      pickedCellsRef.current.clear()
      const cell = gridCells.find(item => item.token === token)
      if (cell) pickedCellsRef.current.set(token, cell)
      setSelectedTokens([token])
      return
    }
    pickLevelRef.current = level
    const cell = gridCells.find(item => item.token === token)
    if (cell) pickedCellsRef.current.set(token, cell)
    setSelectedTokens(prev => (
      prev.includes(token) ? prev.filter(t => t !== token) : [...prev, token]
    ))
  }, [selectedTokens, level, gridCells])

  const onSave = useCallback(async () => {
    const isCurrent = requestGuard()
    const savedLevel = pickLevelRef.current ?? level
    if (!isCurrent() || saving || !(v41 ? canSaveV41({ draft, selectedTokens, level: savedLevel }) : draft.recipient && selectedTokens.length && Number.isInteger(savedLevel))) return
    setSaving(true)
    setError(null)
    if (v41) {
      // Taxonomy rule: scope = the ticked taxonomy nodes and countries (the map's own filters) + the picked cells.
      try {
        const result = await s2Post(editingId ? ep.ruleUpdate : ep.rules, buildRulePayload({
          draft, selectedTokens, level: savedLevel, id: editingId || undefined, colour: colourFromFilters(filters),
        }))
        if (result?.error) throw new Error(result.error)
        if (!isCurrent()) return
        setNotice({ id: result.rule?.id ?? editingId, text: (editingId
          ? (result.restarted ? 'Changes saved. The alert now watches the new scope from this moment; use Run now to check what is there.' : 'Changes saved.')
          : 'Alert created. It runs each time new data is published (about hourly); use Run now to check the latest data straight away.')
          + normalisedText(result.normalised) })
        setEditingId(null)
        setSelectedTokens([])
        pickLevelRef.current = null
        pickedCellsRef.current.clear()
        if (selecting) {
          setSelecting(false)
          if (showGridWasOffRef.current) setFilters(prev => ({ ...prev, showGrid: false }))
        }
        setDraft(d => ({ ...emptyDraft(), alertType: d.alertType, recipient: d.recipient }))
        reloadRules()
      } catch (err) {
        if (isCurrent()) setError(err.message || String(err))
      } finally {
        if (isCurrent()) setSaving(false)
      }
      return
    }
    const isTier = draft.alertType === 'tier'
    const countries = isTier ? [] : filters.countries
    const rootCodes = isTier ? [] : filters.roots
    const eventCodes = isTier ? [] : filters.codes
    // draft.recipient is "u:<id>" for a real account or "t:<id>" for an
    // ad-hoc alerts.temp_recipients email -- only the latter carries
    // extra_emails, since a real account's own notification address is
    // already the primary.
    const [recipientKind, recipientId] = (draft.recipient || '').split(':')
    try {
      await s2Post(S2_ENDPOINTS.alertRules, {
        user_id: recipientKind === 'u' ? Number(recipientId) : null,
        temp_recipient_id: recipientKind === 't' ? Number(recipientId) : null,
        extra_emails: recipientKind === 't' ? (draft.extraEmails || []) : [],
        alert_type: draft.alertType,
        cell_tokens: selectedTokens,
        cell_level: savedLevel,
        name: isTier
          ? `Colour change · ${selectedTokens.length} cell${selectedTokens.length === 1 ? '' : 's'} at S2 level ${savedLevel}`
          : scopeLabel(countries, rootCodes, eventCodes, selectedTokens.length),
        // Note the field names: the rule table stores root_codes/event_codes,
        // which are NOT the roots/codes query parameters the map endpoints
        // take. Sending the query-parameter names here silently saves a rule
        // with no code filter at all.
        //
        // A colour-change rule watches the cell itself, so code/country ticks
        // are meaningless for it -- the backend drops them.
        root_codes: rootCodes,
        event_codes: eventCodes,
        countries,
        bbox: computeBBox([...pickedCellsRef.current.values()], selectedTokens),
        // The colour mode (and, under goldstein, the red/green thresholds) plus the
        // group-aggregation mode (and, under count, its own corroboration-count thresholds)
        // active when this rule was drawn -- check_tier_rules()/match_events() evaluate the
        // rule against these from then on, regardless of what the user's own map view is
        // later toggled to (see s2grid_backend/service.py's color_mode/goldstein_red/
        // goldstein_green/weighted_yellow/weighted_red/agg_mode/agg_critical_min/
        // agg_elevated_min columns).
        color_mode: filters.colorMode,
        goldstein_red: filters.goldsteinRed,
        goldstein_green: filters.goldsteinGreen,
        weighted_yellow: filters.weightedYellow,
        weighted_red: filters.weightedRed,
        agg_mode: filters.aggMode,
        agg_critical_min: filters.aggCriticalMin,
        agg_elevated_min: filters.aggElevatedMin,
      })
      if (!isCurrent()) return
      setSelectedTokens([])
      pickLevelRef.current = null
      pickedCellsRef.current.clear()
      if (selecting) {
        setSelecting(false)
        if (showGridWasOffRef.current) setFilters(prev => ({ ...prev, showGrid: false }))
      }
      reloadRules()
      setPanelOpen(false)
      setSavedAt(Date.now())
    } catch (err) {
      if (isCurrent()) setError(err.message || String(err))
    } finally {
      if (isCurrent()) setSaving(false)
    }
  }, [draft, selectedTokens, level, filters, selecting, setFilters, reloadRules, requestGuard, saving, v41, ep, editingId])

  // Adds one or more ad-hoc recipients in one call (the "+" field accepts a
  // comma/semicolon-separated batch) and points the draft at the result:
  // the first address becomes the rule's primary temp_recipient, everything
  // else becomes extra_emails -- so pasting three addresses at once "just
  // works" instead of requiring three separate add-then-pick round trips.
  const onAddTempRecipient = useCallback(async () => {
    const isCurrent = requestGuard()
    if (!isCurrent() || addingRecipient) return
    const emails = parseEmailList(newRecipientEmail)
    if (!emails.length) return
    setAddingRecipient(true)
    setError(null)
    try {
      const result = await s2Post(S2_ENDPOINTS.alertTempRecipients, { emails })
      if (!isCurrent()) return
      const recipients = result.recipients || (result.recipient ? [result.recipient] : [])
      if (recipients.length) {
        const [primary, ...rest] = recipients
        setDraft(d => ({
          ...d,
          recipient: `t:${primary.id}`,
          extraEmails: rest.map(r => r.email),
        }))
      }
      setNewRecipientEmail('')
      reloadTempRecipients()
    } catch (err) {
      if (isCurrent()) setError(err.message || String(err))
    } finally {
      if (isCurrent()) setAddingRecipient(false)
    }
  }, [newRecipientEmail, reloadTempRecipients, requestGuard, addingRecipient])

  const onDeleteRule = useCallback(async (id) => {
    const isCurrent = requestGuard()
    if (!isCurrent()) return
    if (!window.confirm('Delete this alert rule? This cannot be undone.')) return
    setError(null)
    try {
      const result = await s2Post(ep.ruleDelete, { id })
      if (result?.error) throw new Error(result.error)
      if (!isCurrent()) return
      if (id === expandedRuleId) setExpandedRuleId(null)
      reloadRules()
    } catch (err) {
      if (isCurrent()) setError(err.message || String(err))
    }
  }, [reloadRules, expandedRuleId, requestGuard, ep])

  const onTestRule = useCallback(async (id) => {
    const isCurrent = requestGuard()
    if (!isCurrent() || testingId !== null) return
    setTestingId(id)
    try {
      const result = await s2Post(ep.test, { id })
      if (!isCurrent()) return
      // v4.1: a preview (nothing is stored or sent); thematic: fires for real and reports the matches.
      if (v41) setNotice({ id, text: describeTest(result, id) })
      else window.alert(result.error ? `Error: ${result.error}` : `${result.matched} event(s) matched -- see the bell icon.`)
      reloadLog()
    } catch (err) {
      if (!isCurrent()) return
      if (v41) setNotice({ id, text: `Error: ${err.message || err}` })
      else window.alert(`Error: ${err.message || err}`)
    } finally {
      if (isCurrent()) setTestingId(null)
    }
  }, [reloadLog, requestGuard, testingId, ep, v41])

  // v4.1 only -------------------------------------------------------------------------------------------------
  const resetForm = useCallback(() => {
    setEditingId(null)
    setDraft(d => ({ ...emptyDraft(), alertType: d.alertType, recipient: d.recipient }))
    setSelectedTokens([])
    pickLevelRef.current = null
    pickedCellsRef.current.clear()
    setError(null)
  }, [])

  // Load a rule into the form. Its cells are kept unless the user re-picks them (the level they were saved at is
  // what a new pick has to match).
  const onEditRule = useCallback(rule => {
    setError(null)
    setNotice(null)
    setEditingId(rule.id)
    setDraft(d => ({ ...d, ...ruleToDraft(rule) }))
    setSelectedTokens([...(rule.cell_tokens || [])])
    pickLevelRef.current = rule.cell_level
    pickedCellsRef.current.clear()
    setExpandedRuleId(rule.id)
  }, [])

  // INSTANT RUN: a real digest now over the latest 24 h of available data (notification + e-mail when enabled).
  const onRunRule = useCallback(async id => {
    const isCurrent = requestGuard()
    if (!isCurrent() || runningId !== null) return
    setRunningId(id)
    setNotice(null)
    try {
      const result = await s2Post(ep.run, { id })
      if (!isCurrent()) return
      setNotice({ id, text: describeRun(result) })
      // The user is looking at it right now, so it must not also show up as "new" the next time the panel opens.
      if (result.log_id) { try { localStorage.setItem(seenCursorKey, String(result.log_id)) } catch { /* storage may be unavailable */ } }
      reloadLog()
      reloadRules()
    } catch (err) {
      if (isCurrent()) setNotice({ id, text: `Error: ${err.message || err}` })
    } finally {
      if (isCurrent()) setRunningId(null)
    }
  }, [ep, requestGuard, runningId, reloadLog, reloadRules, seenCursorKey])

  // Send (again) the e-mail of one notification.
  const onResendEmail = useCallback(async logId => {
    const isCurrent = requestGuard()
    if (!isCurrent()) return
    setNotice(null)
    try {
      const result = await s2Post(ep.resend, { log_id: logId })
      if (!isCurrent()) return
      setNotice({ id: null, text: emailText(result.email) || 'Done.' })
      reloadLog()
    } catch (err) {
      if (isCurrent()) setNotice({ id: null, text: `Error: ${err.message || err}` })
    }
  }, [ep, requestGuard, reloadLog])

  const onToggleRuleActive = useCallback(async rule => {
    const isCurrent = requestGuard()
    if (!isCurrent()) return
    setNotice(null)
    try {
      await s2Post(ep.ruleUpdate, {
        id: rule.id, name: rule.name, taxa: rule.taxa, countries: rule.countries, cell_level: rule.cell_level,
        cell_tokens: rule.cell_tokens, min_band: rule.min_band, min_tier: rule.min_tier, severities: (rule.severities || []).length ? rule.severities : undefined, delivery_mode: rule.delivery_mode, interval_minutes: rule.interval_minutes, min_agreement: rule.min_agreement,
        hybrid_yellow: rule.hybrid_yellow, hybrid_red: rule.hybrid_red, agg_mode: rule.agg_mode,
        agg_critical_min: rule.agg_critical_min, agg_elevated_min: rule.agg_elevated_min,
        cooldown_minutes: rule.cooldown_minutes, daily_cap: rule.daily_cap, recipient_user_id: rule.recipient_user_id,
        extra_emails: rule.extra_emails, active: rule.active === false,
      })
      if (isCurrent()) reloadRules()
    } catch (err) {
      if (isCurrent()) setNotice({ id: rule.id, text: `Error: ${err.message || err}` })
    }
  }, [ep, requestGuard, reloadRules])

  const onToggleExpandRule = useCallback(id => {
    setExpandedRuleId(prev => (prev === id ? null : id))
  }, [])

  return {
    v41,
    panelOpen,
    onTogglePanel: toggleAlertPanel,
    savedAt,
    selecting,
    onToggleSelecting,
    selectedTokens,
    onToggleCellToken,
    gridCells,
    ruleHighlightCells,
    expandedRuleId,
    onToggleExpandRule,
    users: usersData?.users || [],
    usersLoading,
    usersError,
    tempRecipients: tempRecipientsData?.recipients || [],
    tempRecipientsLoading,
    tempRecipientsError,
    rules,
    rulesLoading,
    rulesError,
    rulesLoaded: rulesData !== null,
    log,
    logLoading,
    logError,
    logLoaded: logData !== null,
    resourceErrors: [
      { label: 'Analyst roster', error: usersError, loading: usersLoading, reload: reloadUsers, retained: Boolean(usersData) },
      { label: 'Temporary recipients', error: tempRecipientsError, loading: tempRecipientsLoading, reload: reloadTempRecipients, retained: Boolean(tempRecipientsData) },
      { label: 'Alert rules', error: rulesError, loading: rulesLoading, reload: reloadRules, retained: Boolean(rulesData) },
      { label: 'Recent alerts', error: logError, loading: logLoading, reload: reloadLog, retained: Boolean(logData) },
      { label: 'Cell picker', error: gridError, loading: gridLoading, reload: reloadGrid, retained: Boolean(gridData) },
      { label: 'Rule highlight', error: ruleGridError, loading: ruleGridLoading, reload: reloadRuleGrid, retained: Boolean(ruleGridData) },
    ].filter(item => item.error),
    unreadCount,
    unreadError,
    popup,
    center,
    centerHook,
    closeCenter,
    onMarkSeen,
    todayUnread,
    onBellClick,
    onDismissPopup,
    onViewPopup,
    draft,
    onDraftChange: patch => setDraft(d => ({ ...d, ...patch })),
    newRecipientEmail,
    onNewRecipientEmailChange: setNewRecipientEmail,
    addingRecipient,
    onAddTempRecipient,
    // A level is required too: the backend rejects a rule without one, and
    // until the first map or grid response lands there is nothing to send.
    canSave: Boolean(user?.id && (v41
      ? canSaveV41({ draft, selectedTokens, level: pickLevelRef.current ?? level })
      : draft.recipient && selectedTokens.length && Number.isInteger(pickLevelRef.current ?? level))),
    saving,
    testingId,
    error,
    onSave,
    onDeleteRule,
    onTestRule,
    // v4.1 only
    isAdmin,
    ruleScope,
    onRuleScopeChange: setRuleScope,
    editingId,
    onEditRule,
    onCancelEdit: resetForm,
    onRunRule,
    runningId,
    onToggleRuleActive,
    onResendEmail,
    emailEnabled: rulesData?.email_enabled === true,
    notice,
  }
}
