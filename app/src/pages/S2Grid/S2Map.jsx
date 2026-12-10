import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import styles from './S2Grid.module.css'
import { TIER_COLOR } from './tierColor'
import { isInside, placePopup, popupSize } from './lib/popupPlacement'
import popupStyles from './S2EventPopup.module.css'
import { apiBounds, normLon, wrapLayerGroup, wrapLonNear } from '../../lib/worldWrap'

// The backend already classifies each cell and dot via cell_tier() -- red when it holds at
// least one qualifying critical event, yellow when it holds at least one elevated event and no
// critical one, regardless of how many routine events surround them (non-compensatory: a mean
// can't dilute a critical event back to green, see s2grid_backend/SEVERITY_TIERING_SPEC.md) --
// so the frontend never re-derives the cut, under either color mode (see S2Grid.jsx's
// colorMode/?color_mode) -- it only maps the label TIER_COLOR gives it to a colour.
const REGION_COLOR = '#b083ff'

// Where the state/province layer fades in. Country outlines stop being enough to
// tell you where you are at about this zoom.
const STATE_ZOOM = 5

// Levels 3-8: cells cover enough ground that a dot per location is just clutter on
// top of the grid -- a count label carries the same "how much is here" signal
// without the noise. Dots come back at level 9+.
const LABEL_ONLY_MIN = 3
const LABEL_ONLY_MAX = 8

// Past this level the vendored borders are out of detail and cells are small
// enough that street context helps orient, so bring tiles in automatically
// instead of waiting for a manual toggle.
const AUTO_TILE_LEVEL = 10

/* The basemap: street tiles from the LAN OSM tile server (this server, :8091 via nginx, basic-preview
   for the light theme, dark-preview for dark), switched with the platform theme. On by
   default (Keshav, 2026-10-27); S2Grid passes no showTiles, so they are always shown.
   Requested same-origin through /adsb-tiles/ (nginx + vite proxy, the same route the ADS-B
   map uses), so browsers never call the plain-http LAN host directly. */
const LIGHT_TILE_URL = '/adsb-tiles/styles/basic-preview/{z}/{x}/{y}.png'
const DARK_TILE_URL = '/adsb-tiles/styles/dark-preview/{z}/{x}/{y}.png'
const TILE_ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap</a> contributors'

function currentTileUrl() {
  return document.documentElement.getAttribute('data-theme') === 'light' ? LIGHT_TILE_URL : DARK_TILE_URL
}

function escapeHtml(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]))
}

// Why a cell/dot is the colour it is: the critical/elevated counts that actually decided
// it (cell_tier on the backend), never just the mean -- see SEVERITY_TIERING_SPEC.md TOPIC
// 3.1. Every number here is read off the item itself, nothing is a fixed example.
function tierCountsLabel(item) {
  const critical = item.critical_count || 0
  const elevated = item.elevated_count || 0
  const parts = []
  if (critical > 0) parts.push(`${critical.toLocaleString()} critical`)
  if (elevated > 0) parts.push(`${elevated.toLocaleString()} elevated`)
  return parts.join(' / ')
}

function tierBreakdown(item) {
  const counts = tierCountsLabel(item)
  const lead = counts ? `${counts} / ${item.n.toLocaleString()} events` : `${item.n.toLocaleString()} events`
  return `${lead} · mean severity ${item.sev.toFixed(2)} (${item.tier})`
}

/** Cell-size + coordinate readout, bottom-left. */
function radiusOf(n) {
  return Math.max(3.5, Math.min(15, 3.5 + 2.6 * Math.log10(n + 1)))
}

/* A cell touching the antimeridian has corners on both sides of +-180; nudging the
   western ones by +360 keeps the polygon compact instead of smeared across the map. */
function polyOf(corners, ref) {
  const lons = corners.map(c => c[1])
  const poly = Math.max(...lons) - Math.min(...lons) > 180
    ? corners.map(([la, lo]) => [la, lo < 0 ? lo + 360 : lo])
    : corners
  // On the copy of the world nearest the view (see lib/worldWrap.js).
  const dx = ref == null || !poly.length ? 0 : wrapLonNear(poly[0][1], ref) - poly[0][1]
  return dx ? poly.map(([la, lo]) => [la, lo + dx]) : poly
}

function polyCenter(rawPoly, ref) {
  const poly = polyOf(rawPoly)
  let lat = 0, lon = 0
  for (const [la, lo] of poly) { lat += la; lon += lo }
  lat /= poly.length; lon /= poly.length
  lon = lon > 180 ? lon - 360 : lon
  return [lat, ref == null ? lon : wrapLonNear(lon, ref)]
}

/* Place-name label indexing: every border feature carries one, so drawing them all
   would be thousands of overlapping words -- instead only features whose centre is
   on screen are labelled, largest first, each claiming a rectangle later ones may
   not overlap. Bounds are computed once per file, not once per redraw. */
function ringArea(ring) {
  let a = 0
  for (let i = 0; i < ring.length - 1; i++) {
    const [x1, y1] = ring[i], [x2, y2] = ring[i + 1]
    a += x1 * y2 - x2 * y1
  }
  return a / 2
}

/* A point guaranteed to sit on the polygon's own interior, not just the bbox
   centre of every piece combined -- a state with far-flung exclaves has a combined
   bbox whose centre can land in open water or a neighbouring state. Scan a
   horizontal line through the vertical middle of the LARGEST piece (by true area)
   and take the midpoint of its longest inside-span. */
function labelPoint(ring) {
  const ys = ring.map(p => p[1])
  const y = (Math.min(...ys) + Math.max(...ys)) / 2
  const xs = []
  for (let i = 0; i < ring.length - 1; i++) {
    const [x1, y1] = ring[i], [x2, y2] = ring[i + 1]
    if ((y1 > y) !== (y2 > y)) xs.push(x1 + (y - y1) * (x2 - x1) / (y2 - y1))
  }
  xs.sort((a, b) => a - b)
  let bestSpan = -1, bestMid = null
  for (let i = 0; i + 1 < xs.length; i += 2) {
    const span = xs[i + 1] - xs[i]
    if (span > bestSpan) { bestSpan = span; bestMid = (xs[i] + xs[i + 1]) / 2 }
  }
  return bestMid === null ? null : [bestMid, y]
}

function indexLabels(geo, cls) {
  const out = []
  for (const f of geo.features) {
    let bestArea = -1, bestRing = null
    for (const poly of f.geometry.coordinates) {
      const a = Math.abs(ringArea(poly[0]))
      if (a > bestArea) { bestArea = a; bestRing = poly[0] }
    }
    if (!bestRing) continue
    const pt = labelPoint(bestRing)
    if (!pt) continue
    out.push({ name: f.properties.n, cls, size: bestArea, lon: pt[0], lat: pt[1] })
  }
  out.sort((a, b) => b.size - a.size)
  return out
}

function labelsFor(index, cap, bounds, ref) {
  const out = []
  for (const l of index) {
    const lon = wrapLonNear(l.lon, ref)
    if (bounds.contains([l.lat, lon])) out.push({ ...l, lon })
    if (out.length >= cap) break
  }
  return out
}

/**
 * The S2 grid map: cell polygons, location dots, growth halos, place-name labels
 * and the basemap.
 *
 * Leaflet is driven imperatively through refs rather than wrapped in components,
 * the same way a canvas-backed map component would. React owns the filter state
 * and hands down finished payloads; Leaflet owns the layers.
 */
export default function S2Map({
  cells = [],
  points = [],
  gridCells = [],
  ruleHighlightCells = null,
  level,
  cellKm,
  showGrid = true,
  showPoints = true,
  showBorders = true,
  showTiles = true,
  growOnly = false,
  selecting = false,
  selectedTokens = [],
  resizeSignal = 0,
  navigateTo = null,
  onViewportChange,
  onSelectLocation,
  onSelectCell,
  onClearSelection,
  onToggleCellToken,
  onAutoTiles,
  selection = null,
  distinctUrlCount = null,
  rawEventsCount = null,
  eventsLoading = false,
  popup = null,
  popupOpen = false,
}) {
  const containerRef = useRef(null)
  const mapRef = useRef(null)
  const layersRef = useRef({})
  // Map centre longitude snapped to 30 deg: layers are drawn on the copy of the world nearest it and redrawn only
  // when the view has moved by a step (lib/worldWrap.js).
  const [wrapRef, setWrapRef] = useState(90)
  const scaleRef = useRef({ control: null, base: '…', coord: '' })
  const selectedRef = useRef({ marker: null, cell: null })
  const labelIdxRef = useRef({ country: null, state: null })
  const labelTimerRef = useRef(null)
  const lastAutoLevelRef = useRef(null)
  // Handlers live in a ref so the map is created once: putting them in the
  // effect's dependency list would tear down and rebuild the whole map (and
  // lose the user's pan/zoom) on every parent render.
  const handlersRef = useRef({})

  handlersRef.current = {
    onViewportChange,
    onSelectLocation,
    onSelectCell,
    onClearSelection,
    onToggleCellToken,
    selecting,
  }

  // ---- map creation (once) ------------------------------------------------
  useEffect(() => {
    if (mapRef.current || !containerRef.current) return undefined

    const map = L.map(containerRef.current, {
      center: [20, 78],
      zoom: 4,
      worldCopyJump: true,
      maxBounds: [[-85, -1e5], [85, 1e5]],   // stop at the poles; sideways the world repeats
      maxBoundsViscosity: 1.0,
      zoomControl: true,
      attributionControl: false,
    })
    mapRef.current = map
    L.control.attribution({ position: 'bottomright', prefix: false }).addTo(map)

    // Zooming out stops once one world fills the map, so no empty second copy or blank band ever shows.
    const fitWorld = () => {
      const sz = map.getSize()
      const z = Math.max(0, Math.ceil(Math.log2(Math.max(sz.x, sz.y) / 256)))
      if (sz.x && map.getMinZoom() !== z) map.setMinZoom(z)
    }
    fitWorld()
    map.on('resize', fitWorld)
    const snapRef = () => Math.round(map.getCenter().lng / 30) * 30
    setWrapRef(snapRef())
    map.on('moveend', () => setWrapRef(snapRef()))

    map.createPane('ruleHighlight')
    map.getPane('ruleHighlight').style.zIndex = 650

    layersRef.current = {
      // updateWhenZooming:false = no tile requests for the zoom steps in between; keepBuffer keeps the tiles just panned
      // away from, so a back-and-forth pan or zoom is served from the browser instead of the tile server.
      tiles: L.tileLayer(currentTileUrl(), { attribution: TILE_ATTRIBUTION, maxZoom: 19, updateWhenZooming: false, keepBuffer: 4 }),
      countries: null,
      states: null,
      india: null,
      labels: L.layerGroup().addTo(map),
      cells: L.layerGroup().addTo(map),
      cellLabels: L.layerGroup().addTo(map),
      grid: L.layerGroup().addTo(map),
      points: L.layerGroup().addTo(map),
      selection: L.layerGroup().addTo(map),
      ruleHighlight: L.layerGroup().addTo(map),
    }

    // Cell-size + coordinate readout, bottom-left.
    const scale = L.control({ position: 'bottomleft' })
    scale.onAdd = function () {
      this._div = L.DomUtil.create('div', 's2-scalebar')
      this._div.innerHTML = scaleRef.current.base
      return this._div
    }
    scale.addTo(map)
    scaleRef.current.control = scale

    const renderScale = () => {
      if (scaleRef.current.control?._div) {
        scaleRef.current.control._div.innerHTML = `${scaleRef.current.base} · zoom <b>${map.getZoom()}</b>`
          + (scaleRef.current.coord ? `<br>${scaleRef.current.coord}` : '')
      }
    }
    scaleRef.current.render = renderScale
    // the pointer's position, live, in the same readout (a hovered cell or dot still sets its own point)
    map.on('mousemove', (e) => {
      const ll = map.wrapLatLng(e.latlng)
      scaleRef.current.coord = `coord: <b>${ll.lat.toFixed(4)}, ${ll.lng.toFixed(4)}</b>`
      renderScale()
    })
    map.on('mouseout', () => { scaleRef.current.coord = ''; renderScale() })
    map.on('zoomend', renderScale)

    const report = () => {
      // Longitudes within [-180, 180] and west > east across the antimeridian, as the API expects: Leaflet's own
      // w=170, e=200 was read as 170..180 and left the other side of the date line empty.
      handlersRef.current.onViewportChange?.({ ...apiBounds(map.getBounds()), zoom: map.getZoom() })
    }
    map.on('moveend', report)
    map.on('zoomend', report)
    map.on('click', () => {
      if (!handlersRef.current.selecting) handlersRef.current.onClearSelection?.()
    })
    report()

    const drawLabels = () => {
      clearTimeout(labelTimerRef.current)
      labelTimerRef.current = setTimeout(() => {
        const group = layersRef.current.labels
        if (!group) return
        group.clearLayers()
        if (!showBordersRef.current) return
        const z = map.getZoom(), bounds = map.getBounds()
        const countryIdx = labelIdxRef.current.country
        const stateIdx = labelIdxRef.current.state
        const ref = map.getCenter().lng
        let want = countryIdx ? labelsFor(countryIdx, z <= 3 ? 14 : 24, bounds, ref) : []
        if (z >= STATE_ZOOM && stateIdx) want = want.concat(labelsFor(stateIdx, 22, bounds, ref))

        const taken = []
        for (const l of want) {
          const p = map.latLngToContainerPoint([l.lat, l.lon])
          const w = 4 * l.name.length + 10, h = 15
          const box = [p.x - w / 2, p.y - h / 2, p.x + w / 2, p.y + h / 2]
          if (taken.some(t => box[0] < t[2] && box[2] > t[0] && box[1] < t[3] && box[3] > t[1])) continue
          taken.push(box)
          L.marker([l.lat, l.lon], {
            interactive: false,
            icon: L.divIcon({ className: `s2-maplabel ${l.cls}`, html: escapeHtml(l.name), iconSize: null }),
          }).addTo(group)
        }
      }, 120)
    }
    layersRef.current.drawLabels = drawLabels
    map.on('zoomend moveend', drawLabels)

    // Basemap outlines. Fetched from public/s2/ rather than a CDN, so the page
    // renders with no network egress when tiles are off.
    fetch('/s2/borders_countries.geojson')
      .then(r => r.json())
      .then(geo => {
        if (!mapRef.current) return
        labelIdxRef.current.country = indexLabels(geo, 's2-lbl-country')
        layersRef.current.countries = L.geoJSON(geo, {
          style: { color: '#4d5866', weight: 1, fillColor: '#1c232c', fillOpacity: 1 },
          interactive: false,
        }).addTo(map)
        wrapLayerGroup(layersRef.current.countries, snapRef())
        layersRef.current.countries.bringToBack()
        applyTileModeRef.current?.()
        drawLabels()
      })
      .catch(() => { /* outlines are decoration; the grid still works without them */ })

    // State borders are 3.7 MB and only drawn from STATE_ZOOM up, so they are fetched, parsed and built the first time
    // the map is zoomed that far in (syncStateBordersRef below calls this), not on every login.
    let statesRequested = false
    layersRef.current.loadStates = () => {
      if (statesRequested) return
      statesRequested = true
      fetch('/s2/borders_states.geojson')
        .then(r => r.json())
        .then(geo => {
          if (!mapRef.current) return
          labelIdxRef.current.state = indexLabels(geo, 's2-lbl-state')
          layersRef.current.states = L.geoJSON(geo, {
            style: { color: '#39424e', weight: 0.6, fill: false, dashArray: '2 3' },
            interactive: false,
          })
          wrapLayerGroup(layersRef.current.states, snapRef())
          applyTileModeRef.current?.()
          syncStateBordersRef.current?.()
          drawLabels()
        })
        .catch(() => { statesRequested = false })   // outlines are decoration; try again at the next zoom
    }

    // India stays outlined at every zoom -- it is the region of interest. This
    // reuses the platform's existing 130 KB india-states.json instead of the S2
    // project's own 57 MB india_boundary.geojson, the same shapes at a
    // resolution no screen can render.
    fetch('/india-states.json')
      .then(r => r.json())
      .then(geo => {
        if (!mapRef.current) return
        layersRef.current.india = L.geoJSON(geo, {
          style: { color: '#1656aa', weight: 1.2, fill: false },
          interactive: false,
        }).addTo(map)
        wrapLayerGroup(layersRef.current.india, snapRef())
        layersRef.current.india.bringToFront()
      })
      .catch(() => {})

    return () => {
      clearTimeout(labelTimerRef.current)
      map.off()
      map.remove()
      mapRef.current = null
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // Borders follow the view to the copy nearest it, in place: only polygons whose copy changes are re-set.
  useEffect(() => {
    const { countries, states, india } = layersRef.current
    for (const g of [countries, states, india]) wrapLayerGroup(g, wrapRef)
  }, [wrapRef])

  // ---- basemap toggles ----------------------------------------------------
  const showBordersRef = useRef(showBorders)
  showBordersRef.current = showBorders

  const applyTileModeRef = useRef(null)
  const syncStateBordersRef = useRef(null)

  // Follow the platform light/dark toggle (TopBar dispatches "themechange" when it
  // flips data-theme) so the basemap matches the rest of the UI.
  useEffect(() => {
    const onThemeChange = e => {
      const url = e?.detail === 'light' || e?.detail === 'dark'
        ? (e.detail === 'light' ? LIGHT_TILE_URL : DARK_TILE_URL)
        : currentTileUrl()
      layersRef.current.tiles?.setUrl(url)
    }
    window.addEventListener('themechange', onThemeChange)
    return () => window.removeEventListener('themechange', onThemeChange)
  }, [])

  useEffect(() => {
    /* Tiles live in Leaflet's tile pane and the borders are an overlay, so an
       opaque country fill paints straight over the tiles. Whenever tiles are on,
       the fill is dropped to zero and the outline brightened, so the tiles read
       as land and the borders sit on top of them. */
    applyTileModeRef.current = () => {
      const { countries, states } = layersRef.current
      if (countries) countries.setStyle({ fillOpacity: showTiles ? 0 : 1, color: showTiles ? '#7d8a99' : '#4d5866' })
      if (states) states.setStyle({ color: showTiles ? '#5d6b7c' : '#39424e' })
    }
    applyTileModeRef.current()

    const map = mapRef.current
    const { tiles } = layersRef.current
    if (!map || !tiles) return
    if (showTiles && !map.hasLayer(tiles)) tiles.addTo(map).bringToBack()
    if (!showTiles && map.hasLayer(tiles)) map.removeLayer(tiles)
  }, [showTiles])

  useEffect(() => {
    const map = mapRef.current
    if (!map) return undefined
    syncStateBordersRef.current = () => {
      const want = map.getZoom() >= STATE_ZOOM && showBorders
      const states = layersRef.current.states
      if (!states) {
        if (want) layersRef.current.loadStates?.()
        return
      }
      if (want && !map.hasLayer(states)) states.addTo(map).bringToBack()
      if (!want && map.hasLayer(states)) map.removeLayer(states)
    }
    syncStateBordersRef.current()
    layersRef.current.drawLabels?.()
    map.on('zoomend', syncStateBordersRef.current)
    return () => map.off('zoomend', syncStateBordersRef.current)
  }, [showBorders])

  // ---- auto-follow street tiles past AUTO_TILE_LEVEL ----------------------
  // Only reacts to actually crossing the threshold, not on every redraw at a
  // level that's already past it -- a manual uncheck while zoomed in sticks
  // until the next zoom-out-then-back-in.
  useEffect(() => {
    if (!Number.isInteger(level)) return
    const wantOn = level >= AUTO_TILE_LEVEL
    const prev = lastAutoLevelRef.current
    const crossed = prev === null || (prev >= AUTO_TILE_LEVEL) !== wantOn
    lastAutoLevelRef.current = level
    if (crossed && showTiles !== wantOn) onAutoTiles?.(wantOn)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [level])

  // ---- severity cells -------------------------------------------------------
  const labelOnly = Number.isInteger(level) && level >= LABEL_ONLY_MIN && level <= LABEL_ONLY_MAX

  useEffect(() => {
    const group = layersRef.current.cells
    const labelGroup = layersRef.current.cellLabels
    if (!group || !labelGroup) return
    group.clearLayers()
    labelGroup.clearLayers()
    selectedRef.current.cell = null
    selectedRef.current.cellLabel = null
    // Looked up by the click handler below so it can update the one label div
    // (not rebuilt here) once the click-through fetch resolves a distinct-URL
    // count for it -- see the tooltip/label sync effect further down.
    layersRef.current.cellLabelByToken = {}
    // Grid cells are forced visible while an alert region is being picked (or
    // once cells are picked), even with "S2 grid" off, so picking always has
    // severity-colour context -- same override the standalone UI applies.
    if (!showGrid && !selecting && !selectedTokens.length) return

    const selected = new Set(selectedTokens)
    ;(growOnly ? cells.filter(c => c.growing) : cells).forEach(cell => {
      const color = TIER_COLOR[cell.tier] || TIER_COLOR.green
      const inRegion = selected.has(cell.token)
      // Concentration is a secondary signal layered on top of the existing volume-based
      // opacity -- it never changes which tier/colour this is (SEVERITY_TIERING_SPEC.md
      // TOPIC 3.2: "5 critical / 1000" and "500 critical / 1000" are both red, but the
      // second should read visibly denser).
      const concentration = cell.n > 0 ? (cell.critical_count || 0) / cell.n : 0
      const style = {
        color: inRegion ? REGION_COLOR : color,
        weight: inRegion ? 3 : (cell.growing ? 1.6 : 1),
        opacity: inRegion ? 1 : (cell.growing ? 0.85 : 0.55),
        fillColor: color,
        fillOpacity: Math.min(1, 0.35 + 0.35 * Math.min(1, Math.log10(cell.n + 1) / 3.5)
                                  + 0.25 * concentration),
      }
      const polygon = L.polygon(polyOf(cell.poly, wrapRef), { ...style, bubblingMouseEvents: false })
      polygon._origStyle = style
      polygon._cellToken = cell.token
      polygon.bindTooltip(
          `<b>S2 ${escapeHtml(cell.token)}</b> · level ${level}<br>${escapeHtml(tierBreakdown(cell))}`
        + ` · ${cell.n_loc} location${cell.n_loc === 1 ? '' : 's'}`
        + ` · growing ${Math.round((cell.growth || 0) * 100)}%`
        + `<br><i>${selecting ? 'click to ' + (inRegion ? 'remove from' : 'add to') + ' the alert region' : "click for this cell's stats and events"}</i>`,
        { sticky: true },
      )
      polygon.on('click', ev => {
        if (handlersRef.current.selecting) {
          handlersRef.current.onToggleCellToken?.(cell.token)
        } else {
          if (selectedRef.current.marker) { selectedRef.current.marker.setStyle({ color: '#0b1220', weight: 1 }); selectedRef.current.marker = null }
          if (selectedRef.current.cell) selectedRef.current.cell.setStyle(selectedRef.current.cell._origStyle)
          selectedRef.current.cell = polygon
          selectedRef.current.cellLabel = layersRef.current.cellLabelByToken[cell.token] || null
          polygon.setStyle({ color: '#ffffff', weight: 2.5, opacity: 1 })
          const [lat, lon] = polyCenter(cell.poly)
          scaleRef.current.coord = `coord: <b>${lat.toFixed(4)}, ${lon.toFixed(4)}</b>`
          scaleRef.current.render?.()
          // The popup opens where the user clicked (a programmatic click, e.g. from an alert, has no cursor: use the centre).
          handlersRef.current.onSelectCell?.(cell, level, ev?.latlng ? { lat: ev.latlng.lat, lon: normLon(ev.latlng.lng) } : { lat, lon: normLon(lon) })
        }
      })
      group.addLayer(polygon)
      if (selection?.kind === 'cell' && selection.cell.token === cell.token) {
        selectedRef.current.cell = polygon
        selectedRef.current.cellLabel = layersRef.current.cellLabelByToken[cell.token] || null
        polygon.setStyle({ color: '#ffffff', weight: 2.5, opacity: 1 })
      }

      if (labelOnly) {
        const labelMarker = L.marker(polyCenter(cell.poly, wrapRef), {
          interactive: false,
          icon: L.divIcon({ className: 's2-maplabel s2-celllabel', html: String(cell.n), iconSize: null }),
        })
        layersRef.current.cellLabelByToken[cell.token] = labelMarker
        labelMarker.addTo(labelGroup)
      }
    })
  }, [cells, showGrid, growOnly, selecting, selectedTokens, level, labelOnly, selection?.kind, selection?.cell?.token, wrapRef])

  // The clicked cell belongs to its original level, not the latest viewport
  // payload. Keep its outline even when zoom/filter redraws omit that cell.
  useEffect(() => {
    const group = layersRef.current.selection
    if (!group) return
    group.clearLayers()
    if (selection?.kind !== 'location' && selectedRef.current.marker) {
      selectedRef.current.marker.setStyle({ color: '#0b0f14', weight: 1 })
      selectedRef.current.marker = null
    }
    if (selection?.kind === 'location') {
      L.circleMarker([selection.point.lat, wrapLonNear(selection.point.lon, wrapRef)], {
        radius: radiusOf(selection.point.n), color: '#ffffff', weight: 2.5, fill: false, interactive: false,
      }).addTo(group)
      return
    }
    if (selection?.kind !== 'cell') return
    // A wide soft border under a white one, so the selected grid stands out on any colour (cells are tinted by severity).
    const ring = polyOf(selection.cell.poly, wrapRef)
    L.polygon(ring, { color: '#4c8dff', weight: 10, opacity: 0.4, fill: false, interactive: false }).addTo(group)
    L.polygon(ring, { color: '#ffffff', weight: 3, opacity: 1, fill: false, interactive: false }).addTo(group)
  }, [selection, wrapRef])

  // ---- click-through selection: swap the raw event count for the distinct-URL
  // count once api_events resolves it ---------------------------------------
  // The tooltip/label above is built with the raw `cell.n`/`point.n` at draw time,
  // since that's all the map payload carries -- resolving a URL per event (the
  // 3-tier lookup in api_events) is only cheap for the ≤1000 events behind one
  // clicked dot/cell, not for every cell in the viewport (see eventUrl.js and
  // S2Grid.jsx's `distinctEvents`). So this patches just the one already-selected
  // layer in place once that bounded lookup comes back, rather than re-deriving
  // distinct counts for the whole map. Gated on `!eventsLoading` so a stale count
  // left over from the previous selection never gets attached to the new one
  // while its own fetch is still in flight.
  useEffect(() => {
    if (!selection || eventsLoading || distinctUrlCount == null) return
    const urlsLabel = `${distinctUrlCount.toLocaleString()} distinct URL${distinctUrlCount === 1 ? '' : 's'}`

    if (selection.kind === 'cell') {
      const cell = cells.find(c => c.token === selection.cell.token)
      const polygon = selectedRef.current.cell
      if (cell && polygon) {
        const counts = tierCountsLabel(cell)
        polygon.setTooltipContent(
          `<b>S2 ${escapeHtml(cell.token)}</b> · level ${selection.level}<br>`
          + (counts ? `${counts} / ` : '')
          + `${(rawEventsCount ?? cell.n).toLocaleString()} events → <b>${urlsLabel}</b>`
          + ` · ${cell.n_loc} location${cell.n_loc === 1 ? '' : 's'}<br>`
          + `mean severity ${cell.sev.toFixed(2)} (${escapeHtml(cell.tier)}) · growing ${Math.round((cell.growth || 0) * 100)}%`
          + `<br><i>click for this cell's stats and events</i>`,
        )
      }
      selectedRef.current.cellLabel?.setIcon(
        L.divIcon({ className: 's2-maplabel s2-celllabel', html: String(distinctUrlCount), iconSize: null }),
      )
    } else if (selection.kind === 'location') {
      const point = points.find(p => p.lat === selection.point.lat && p.lon === selection.point.lon)
      const marker = selectedRef.current.marker
      if (point && marker) {
        const counts = tierCountsLabel(point)
        marker.setTooltipContent(
          `<b>${escapeHtml(point.place)}</b><br>`
          + (counts ? `${counts} / ` : '')
          + `${(rawEventsCount ?? point.n).toLocaleString()} events → <b>${urlsLabel}</b>`
          + `<br>${point.mentions?.toLocaleString?.() ?? point.mentions} mentions · tone ${point.tone}`
          + (point.growing ? `<br><i>growing (${Math.round((point.growth || 0) * 100)}%)</i>` : ''),
        )
      }
    }
  }, [selection, distinctUrlCount, rawEventsCount, eventsLoading, cells, points, level])

  // ---- alert-region picker grid ------------------------------------------
  // Every cell tiling the viewport, data or not, so an empty area can still be
  // picked as an alert region.
  useEffect(() => {
    const group = layersRef.current.grid
    if (!group) return
    group.clearLayers()
    if (!selecting) return

    const selected = new Set(selectedTokens)
    gridCells.forEach(cell => {
      const on = selected.has(cell.token)
      const polygon = L.polygon(polyOf(cell.poly, wrapRef), {
        bubblingMouseEvents: false,
        color: on ? REGION_COLOR : '#4d5866',
        weight: on ? 3 : 1,
        opacity: on ? 1 : 0.6,
        fillColor: REGION_COLOR,
        fillOpacity: on ? 0.12 : 0.02,
      })
      polygon.on('click', () => handlersRef.current.onToggleCellToken?.(cell.token))
      group.addLayer(polygon)
    })
  }, [gridCells, selecting, selectedTokens, wrapRef])

  // ---- saved rule highlight (clicking a rule card in the sidebar) ---------
  useEffect(() => {
    const group = layersRef.current.ruleHighlight
    if (!group) return
    group.clearLayers()
    if (!ruleHighlightCells?.length) return
    ruleHighlightCells.forEach(cell => {
      L.polygon(polyOf(cell.poly, wrapRef), {
        pane: 'ruleHighlight',
        color: REGION_COLOR, weight: 3, opacity: 1, fillColor: REGION_COLOR, fillOpacity: 0.28,
      }).addTo(group)
    })
  }, [ruleHighlightCells, wrapRef])

  // ---- location dots (suppressed at label-only zoom levels) ---------------
  useEffect(() => {
    const group = layersRef.current.points
    if (!group) return
    group.clearLayers()
    selectedRef.current.marker = null
    if (!showPoints || labelOnly) return

    ;(growOnly ? points.filter(p => p.growing) : points).forEach(point => {
      const color = TIER_COLOR[point.tier] || TIER_COLOR.green
      const radius = radiusOf(point.n)
      const at = [point.lat, wrapLonNear(point.lon, wrapRef)]

      // A location whose events are still accelerating gets a second, larger,
      // translucent ring -- drawn first so the solid dot sits on top of it.
      if (point.growing) {
        group.addLayer(L.circleMarker(at, {
          radius: radius * 2.2,
          color,
          weight: 1,
          opacity: 0.45,
          fillColor: color,
          fillOpacity: 0.16,
          interactive: false,
        }))
      }

      const marker = L.circleMarker(at, {
        bubblingMouseEvents: false,
        radius,
        color: '#0b0f14',
        weight: 1,
        fillColor: color,
        fillOpacity: 0.92,
      })
      marker.bindTooltip(
        `<b>${escapeHtml(point.place)}</b><br>${escapeHtml(tierBreakdown(point))}`
        + `<br>${point.mentions?.toLocaleString?.() ?? point.mentions} mentions · tone ${point.tone}`
        + (point.growing ? `<br><i>growing (${Math.round((point.growth || 0) * 100)}%)</i>` : ''),
        { sticky: true },
      )
      marker.on('click', ev => {
        if (selectedRef.current.marker) selectedRef.current.marker.setStyle({ color: '#0b0f14', weight: 1 })
        selectedRef.current.marker = marker
        marker.setStyle({ color: '#ffffff', weight: 2.5 })
        if (selectedRef.current.cell) { selectedRef.current.cell.setStyle(selectedRef.current.cell._origStyle); selectedRef.current.cell = null }
        scaleRef.current.coord = `coord: <b>${point.lat.toFixed(4)}, ${point.lon.toFixed(4)}</b>`
        scaleRef.current.render?.()
        handlersRef.current.onSelectLocation?.(point, ev?.latlng ? { lat: ev.latlng.lat, lon: normLon(ev.latlng.lng) } : { lat: point.lat, lon: point.lon })
      })
      group.addLayer(marker)
    })
  }, [points, showPoints, growOnly, labelOnly, wrapRef])

  // ---- scale control text --------------------------------------------------
  useEffect(() => {
    if (!Number.isInteger(level)) return
    scaleRef.current.base = `S2 level <b>${level}</b> · cell &asymp; <b>${cellKm ?? '?'} km</b> · ${cells.length} cells`
    scaleRef.current.coord = ''
    scaleRef.current.render?.()
  }, [level, cellKm, cells])

  // ---- fly-to-and-select, driven by a clicked bell/alert-log entry --------
  useEffect(() => {
    const map = mapRef.current
    if (!map || !navigateTo) return undefined
    const { lat, lon, token } = navigateTo
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return undefined

    let attempts = 0
    let timer = null
    const tryClick = () => {
      if (!token) return
      let target = null
      layersRef.current.cells?.eachLayer(poly => { if (!target && poly._cellToken === token) target = poly })
      if (target) { target.fire('click'); return }
      attempts += 1
      if (attempts >= 20) return
      timer = setTimeout(tryClick, 250)
    }

    // The listener has to attach before setView(): a jump this large usually
    // moves instantly and fires 'moveend' synchronously inside setView()
    // itself, so a .once() registered after would miss it entirely.
    if (token) map.once('moveend', () => { timer = setTimeout(tryClick, 300) })
    map.setView([lat, lon], Number.isInteger(navigateTo.zoom) ? navigateTo.zoom : 10)

    return () => clearTimeout(timer)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [navigateTo])

  // ---- rail collapse ------------------------------------------------------
  // A collapsing rail animates its width over ~200ms, and Leaflet only learns
  // its container changed size when told. One invalidateSize() after the fact
  // leaves the map visibly stale mid-slide, so nudge it across the animation.
  useEffect(() => {
    if (!resizeSignal) return undefined
    const timers = Array.from({ length: 6 }, (_, i) => setTimeout(
      () => mapRef.current?.invalidateSize(), (i + 1) * 40,
    ))
    return () => timers.forEach(clearTimeout)
  }, [resizeSignal])

  // ---- events popup, anchored to the click --------------------------------------------------------------
  // Pixel position of the click inside the map, kept in step with every pan / zoom / resize.
  const anchor = selection?.anchor || null
  const [anchorPx, setAnchorPx] = useState(null)
  useEffect(() => {
    const map = mapRef.current
    if (!map || !anchor || !popupOpen) { setAnchorPx(null); return undefined }
    const update = () => {
      const pt = map.latLngToContainerPoint([anchor.lat, wrapLonNear(anchor.lon, map.getCenter().lng)])
      setAnchorPx({ x: pt.x, y: pt.y, width: map.getSize().x, height: map.getSize().y })
    }
    update()
    map.on('move zoom resize', update)
    return () => { map.off('move zoom resize', update) }
  }, [anchor?.lat, anchor?.lon, popupOpen])  // eslint-disable-line react-hooks/exhaustive-deps

  const host = mapRef.current?.getContainer?.() || null
  const showPopup = Boolean(popupOpen && popup && host && anchorPx && isInside(anchorPx, anchorPx))
  return (
    <>
      <div ref={containerRef} className={styles.map} />
      {showPopup && createPortal(<PopupShell anchorPx={anchorPx} selectionKey={`${selection?.kind}:${selection?.cell?.token || selection?.point?.lat}`}>{popup}</PopupShell>, host)}
    </>
  )
}

/** The rounded card around the popup content: placed next to the click, flipped / clamped to stay inside the map. */
function PopupShell({ anchorPx, selectionKey, children }) {
  const ref = useRef(null)
  const [pos, setPos] = useState({ left: -9999, top: -9999, side: 'right', arrowTop: 24 })
  const bounds = { width: anchorPx.width, height: anchorPx.height }
  const size = popupSize(bounds)

  // User-controlled dimensions (null = use computed defaults from popupSize).
  const [userW, setUserW] = useState(null)
  const [userH, setUserH] = useState(null)
  const dragRef = useRef(null) // { startX, startY, startW, startH }
  const isDragging = useRef(false)
  // Once the user resizes, lock the position so placePopup() never moves the card
  // to a neighbouring cell. Reset on each new selection.
  const posLocked = useRef(false)

  // Reset user size and unlock position when the selection changes.
  useEffect(() => {
    setUserW(null)
    setUserH(null)
    posLocked.current = false
  }, [selectionKey])

  // Leaflet must not treat a press / wheel inside the popup as a map drag / zoom.
  useEffect(() => {
    if (!ref.current) return
    L.DomEvent.disableClickPropagation(ref.current)
    L.DomEvent.disableScrollPropagation(ref.current)
  }, [])

  // Re-place whenever the anchor moves or content changes height.
  // userW / userH are intentionally NOT in the deps: changing the popup size must
  // never re-run placePopup() — that would shift the card to a different cell.
  // posLocked guards against the ResizeObserver firing after a resize drag ends.
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return undefined
    const place = () => {
      if (posLocked.current) return
      setPos(placePopup({ x: anchorPx.x, y: anchorPx.y }, { w: size.w, h: el.offsetHeight }, bounds))
    }
    place()
    if (typeof ResizeObserver === 'undefined') return undefined
    const ro = new ResizeObserver(place)
    ro.observe(el)
    return () => ro.disconnect()
  }, [anchorPx.x, anchorPx.y, anchorPx.width, anchorPx.height, selectionKey])  // eslint-disable-line react-hooks/exhaustive-deps

  const onResizePointerDown = useCallback((e) => {
    e.preventDefault()
    e.stopPropagation()
    const el = ref.current
    if (!el) return
    isDragging.current = true
    posLocked.current = true  // lock position — don't let placePopup() move card to another cell
    dragRef.current = {
      startX: e.clientX,
      startY: e.clientY,
      startW: el.offsetWidth,
      startH: el.offsetHeight,
    }
    e.currentTarget.setPointerCapture(e.pointerId)
  }, [])

  const onResizePointerMove = useCallback((e) => {
    if (!isDragging.current || !dragRef.current) return
    const { startX, startY, startW, startH } = dragRef.current
    const MIN_W = 240, MIN_H = 180
    const newW = Math.max(MIN_W, startW + (e.clientX - startX))
    const newH = Math.max(MIN_H, startH + (e.clientY - startY))
    setUserW(newW)
    setUserH(newH)
  }, [])

  const onResizePointerUp = useCallback((e) => {
    isDragging.current = false
    dragRef.current = null
    e.currentTarget.releasePointerCapture(e.pointerId)
  }, [])

  const appliedW = userW ?? size.w
  const appliedMaxH = userH ?? size.maxH

  return (
    <div
      ref={ref}
      className={popupStyles.shell}
      style={{ left: pos.left, top: pos.top, width: appliedW, maxHeight: appliedMaxH }}
      data-side={pos.side}
      role="dialog"
      aria-label="Events and URLs for the selected area"
    >
      <span className={`${popupStyles.arrow} ${pos.side === 'right' ? popupStyles.arrowRight : popupStyles.arrowLeft}`} style={{ top: pos.arrowTop - 6 }} />
      {children}
      {/* Corner drag-to-resize handle */}
      <div
        className={popupStyles.resizeHandle}
        aria-hidden="true"
        onPointerDown={onResizePointerDown}
        onPointerMove={onResizePointerMove}
        onPointerUp={onResizePointerUp}
        onPointerCancel={onResizePointerUp}
      >
        <svg width="10" height="10" viewBox="0 0 10 10" fill="none" xmlns="http://www.w3.org/2000/svg">
          <line x1="2" y1="9" x2="9" y2="2" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/>
          <line x1="5" y1="9" x2="9" y2="5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/>
          <line x1="8" y1="9" x2="9" y2="8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/>
        </svg>
      </div>
    </div>
  )
}
