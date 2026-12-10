import { useEffect, useRef, useState } from 'react'
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import { TIER_COLOR } from '../S2Grid/tierColor'
import { apiBounds } from '../../lib/worldWrap'
import { POPUP_SIZE, labelOnly, wrapPoly, cellFillOpacity, dotRadius, tierBreakdown, placePopup } from './lib/evg'
import styles from './EvgPage.module.css'

const NONE_COLOR = '#7d8590'
const color = (tier) => TIER_COLOR[tier] || NONE_COLOR
const STATE_ZOOM = 5
// The same base map as the Classic GDELT map: street tiles from the LAN OSM tile server (light / dark with the platform theme, same-origin through /adsb-tiles/), the
// country and state outlines drawn over them, and India always outlined (the platform's india-states.json).
const LIGHT_TILE_URL = '/adsb-tiles/styles/basic-preview/{z}/{x}/{y}.png'
const DARK_TILE_URL = '/adsb-tiles/styles/dark-preview/{z}/{x}/{y}.png'
const TILE_ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap</a> contributors'
const currentTileUrl = () => (document.documentElement.getAttribute('data-theme') === 'light' ? LIGHT_TILE_URL : DARK_TILE_URL)
const esc = (s) => String(s ?? '').replace(/[&<>]/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[ch]))

const centre = (poly) => [poly.reduce((a, p) => a + p[0], 0) / poly.length, poly.reduce((a, p) => a + p[1], 0) / poly.length]

/**
 * Leaflet is driven imperatively (as the S2 grid's map is): the page hands down finished payloads, Leaflet owns the layers.
 *  - S2 cells are polygons tinted by severity tier, with the EVENT COUNT written on them at levels 3-8 (the S2 grid's convention).
 *  - From level 9 the places themselves are drawn: exact places as filled dots, approximate ones (state/country centroid) as dashed rings.
 *  - Click a cell or a place = select it (the page scopes the right panel to it and `popup` opens next to the click); click empty map = clear.
 *  - Pan/zoom reports the viewport {n,s,e,w,zoom}; the page refetches the map for it.
 */
export default function EvgMap({ cells, points, level, showCells, selection, popup, onSelectCell, onSelectLocation, onClear, onViewport, newSince, flyTo, gridPick = null }) {
  const host = useRef(null)
  const ref = useRef({})
  const cb = useRef({})
  cb.current = { onSelectCell, onSelectLocation, onClear, onViewport, onToggleGrid: gridPick?.onToggle }
  const [anchorPx, setAnchorPx] = useState(null)
  const [box, setBox] = useState({ w: 0, h: 0 })

  useEffect(() => {
    const map = L.map(host.current, { zoomControl: true, minZoom: 2, maxZoom: 14, preferCanvas: true, maxBounds: [[-85, -180], [85, 180]], maxBoundsViscosity: 1 }).setView([22, 78], 4)
    const r = ref.current
    r.map = map
    if (import.meta.env.DEV) window.__evgMap = map   // dev-only handle for browser tests
    r.tiles = L.tileLayer(currentTileUrl(), { attribution: TILE_ATTRIBUTION, maxZoom: 19, updateWhenZooming: false, keepBuffer: 4 }).addTo(map)
    const onTheme = (e) => r.tiles?.setUrl(e?.detail === 'light' ? LIGHT_TILE_URL : e?.detail === 'dark' ? DARK_TILE_URL : currentTileUrl())      // follow the platform light / dark switch
    window.addEventListener('themechange', onTheme)
    r.onTheme = onTheme
    r.cellLayer = L.layerGroup().addTo(map)
    r.labelLayer = L.layerGroup().addTo(map)
    r.pointLayer = L.layerGroup().addTo(map)
    r.selLayer = L.layerGroup().addTo(map)
    r.gridLayer = L.layerGroup().addTo(map)       // the alert region picker: every S2 cell of the view, the picked ones highlighted
    fetch('/s2/borders_countries.geojson').then(x => x.json()).then(g => {
      if (ref.current.map) L.geoJSON(g, { style: { color: '#7d8a99', weight: 1, fillOpacity: 0 }, interactive: false }).addTo(map).bringToBack()      // outline only: the tiles are the land
    }).catch(() => {})
    fetch('/india-states.json').then(x => x.json()).then(g => {
      if (ref.current.map) L.geoJSON(g, { style: { color: '#1656aa', weight: 1.2, fill: false }, interactive: false }).addTo(map).bringToFront()      // India stays outlined at every zoom, as in Classic
    }).catch(() => {})
    const loadStates = () => {
      if (r.states || map.getZoom() < STATE_ZOOM) return
      r.states = true
      fetch('/s2/borders_states.geojson').then(x => x.json()).then(g => {
        if (ref.current.map) L.geoJSON(g, { style: { color: '#5d6b7c', weight: 0.6, fill: false, dashArray: '2 3' }, interactive: false }).addTo(map)
      }).catch(() => { r.states = false })
    }
    const report = () => {
      loadStates()
      const b = apiBounds(map.getBounds())
      cb.current.onViewport?.({ ...b, zoom: map.getZoom() })
    }
    map.on('moveend zoomend', report)
    map.on('click', () => cb.current.onClear?.())
    const size = () => { const s = map.getSize(); setBox({ w: s.x, h: s.y }) }
    // the container changes size without a window resize (banner appears, panels move): keep Leaflet and the popup placement in step
    const ro = new ResizeObserver(() => { map.invalidateSize(); size() })
    ro.observe(host.current)
    // bottom-left readout (the Classic map's): the zoom level, the S2 grid level, and the pointer's coordinates, live
    r.read = { level: null, coord: '' }
    const readout = L.control({ position: 'bottomleft' })
    readout.onAdd = function () { this._div = L.DomUtil.create('div', 's2-scalebar'); return this._div }
    readout.addTo(map)
    const paint = () => { if (readout._div) readout._div.innerHTML = `zoom <b>${map.getZoom()}</b>${r.read.level != null ? ` · S2 level <b>${r.read.level}</b>` : ''}${r.read.coord ? `<br>coord: <b>${r.read.coord}</b>` : ''}` }
    r.paintReadout = paint
    map.on('mousemove', (e) => { const ll = map.wrapLatLng(e.latlng); r.read.coord = `${ll.lat.toFixed(4)}, ${ll.lng.toFixed(4)}`; paint() })
    map.on('mouseout', () => { r.read.coord = ''; paint() })
    map.on('zoomend', paint)
    paint()
    size()
    report()
    return () => { ro.disconnect(); window.removeEventListener('themechange', r.onTheme); map.remove(); ref.current = {} }
  }, [])

  useEffect(() => { const r = ref.current; if (r.read) { r.read.level = level; r.paintReadout?.() } }, [level])

  // cells: polygons + the event count on them
  useEffect(() => {
    const { cellLayer, labelLayer } = ref.current
    if (!cellLayer) return
    cellLayer.clearLayers(); labelLayer.clearLayers()
    if (!showCells) return
    const labels = labelOnly(level)
    for (const c of cells || []) {
      if (!c.poly) continue
      const poly = wrapPoly(c.poly)
      const col = color(c.tier)
      const p = L.polygon(poly, { color: col, weight: 1, opacity: 0.6, fillColor: col, fillOpacity: cellFillOpacity(c), bubblingMouseEvents: false })
      p.bindTooltip(`<b>S2 ${esc(c.token)} · level ${level}</b><br>${tierBreakdown(c)}<br>${c.articles} articles · ${c.n_loc} place${c.n_loc === 1 ? '' : 's'}`
        + `${c.n_approx ? `<br>${c.n_approx} at an approximate position (state/country centroid)` : ''}`, { sticky: true })
      p.on('click', (e) => { L.DomEvent.stopPropagation(e); cb.current.onSelectCell?.(c, level, e.latlng) })
      p.addTo(cellLayer)
      if (labels) {
        const [la, lo] = centre(poly)
        L.marker([la, lo], { interactive: false, icon: L.divIcon({ className: 'evg-celllabel', html: `<span>${c.n}</span>`, iconSize: [0, 0] }) }).addTo(labelLayer)
      }
    }
  }, [cells, level, showCells])

  // places: dots (exact) / rings (approximate), from level 9 up
  useEffect(() => {
    const { pointLayer } = ref.current
    if (!pointLayer) return
    pointLayer.clearLayers()
    if (labelOnly(level)) return
    for (const p of points || []) {
      const approx = p.approx
      const isNew = newSince && p.updated_at && new Date(p.updated_at).getTime() > new Date(newSince).getTime()
      const r = dotRadius(p.n)
      const opts = approx
        ? { radius: r + 5, color: color(p.tier), weight: 1.6, dashArray: '3 4', fillColor: color(p.tier), fillOpacity: 0.08, bubblingMouseEvents: false }
        : { radius: r, color: isNew ? '#58a6ff' : '#0b0f14', weight: isNew ? 2.5 : 1, fillColor: color(p.tier), fillOpacity: 0.92, bubblingMouseEvents: false }
      const m = L.circleMarker([p.lat, p.lon], opts)
      m.bindTooltip(`<b>${esc(p.place || '(unnamed place)')}${approx ? ' · approximate' : ''}</b><br>${tierBreakdown(p)}<br>${esc((p.headline || '').slice(0, 110))}${p.headline_en && p.headline_en !== p.headline ? `<br><i>EN · ${esc(p.headline_en.slice(0, 110))}</i>` : ''}`, { sticky: true })
      m.on('click', (e) => { L.DomEvent.stopPropagation(e); cb.current.onSelectLocation?.(p, e.latlng) })
      m.addTo(pointLayer)
    }
  }, [points, level, newSince])

  // selection: halo around the chosen cell / ring on the chosen place
  useEffect(() => {
    const { selLayer } = ref.current
    if (!selLayer) return
    selLayer.clearLayers()
    if (selection?.kind === 'cell' && selection.cell.poly) {
      const poly = wrapPoly(selection.cell.poly)
      L.polygon(poly, { color: '#4c8dff', weight: 10, opacity: 0.4, fill: false, interactive: false }).addTo(selLayer)
      L.polygon(poly, { color: '#fff', weight: 3, fill: false, interactive: false }).addTo(selLayer)
    } else if (selection?.kind === 'location') {
      L.circleMarker([selection.point.lat, selection.point.lon], { radius: dotRadius(selection.point.n) + 8, color: '#fff', weight: 2.5, fill: false, interactive: false }).addTo(selLayer)
    }
  }, [selection])

  // Alert setting -> Add grid: the S2 grid of the view is drawn over the map; a click adds or removes a cell, and the cells picked so far are highlighted.
  useEffect(() => {
    const { gridLayer } = ref.current
    if (!gridLayer) return
    gridLayer.clearLayers()
    if (!gridPick?.cells) return
    const picked = new Set(gridPick.tokens || [])
    for (const c of gridPick.cells) {
      if (!c.poly) continue
      const on = picked.has(c.token)
      const p = L.polygon(wrapPoly(c.poly), { color: on ? '#f5a623' : '#8fa1b5', weight: on ? 3 : 1, opacity: on ? 1 : 0.55, fillColor: '#f5a623', fillOpacity: on ? 0.28 : 0.03, bubblingMouseEvents: false })
      p.bindTooltip(`S2 ${esc(c.token)}: click to ${on ? 'remove it from' : 'add it to'} the alert`, { sticky: true })
      p.on('click', (e) => { L.DomEvent.stopPropagation(e); cb.current.onToggleGrid?.(c.token) })
      p.addTo(gridLayer)
    }
  }, [gridPick?.cells, gridPick?.tokens])

  // the popup follows the clicked spot while the map moves
  useEffect(() => {
    const map = ref.current.map
    if (!map || !selection?.anchor) { setAnchorPx(null); return undefined }
    const upd = () => { const pt = map.latLngToContainerPoint([selection.anchor.lat, selection.anchor.lng ?? selection.anchor.lon]); setAnchorPx({ x: pt.x, y: pt.y }) }
    upd()
    map.on('move zoom resize', upd)
    return () => map.off('move zoom resize', upd)
  }, [selection])

  useEffect(() => {
    if (!flyTo || !ref.current.map) return
    if (flyTo.bounds) ref.current.map.fitBounds(flyTo.bounds, { padding: [30, 30], maxZoom: 7, animate: false })     // a storyline: fit all its places
    else ref.current.map.flyTo([flyTo.lat, flyTo.lon], Math.max(ref.current.map.getZoom(), 6), { duration: 0.6 })
  }, [flyTo])

  const pos = popup && anchorPx && box.w ? placePopup(anchorPx, POPUP_SIZE, box) : null
  return (
    <div style={{ position: 'relative', width: '100%', height: '100%' }}>
      <div ref={host} style={{ width: '100%', height: '100%', background: '#0d1117' }} data-testid="evg-map" />
      {pos && <div className={styles.popupWrap} style={{ left: pos.x, top: pos.y, width: POPUP_SIZE.w, maxHeight: POPUP_SIZE.h }} data-testid="evg-popup">{popup}</div>}
    </div>
  )
}
