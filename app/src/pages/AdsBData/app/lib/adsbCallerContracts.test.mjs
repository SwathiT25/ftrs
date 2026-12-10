import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const read = (path) => readFile(new URL(path, import.meta.url), 'utf8');

test('flight selection resets per-aircraft history before the actual path effect runs', async () => {
  const context = await read('../context/FlightContext.jsx');
  const selectFlight = context.slice(context.indexOf('const selectFlight ='), context.indexOf('const updateFlight ='));
  assert.match(selectFlight, /setSelectedPathDate\(null\)/);
  assert.match(selectFlight, /setActiveFlightDates\(\[\]\)/);
  assert.match(context, /api\.flights\.getActiveDates\(hex\)/);
  assert.match(context, /api\.flights\.getPath\(hex, dateQueryParam\)/);
  assert.match(context, /\[selectedId, selectedPathDate, selectedHistoricalFlight\]/);
});

test('custom history chip stays in local range mode and stale aircraft responses are ignored', async () => {
  const [history, anomalies] = await Promise.all([
    read('../components/DetailPanel/tabs/HistoryTab.jsx'),
    read('../components/DetailPanel/tabs/AnomaliesTab.jsx'),
  ]);
  assert.match(history, /setIsCustom\(value => !value\)/);
  assert.match(history, /if \(d === 'CUSTOM'\) return/);
  assert.match(history, /if \(!active\) return/);
  assert.match(history, /return \(\) => \{ active = false; \}/);
  assert.match(anomalies, /if \(!active\) return/);
  assert.match(anomalies, /return load\(flight\?\.hex/);
});

test('timeline zoom and visible-range zone-strip mapping are wired into the rendered scrubber', async () => {
  const [timeBar, utils] = await Promise.all([
    read('../components/TimeBar.jsx'),
    read('./flightUtils.js'),
  ]);
  assert.match(timeBar, /zoomLevel=\{timelineZoom\}/);
  assert.match(timeBar, /getVisibleTimeWindow\(rangeStartMs, rangeEndMs, zoomLevel, currentTimestamp\?\.getTime\(\)\)/);
  assert.match(timeBar, /mapZoneEventsToStrips\(zoneEvents, startMs, endMs\)/);
  assert.match(utils, /export function getVisibleTimeWindow/);
  assert.match(utils, /export function mapZoneEventsToStrips/);
});

test('Pattern-of-Life corridor state reaches an actual map Polygon', async () => {
  const [pol, map] = await Promise.all([
    read('../components/DetailPanel/tabs/PolTab.jsx'),
    read('../components/Map/WorldMap.jsx'),
  ]);
  assert.match(pol, /setPolCorridor\(profile\.spatial_corridors\)/);
  assert.match(map, /selectedFlight: contextSelectedFlight, selectAllCategories, historySearchResults, isLive, sidebarMode, polCorridor/);
  assert.match(map, /Array\.isArray\(polCorridor\) && \(\s*<PolCorridorLayer rings=\{polCorridor\}/);
  assert.match(map, /<CircleMarker key=\{`pol-corridor-dot-/);
  assert.match(map, /<Polygon key=\{`pol-corridor-/);
});

test('selected-airport lookup queries only the missing ICAO codes', async () => {
  const map = await read('../components/Map/WorldMap.jsx');
  assert.match(map, /highlightedAirportIcaos\.filter\(ic => !existing\.has\(ic\)\)/);
  assert.match(map, /\/api\/airports\/search\?q=\$\{encodeURIComponent\(icao\)\}/);
  assert.doesNotMatch(map, /bbox=-180/);
});

test('flight cards are memoized with a comparator so unchanged cards skip poll renders', async () => {
  const [sidebar, card, virtualList, border] = await Promise.all([
    read('../components/Sidebar/index.jsx'),
    read('../components/Sidebar/FlightCard.jsx'),
    read('../components/Sidebar/VirtualizedFlightList.jsx'),
    read('../components/Sidebar/BorderWatchPanel.jsx'),
  ]);
  assert.match(sidebar, /<VirtualizedFlightList\s+items=\{filtered\}/);
  assert.match(sidebar, /<VirtualizedFlightList\s+items=\{historyFlights\}/);
  assert.match(border, /<VirtualizedFlightList\s+items=\{filteredList\}/);
  assert.match(virtualList, /renderedIndices\.map/);
  assert.match(virtualList, /starred=\{isWatchlisted\(flight\?\.hex, flight\?\.callsign\)\}/);
  assert.match(sidebar, /\? filtered\.length\s+: historyFlights\.length/);
  assert.match(card, /const areFlightCardPropsEqual =/);
  assert.match(card, /prev\.toggleWatchlist === next\.toggleWatchlist/);
  assert.match(card, /memo\(\(\{ flight, selected, selectFlight, index, starred, toggleWatchlist, \.\.\.accessibilityProps \}\) =>/);
  assert.match(card, /\}, areFlightCardPropsEqual\)/);
});

test('live clock, account profile refresh, alert toasts, and preference search use guarded callers', async () => {
  const [context, profile, navbar, preferences, aircraft] = await Promise.all([
    read('../context/FlightContext.jsx'),
    read('../pages/UserProfile.jsx'),
    read('../components/Navbar.jsx'),
    read('../pages/UserPreferencesWindow.jsx'),
    read('../components/Map/AircraftLayer.jsx'),
  ]);
  assert.match(context, /if \(!isLive\) return;[\s\S]*setInterval\(updateLiveClock, 1000\)/);
  assert.match(profile, /if \(!silent\) setFullName\(me\.full_name \|\| ''\)/);
  assert.match(profile, /if \(!silent\) \{[\s\S]*setSelectedAlerts/);
  assert.match(profile, /fetchUnifiedLogs\(logFiltersRef\.current\)/);
  assert.match(navbar, /notifiedAlertKeys\.current\.has\(key\)/);
  assert.match(navbar, /alertReadStorageKey\(currentUser\)/);
  // Bound to the marker (opens on hover) and built lazily from the latest flight data -- never
  // rebuilt for every aircraft on every refresh (that was most of the dashboard's script time).
  assert.match(aircraft, /marker\.bindTooltip\(\(\) => buildFlightHoverHtml\(entry\.flight\)/);
  assert.doesNotMatch(aircraft, /setTooltipContent\(buildFlightHoverHtml\(fl\)\)/);
  assert.doesNotMatch(aircraft, /marker\.openTooltip\(/);
  assert.match(preferences, /setTimeout\(\(\) => handleSearchCandidates\(query\), 250\)/);
  assert.match(preferences, /searchRequestRef\.current \+= 1/);
  assert.match(preferences, /clearTimeout\(searchDebounceRef\.current\)/);
});

test('map control offsets account for the selected-flight detail panel', async () => {
  const [map, dashboard, panel, mapIndex] = await Promise.all([
    read('../components/Map/WorldMap.jsx'),
    read('../pages/Dashboard.jsx'),
    read('../components/DetailPanel/index.jsx'),
    read('../components/Map/index.jsx'),
  ]);
  assert.match(panel, /--adsb-detail-panel-offset/);
  assert.match(map, /right: contextSelectedFlight \? 'calc\(var\(--adsb-detail-panel-offset, 420px\) \+ 16px\)' : '14px'/);
  assert.match(mapIndex, /right: hasSelectedFlight \? 'calc\(var\(--adsb-detail-panel-offset, 420px\) \+ 16px\)' : '16px'/);
  assert.match(dashboard, /fixed right-0 top-14 bottom-0 z-\[2000\]/);
});
