import React, { useEffect, useRef, useState, useMemo, useCallback } from 'react';
import maplibregl from 'maplibre-gl';
import {
  RefreshCw,
  Search,
  X,
  MapPin,
  Clock as ClockIcon,
  Globe2,
  Activity
} from 'lucide-react';

import { WeatherLayerControl, WeatherVariableMeta } from './WeatherLayerControl';
import { WeatherLegend } from './WeatherLegend';
import { WeatherTimeControl } from './WeatherTimeControl';
import { PointWeatherGraphModal } from './PointWeatherGraphModal';
import { PipelineDashboardModal } from './PipelineDashboardModal';
import {
  BasemapStyle,
  BASEMAP_TILES,
  setBasemapStyle,
  initWeatherRasterLayers,
  updateWeatherRasterOverlay,
  updateWeatherRasterOpacity,
  prefetchVisibleTiles,
  updateIsobarLayers,
} from './weatherLayer';
import { WindParticleOverlay } from './layers/WindParticles';

const API_BASE_URL = typeof window !== 'undefined'
  ? `http://${window.location.hostname}:8082`
  : 'http://localhost:8082';

const INITIAL_VARIABLES: WeatherVariableMeta[] = [
  { id: 'temperature_2m', name: 'Temperature', unit: '°C', min: 15, max: 45 },
  { id: 'relative_humidity_2m', name: 'Relative Humidity', unit: '%', min: 0, max: 100 },
  { id: 'precipitation', name: 'Precipitation', unit: 'mm/h', min: 0.1, max: 80 },
  { id: 'wind_speed_10m', name: 'Wind Speed', unit: 'km/h', min: 0, max: 100 },
  { id: 'wind_direction_10m', name: 'Wind Direction', unit: '°', min: 0, max: 360 },
  { id: 'cloud_cover', name: 'Cloud Cover', unit: '%', min: 0, max: 100 },
];

interface StationWeather {
  id: number;
  code: string;
  name: string;
  country: string;
  profile: string;
  latitude: number;
  longitude: number;
  valid_time?: string | null;
  temperature_2m?: number | null;
  wind_speed_10m?: number | null;
  precipitation?: number | null;
  cloud_cover?: number | null;
}

// Tier 1: Primary Megacities (Always visible, ZL >= 1.0)
const TIER_1_STATIONS = new Set([
  'IND_DEL', // Delhi
  'IND_BOM', // Mumbai
  'IND_BLR', // Bengaluru
  'IND_CCU', // Kolkata
  'GLB_LON', // London
  'GLB_NYC', // New York
  'GLB_TYO', // Tokyo
  'GLB_DXB', // Dubai
  'GLB_SIN', // Singapore
  'GLB_PAR', // Paris
]);

// Tier 2: Regional Capitals & Major Hubs (Visible at ZL >= 4.2)
const TIER_2_STATIONS = new Set([
  'IND_DEL', 'IND_BOM', 'IND_BLR', 'IND_CCU',
  'GLB_LON', 'GLB_NYC', 'GLB_TYO', 'GLB_DXB', 'GLB_SIN', 'GLB_PAR',
  'IND_CHN', // Chennai
  'IND_HYD', // Hyderabad
  'IND_AMD', // Ahmedabad
  'IND_JAI', // Jaipur
  'IND_LKO', // Lucknow
  'IND_SXR', // Srinagar
  'IND_GAU', // Guwahati
  'IND_IXZ', // Port Blair
  'GLB_BJS', // Beijing
  'GLB_CAI', // Cairo
  'GLB_MOW', // Moscow
  'GLB_SYD', // Sydney
  'GLB_SAO', // Sao Paulo
  'GLB_CPT', // Cape Town
]);

// Tier 3: Secondary Cities & Economic Centers (Visible at ZL >= 5.2)
const TIER_3_STATIONS = new Set([
  'IND_DEL', 'IND_BOM', 'IND_BLR', 'IND_CCU',
  'GLB_LON', 'GLB_NYC', 'GLB_TYO', 'GLB_DXB', 'GLB_SIN', 'GLB_PAR',
  'IND_CHN', 'IND_HYD', 'IND_AMD', 'IND_JAI', 'IND_LKO', 'IND_SXR', 'IND_GAU', 'IND_IXZ',
  'GLB_BJS', 'GLB_CAI', 'GLB_MOW', 'GLB_SYD', 'GLB_SAO', 'GLB_CPT',
  'IND_PNQ', // Pune
  'IND_COK', // Kochi
  'IND_IXC', // Chandigarh
  'IND_BHO', // Bhopal
  'IND_PAT', // Patna
  'IND_BBI', // Bhubaneswar
  'IND_VTZ', // Visakhapatnam
  'IND_TRV', // Thiruvananthapuram
]);

// Helper to determine if station is visible based on current zoom level (ZL)
const isStationVisibleAtZoom = (code: string, zoom: number): boolean => {
  if (zoom < 4.2) return TIER_1_STATIONS.has(code);
  if (zoom < 5.2) return TIER_2_STATIONS.has(code);
  if (zoom < 6.2) return TIER_3_STATIONS.has(code);
  return true; // All stations visible at ZL >= 6.2
};

// Helper for dynamic typography class based on zoom level
const getZoomSizeClass = (zoom: number): string => {
  if (zoom < 4.0) return 'zl-compact';
  if (zoom < 5.8) return 'zl-medium';
  return 'zl-expanded';
};

const RECENT_SEARCHES_KEY = 'geocast_recent_searches_v2';

export const App: React.FC = () => {
  const mapContainerRef = useRef<HTMLDivElement>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);

  // Application state (Global View & Temperature Layer as default)
  const [variables] = useState<WeatherVariableMeta[]>(INITIAL_VARIABLES);
  const [activeVariable, setActiveVariable] = useState<string>('temperature_2m');
  const [activeModel] = useState<string>('gfs');
  const [isLayerVisible, setIsLayerVisible] = useState<boolean>(true);
  const [opacity, setOpacity] = useState<number>(0.65);
  const [basemapStyle, setBasemapStyleState] = useState<BasemapStyle>('satellite');
  const [timeline, setTimeline] = useState<string[]>([]);
  const [selectedTime, setSelectedTime] = useState<string>('');
  const [currentTime, setCurrentTime] = useState<string>('');
  const [activeProfile, setActiveProfile] = useState<string>('global');
  const [isRefreshing, setIsRefreshing] = useState<boolean>(false);
  const [currentZoom, setCurrentZoom] = useState<number>(1.8);

  // Search & Station state
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [isSearchOpen, setIsSearchOpen] = useState<boolean>(false);
  const [stationsWeather, setStationsWeather] = useState<StationWeather[]>([]);
  const [gazetteerResults, setGazetteerResults] = useState<any[]>([]);
  const [graphTarget, setGraphTarget] = useState<{ lat: number; lng: number; locationName: string } | null>(null);
  const [showLocationLabels] = useState<boolean>(false);
  const [showPipelineDashboard, setShowPipelineDashboard] = useState<boolean>(false);
  const [isLegendVisible, setIsLegendVisible] = useState<boolean>(true);
  const [recentSearches, setRecentSearches] = useState<string[]>(() => {
    try {
      const saved = localStorage.getItem(RECENT_SEARCHES_KEY);
      return saved ? JSON.parse(saved) : ['Mumbai', 'Delhi', 'Chennai', 'Bengaluru'];
    } catch {
      return ['Mumbai', 'Delhi', 'Chennai', 'Bengaluru'];
    }
  });

  const popupRef = useRef<maplibregl.Popup | null>(null);
  const windOverlayRef = useRef<WindParticleOverlay | null>(null);
  const stationMarkersRef = useRef<maplibregl.Marker[]>([]);

  const activeVarRef = useRef<string>(activeVariable);
  const activeModelRef = useRef<string>(activeModel);
  const selectedTimeRef = useRef<string>(selectedTime);
  const activeProfileRef = useRef<string>(activeProfile);

  useEffect(() => {
    activeVarRef.current = activeVariable;
  }, [activeVariable]);

  useEffect(() => {
    activeModelRef.current = activeModel;
  }, [activeModel]);

  useEffect(() => {
    selectedTimeRef.current = selectedTime;
  }, [selectedTime]);

  useEffect(() => {
    activeProfileRef.current = activeProfile;
  }, [activeProfile]);

  const handleProfileSwitch = (profile: string) => {
    setActiveProfile(profile);
    const map = mapRef.current;
    if (map) {
      if (profile === 'global') {
        map.flyTo({ center: [20.0, 20.0], zoom: 1.8, pitch: 0, essential: true });
      } else {
        map.flyTo({ center: [79.0, 22.0], zoom: 4.2, pitch: 0, essential: true });
      }
    }
  };

  // Reusable popup handler for clicks on map, station badges, or search items
  const showWeatherPopup = useCallback(async (lat: number, lng: number, label?: string) => {
    const map = mapRef.current;
    if (!map) return;

    const currentActive = activeVarRef.current;

    if (popupRef.current) {
      popupRef.current.remove();
    }

    const popup = new maplibregl.Popup({
      closeButton: true,
      closeOnClick: false,
      maxWidth: '350px',
      offset: 14,
    })
      .setLngLat([lng, lat])
      .setHTML(`
        <div style="font-size:12px; padding:4px;">
          <div style="display:flex; align-items:center; gap:6px; margin-bottom:4px;">
            <span style="display:inline-block; width:8px; height:8px; border-radius:50%; background:#22c55e; box-shadow:0 0 8px #22c55e; animation:pulse-dot 1.5s infinite;"></span>
            <span style="font-weight:700; color:#f8fafc; font-size:13px;">${label || 'Querying Live Weather...'}</span>
          </div>
          <div style="font-family:monospace; font-size:11px; color:#94a3b8;">${lat.toFixed(3)}° N, ${lng.toFixed(3)}° E</div>
        </div>
      `)
      .addTo(map);

    popupRef.current = popup;

    try {
      const currentProf = activeProfileRef.current;
      const currentMdl = activeModelRef.current;
      // Always fetch current live weather for the popup; trend graph & selective dates are on-demand
      const url = `${API_BASE_URL}/weather/point?lat=${lat}&lon=${lng}&active_variable=${currentActive}&profile=${currentProf}&model=${currentMdl}`;
      const res = await fetch(url);
      if (!res.ok) throw new Error('Query error');
      const data = await res.json();

      if (data.outside_bounds) {
        popup.setHTML(`
          <div style="font-size:12px; padding:2px;">
            <div style="color:#f87171; font-weight:700; margin-bottom:4px; font-size:13px;">Outside Coverage Area</div>
            <div style="color:#94a3b8; font-size:11px; font-family:monospace;">📍 ${lat.toFixed(3)}° N, ${lng.toFixed(3)}° E</div>
            <div style="color:#64748b; font-size:11px; margin-top:6px; line-height:1.4;">The weather raster covers the India Subcontinent and Global GFS grid.</div>
          </div>
        `);
        return;
      }

      const locationName = label || data.location_name || 'Forecast Location';
      const popupLayers = [
        { id: 'wind_speed_10m', label: 'Wind' },
        { id: 'precipitation', label: 'Rain, thunder' },
        { id: 'temperature_2m', label: 'Temperature' },
        { id: 'cloud_cover', label: 'Clouds' },
        { id: 'relative_humidity_2m', label: 'Humidity' },
        { id: 'snow_depth', label: 'Snow depth' },
      ];
      const activeLayerMeta = popupLayers.find((l) => l.id === currentActive);
      const activeVarData = data.variables?.[currentActive];

      let formattedTime = 'Current Live';
      if (data.time) {
        try {
          const d = new Date(data.time);
          formattedTime = d.toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short', timeZone: 'Asia/Kolkata' }) + ' ' +
                          d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Kolkata' }) + ' IST';
        } catch {}
      }

      const otherRowsHtml = popupLayers
        .filter((l) => l.id !== currentActive && data.variables?.[l.id])
        .map((l) => {
          const info = data.variables[l.id];
          return `
            <div style="display:flex; justify-content:space-between; align-items:center; padding:3px 0; border-bottom:1px solid rgba(255,255,255,0.05); font-size:11px;">
              <span style="color:#94a3b8;">${l.label}</span>
              <span style="font-family:monospace; color:#f8fafc; font-weight:600;">${info.value} ${info.unit}</span>
            </div>
          `;
        })
        .join('');

      popup.setHTML(`
        <div style="font-size:12px; line-height:1.5;">
          <div style="display:flex; justify-content:space-between; align-items:flex-start; margin-bottom:8px; border-bottom:1px solid rgba(255,255,255,0.1); padding-bottom:6px;">
            <div>
              <div style="font-weight:700; font-size:14px; color:#f8fafc; display:flex; align-items:center; gap:5px;">
                <span>📍</span>
                <span>${locationName}</span>
              </div>
              <div style="font-size:11px; color:#94a3b8; font-family:monospace;">
                ${lat.toFixed(3)}° N, ${lng.toFixed(3)}° E
              </div>
            </div>
            <div style="text-align:right; padding-right:28px;">
              <span style="display:inline-block; font-size:10px; font-weight:700; padding:2px 6px; border-radius:4px; background:rgba(34,197,94,0.2); color:#4ade80; border:1px solid rgba(34,197,94,0.4);">
                ● CURRENT
              </span>
              <div style="font-size:10px; color:#64748b; margin-top:2px;">
                ${formattedTime}
              </div>
            </div>
          </div>

          ${activeVarData ? `
            <div style="background:rgba(56,189,248,0.1); border:1px solid rgba(56,189,248,0.3); border-radius:8px; padding:8px 10px; margin-bottom:8px; display:flex; justify-content:space-between; align-items:center;">
              <div>
                <div style="font-size:11px; color:#94a3b8; font-weight:600;">${activeLayerMeta ? activeLayerMeta.label : activeVarData.name}</div>
                <div style="font-size:10px; color:#64748b;">Selected Active Layer</div>
              </div>
              <div style="font-size:18px; font-weight:800; color:#38bdf8; font-family:monospace;">
                ${activeVarData.value} <span style="font-size:12px; font-weight:500;">${activeVarData.unit}</span>
              </div>
            </div>
          ` : ''}

          <div style="display:flex; flex-direction:column; gap:2px;">
            ${otherRowsHtml}
          </div>

          <div style="margin-top:8px; padding-top:6px; border-top:1px solid rgba(255,255,255,0.06); display:flex; justify-content:space-between; align-items:center; font-size:10px; color:#64748b;">
            <span>🌐 NOAA GFS (0.25°)</span>
          </div>

          <button
            id="open-weather-graph-btn"
            style="margin-top:10px; width:100%; padding:7px 10px; border-radius:8px; background:linear-gradient(135deg, rgba(2,132,199,0.35), rgba(56,189,248,0.25)); border:1px solid rgba(56,189,248,0.45); color:#38bdf8; font-size:11px; font-weight:700; cursor:pointer; display:flex; align-items:center; justify-content:center; gap:6px;"
          >
            <span>📈 View Graph & Select Dates</span>
          </button>
        </div>
      `);

      setTimeout(() => {
        const btn = document.getElementById('open-weather-graph-btn');
        if (btn) {
          btn.onclick = () => {
            setGraphTarget({ lat, lng, locationName });
          };
        }
      }, 0);
    } catch (err) {
      popup.setHTML(`
        <div style="font-size:12px; color:#f87171; padding:2px;">
          <div style="font-weight:700;">Weather Query Failed</div>
          <div style="color:#94a3b8; font-size:11px; margin-top:4px;">Could not retrieve point data. Ensure backend is running.</div>
        </div>
      `);
    }
  }, []);

  // Initialize MapLibre
  useEffect(() => {
    if (!mapContainerRef.current) return;

    const map = new maplibregl.Map({
      container: mapContainerRef.current,
      maxTileCacheSize: 500,
      fadeDuration: 0,
      style: {
        version: 8,
        glyphs: 'https://demotiles.maplibre.org/font/{fontstack}/{range}.pbf',
        sources: {
          'basemap-base': {
            type: 'raster',
            tiles: BASEMAP_TILES.satellite.tiles,
            tileSize: 256,
            attribution: BASEMAP_TILES.satellite.attribution,
          },
        },
        layers: [
          {
            id: 'basemap-tiles',
            type: 'raster',
            source: 'basemap-base',
            minzoom: 0,
            maxzoom: 19,
          },
        ],
      },
      center: [20.0, 20.0],
      zoom: 1.8,
      pitch: 0,
    });

    map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), 'top-left');

    map.on('zoom', () => {
      setCurrentZoom(map.getZoom());
    });

    map.on('error', (e) => {
      const err = e?.error;
      const errMsg = typeof err === 'string' ? err : err?.message || '';
      if (err?.name === 'AbortError' || errMsg.toLowerCase().includes('abort')) {
        return;
      }
      console.warn('MapLibre event:', err || e);
    });

    map.on('click', (e) => {
      const { lng, lat } = e.lngLat;
      showWeatherPopup(lat, lng);
    });

    map.on('load', () => {
      (window as any).mapInstance = map;
      initWeatherRasterLayers(map, API_BASE_URL);
      updateWeatherRasterOverlay(
        map,
        activeVarRef.current,
        selectedTimeRef.current,
        opacity,
        API_BASE_URL,
        isLayerVisible,
        activeProfileRef.current,
        activeModelRef.current
      );

      const isobarsUrl = selectedTimeRef.current
        ? `${API_BASE_URL}/v1/isobars/${activeProfileRef.current}/${selectedTimeRef.current.slice(0, 13)}.geojson`
        : undefined;
      updateIsobarLayers(map, isLayerVisible && (activeVarRef.current === 'temperature_2m' || activeVarRef.current === 'wind_speed_10m'), isobarsUrl);

      try {
        const windOverlay = new WindParticleOverlay(map, false);
        windOverlayRef.current = windOverlay;
      } catch (err) {
        console.warn('Wind overlay initialization note:', err);
      }
    });

    mapRef.current = map;

    return () => {
      if (windOverlayRef.current) {
        windOverlayRef.current.destroy();
      }
      map.remove();
      mapRef.current = null;
    };
  }, [showWeatherPopup]);

  // Sync station weather data with MapLibre markers
  useEffect(() => {
    let isMounted = true;
    const fetchStations = async () => {
      try {
        const timeParam = selectedTime ? `&time_str=${encodeURIComponent(selectedTime)}` : '';
        const res = await fetch(`${API_BASE_URL}/api/db/stations/weather?model=${activeModel}${timeParam}`);
        if (res.ok) {
          const data = await res.json();
          if (isMounted) {
            setStationsWeather(data);
          }
        }
      } catch (err) {
        console.warn('Failed to load stations weather:', err);
      }
    };
    fetchStations();
    return () => {
      isMounted = false;
    };
  }, [selectedTime, activeModel]);

  // Render station labels on MapLibre with zoom-level (ZL) adaptive visibility and sizing
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;

    // Clear old markers
    stationMarkersRef.current.forEach((m) => m.remove());
    stationMarkersRef.current = [];

    // If location labels are turned off, do not add markers to the map
    if (!showLocationLabels || stationsWeather.length === 0) return;

    // Filter stations dynamically based on zoom level (ZL)
    const visibleStations = stationsWeather.filter((s) => isStationVisibleAtZoom(s.code, currentZoom));
    const sizeClass = getZoomSizeClass(currentZoom);

    visibleStations.forEach((s) => {
      const el = document.createElement('div');
      el.className = `location-map-label ${sizeClass}`;

      const tempDisplay = s.temperature_2m !== null && s.temperature_2m !== undefined
        ? `${Math.round(s.temperature_2m)}°`
        : '--';

      el.innerHTML = `
        <div class="location-city-name">${s.name}</div>
        <div class="location-city-temp">${tempDisplay}</div>
      `;

      el.addEventListener('click', (e) => {
        e.stopPropagation();
        showWeatherPopup(s.latitude, s.longitude, `${s.name}, ${s.country}`);
      });

      const marker = new maplibregl.Marker({ element: el })
        .setLngLat([s.longitude, s.latitude])
        .addTo(map);

      stationMarkersRef.current.push(marker);
    });
  }, [stationsWeather, currentZoom, showWeatherPopup, showLocationLabels]);

  // Fetch timeline on startup
  useEffect(() => {
    fetch(`${API_BASE_URL}/api/timeline?profile=${activeProfile}&model=${activeModel}`)
      .then((res) => res.json())
      .then((data) => {
        if (data.timeline && data.timeline.length > 0) {
          setTimeline(data.timeline);
          setSelectedTime(data.current_time || data.timeline[0]);
          setCurrentTime(data.current_time || data.timeline[0]);
        }
      })
      .catch((err) => console.error('Failed to load timeline:', err));
  }, [activeProfile, activeModel]);

  // Update weather raster layer when activeVariable, selectedTime, or activeProfile changes
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !map.isStyleLoaded()) return;

    updateWeatherRasterOverlay(
      map,
      activeVariable,
      selectedTime,
      opacity,
      API_BASE_URL,
      isLayerVisible,
      activeProfile,
      activeModel
    );

    const isobarsUrl = selectedTime
      ? `${API_BASE_URL}/v1/isobars/${activeProfile}/${selectedTime.slice(0, 13)}.geojson`
      : undefined;
    updateIsobarLayers(map, isLayerVisible && (activeVariable === 'temperature_2m' || activeVariable === 'wind_speed_10m'), isobarsUrl);

    if (windOverlayRef.current) {
      if (activeVariable === 'wind_speed_10m' && isLayerVisible && selectedTime) {
        const datePart = selectedTime.slice(0, 10);
        const hourPart = selectedTime.includes('T') ? selectedTime.split('T')[1].slice(0, 2) : '00';
        const pngUrl = `${API_BASE_URL}/weather/wind/${datePart}/${hourPart}.png?profile=${activeProfile}&model=${activeModel}`;
        const jsonUrl = `${API_BASE_URL}/weather/wind/${datePart}/${hourPart}.json?profile=${activeProfile}&model=${activeModel}`;
        windOverlayRef.current.loadFieldFromUrl(pngUrl, jsonUrl);
        windOverlayRef.current.setVisible(true);
      } else {
        windOverlayRef.current.setVisible(false);
      }
    }

    if (activeVariable && selectedTime && map) {
      // Predictive sliding-window prefetching: pre-warm the upcoming 2 timeline steps
      const upcomingTimes: string[] = [];
      if (timeline && timeline.length > 0) {
        const currIdx = timeline.indexOf(selectedTime);
        if (currIdx >= 0) {
          if (currIdx + 1 < timeline.length) upcomingTimes.push(timeline[currIdx + 1]);
          if (currIdx + 2 < timeline.length) upcomingTimes.push(timeline[currIdx + 2]);
        }
      }
      if (upcomingTimes.length === 0) upcomingTimes.push(selectedTime);
      prefetchVisibleTiles(map, API_BASE_URL, activeVariable, upcomingTimes, activeProfile, activeModel);
    }
  }, [activeVariable, selectedTime, activeProfile, activeModel, isLayerVisible, opacity, timeline]);

  // Update opacity
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !map.isStyleLoaded()) return;
    updateWeatherRasterOpacity(map, isLayerVisible ? opacity : 0.0);
  }, [opacity, isLayerVisible]);

  // Update basemap style
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    setBasemapStyle(map, basemapStyle);
  }, [basemapStyle]);

  const handleRefresh = async () => {
    setIsRefreshing(true);
    try {
      await fetch(`${API_BASE_URL}/api/refresh`, { method: 'POST' });
      const timeRes = await fetch(`${API_BASE_URL}/api/timeline?profile=${activeProfile}&model=${activeModel}`);
      const timeData = await timeRes.json();
      if (timeData.timeline && timeData.timeline.length > 0) {
        setTimeline(timeData.timeline);
        setSelectedTime(timeData.current_time || timeData.timeline[0]);
        setCurrentTime(timeData.current_time || timeData.timeline[0]);
      }
    } catch (e) {
      console.warn('Sync failed:', e);
    } finally {
      setIsRefreshing(false);
    }
  };

  // Debounced global gazetteer search
  useEffect(() => {
    const q = searchQuery.trim();
    if (q.length < 2) {
      setGazetteerResults([]);
      return;
    }
    const timer = setTimeout(() => {
      fetch(`${API_BASE_URL}/api/places/search?q=${encodeURIComponent(q)}&limit=8`)
        .then((r) => (r.ok ? r.json() : []))
        .then((data) => setGazetteerResults(Array.isArray(data) ? data : []))
        .catch(() => setGazetteerResults([]));
    }, 200);
    return () => clearTimeout(timer);
  }, [searchQuery]);

  // Autocomplete matching stations + global gazetteer places
  const matchingStations = useMemo(() => {
    if (!searchQuery.trim()) return [];
    const q = searchQuery.toLowerCase().trim();
    const stMatches = stationsWeather.filter(
      (s) => s.name.toLowerCase().includes(q) || s.country.toLowerCase().includes(q) || s.code.toLowerCase().includes(q)
    ).slice(0, 4);
    const seen = new Set(stMatches.map((s) => s.name.toLowerCase()));
    const extra: StationWeather[] = gazetteerResults
      .filter((p) => !seen.has((p.name || '').toLowerCase()))
      .map((p) => ({
        id: p.id,
        code: `GEO_${p.id}`,
        name: p.name,
        country: p.country || '',
        profile: 'global',
        latitude: p.latitude,
        longitude: p.longitude,
        temperature_2m: null,
      }));
    return [...stMatches, ...extra].slice(0, 8);
  }, [searchQuery, stationsWeather, gazetteerResults]);

  const handleSelectStation = (s: StationWeather) => {
    setSearchQuery('');
    setIsSearchOpen(false);

    // Persist to recent searches
    setRecentSearches((prev) => {
      const updated = [s.name, ...prev.filter((item) => item !== s.name)].slice(0, 5);
      try {
        localStorage.setItem(RECENT_SEARCHES_KEY, JSON.stringify(updated));
      } catch {}
      return updated;
    });

    const map = mapRef.current;
    if (map) {
      map.flyTo({
        center: [s.longitude, s.latitude],
        zoom: 6.5,
        essential: true,
        pitch: 0,
      });
      setTimeout(() => {
        showWeatherPopup(s.latitude, s.longitude, `${s.name}, ${s.country}`);
      }, 350);
    }
  };

  const handleSelectRecentName = (name: string) => {
    const found = stationsWeather.find((s) => s.name.toLowerCase() === name.toLowerCase());
    if (found) {
      handleSelectStation(found);
    } else {
      setSearchQuery(name);
    }
  };

  // Close search dropdown on outside click
  useEffect(() => {
    const handleOutsideClick = (e: MouseEvent) => {
      const target = e.target as HTMLElement;
      if (!target.closest('.search-container')) {
        setIsSearchOpen(false);
      }
    };
    window.addEventListener('mousedown', handleOutsideClick);
    return () => window.removeEventListener('mousedown', handleOutsideClick);
  }, []);

  return (
    <div style={{ position: 'relative', width: '100%', height: '100vh', overflow: 'hidden' }}>
      {/* Map Canvas Container */}
      <div ref={mapContainerRef} className="map-container" />

      {/* TOP NAVIGATION BAR */}
      <header
        className="glass-panel"
        style={{
          position: 'absolute',
          top: '12px',
          left: '16px',
          right: '16px',
          height: '50px',
          padding: '0 14px',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          zIndex: 20,
          borderRadius: '14px',
          background: 'rgba(11, 18, 33, 0.9)',
          backdropFilter: 'blur(24px) saturate(180%)',
          WebkitBackdropFilter: 'blur(24px) saturate(180%)',
          boxShadow: '0 16px 36px -4px rgba(0, 0, 0, 0.75), 0 0 0 1px rgba(255, 255, 255, 0.08)',
        }}
      >
        {/* Left: Location Search & Recent Autocomplete */}
        <div className="search-container" style={{ position: 'relative', display: 'flex', alignItems: 'center' }}>
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: '8px',
              background: 'rgba(0, 0, 0, 0.45)',
              padding: '6px 14px',
              borderRadius: '9999px',
              border: '1px solid rgba(255, 255, 255, 0.12)',
              width: isSearchOpen ? '270px' : '230px',
              transition: 'width 0.22s ease, border-color 0.2s ease',
            }}
          >
            <Search style={{ width: '14px', height: '14px', color: '#94a3b8', flexShrink: 0 }} />
            <input
              type="text"
              placeholder="Search city or location..."
              value={searchQuery}
              onFocus={() => setIsSearchOpen(true)}
              onChange={(e) => setSearchQuery(e.target.value)}
              style={{
                background: 'transparent',
                border: 'none',
                outline: 'none',
                color: '#f8fafc',
                fontSize: '12px',
                width: '100%',
              }}
            />
            {searchQuery && (
              <button
                onClick={() => setSearchQuery('')}
                style={{ background: 'transparent', border: 'none', color: '#94a3b8', cursor: 'pointer', padding: 0 }}
                title="Clear Search"
              >
                <X style={{ width: '13px', height: '13px' }} />
              </button>
            )}
          </div>

          {/* Autocomplete & Recents Dropdown */}
          {isSearchOpen && (
            <div
              className="glass-panel"
              style={{
                position: 'absolute',
                top: '46px',
                left: 0,
                width: '300px',
                background: 'rgba(11, 18, 33, 0.96)',
                backdropFilter: 'blur(24px)',
                borderRadius: '12px',
                boxShadow: '0 20px 48px rgba(0,0,0,0.85), 0 0 0 1px rgba(255,255,255,0.1)',
                padding: '8px',
                zIndex: 100,
                maxHeight: '280px',
                overflowY: 'auto',
              }}
            >
              {searchQuery.trim() ? (
                matchingStations.length > 0 ? (
                  matchingStations.map((s) => (
                    <div
                      key={s.id}
                      onClick={() => handleSelectStation(s)}
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        padding: '8px 10px',
                        borderRadius: '8px',
                        cursor: 'pointer',
                        transition: 'background 0.15s ease',
                      }}
                      onMouseEnter={(e) => (e.currentTarget.style.background = 'rgba(56, 189, 248, 0.15)')}
                      onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
                    >
                      <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                        <MapPin style={{ width: '13px', height: '13px', color: '#38bdf8' }} />
                        <div>
                          <div style={{ fontSize: '12px', fontWeight: 600, color: '#f8fafc' }}>{s.name}</div>
                          <div style={{ fontSize: '10px', color: '#94a3b8' }}>{s.country}</div>
                        </div>
                      </div>
                      {s.temperature_2m !== null && s.temperature_2m !== undefined && (
                        <span style={{ fontSize: '12px', fontWeight: 700, color: '#38bdf8', fontFamily: 'var(--font-mono)' }}>
                          {Math.round(s.temperature_2m)}°C
                        </span>
                      )}
                    </div>
                  ))
                ) : (
                  <div style={{ padding: '12px', fontSize: '12px', color: '#94a3b8', textAlign: 'center' }}>
                    No matching weather stations found
                  </div>
                )
              ) : (
                /* Recent Searches Section */
                <div>
                  <div style={{ fontSize: '10px', fontWeight: 700, color: '#64748b', textTransform: 'uppercase', letterSpacing: '0.06em', padding: '4px 8px' }}>
                    Recent Locations
                  </div>
                  {recentSearches.map((name) => (
                    <div
                      key={name}
                      onClick={() => handleSelectRecentName(name)}
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        gap: '8px',
                        padding: '7px 10px',
                        borderRadius: '7px',
                        cursor: 'pointer',
                        transition: 'background 0.15s ease',
                        fontSize: '12px',
                        color: '#cbd5e1',
                      }}
                      onMouseEnter={(e) => (e.currentTarget.style.background = 'rgba(255, 255, 255, 0.06)')}
                      onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
                    >
                      <ClockIcon style={{ width: '12px', height: '12px', color: '#94a3b8' }} />
                      <span>{name}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>

        {/* Center: Branding & Model Indicator */}
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
          {/* Circular Cyan/Blue Brand Icon */}
          <div
            style={{
              width: '30px',
              height: '30px',
              borderRadius: '50%',
              background: 'linear-gradient(135deg, #0284c7 0%, #0ea5e9 100%)',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              color: '#fff',
              boxShadow: '0 0 14px rgba(14, 165, 233, 0.55)',
            }}
          >
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
              <path d="M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9Z" />
            </svg>
          </div>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '7px' }}>
              <h1 style={{ fontSize: '14px', fontWeight: 800, letterSpacing: '-0.3px', color: '#f8fafc' }}>
                Geo<span style={{ color: '#38bdf8' }}>Cast</span>
              </h1>
              <span
                style={{
                  fontSize: '10px',
                  fontWeight: 700,
                  padding: '2px 7px',
                  borderRadius: '9999px',
                  background: 'rgba(2, 132, 199, 0.2)',
                  color: '#38bdf8',
                  border: '1px solid rgba(56, 189, 248, 0.4)',
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: '4px',
                }}
                title="NOAA Global Forecast System Operational Run"
              >
                <span style={{ width: '5px', height: '5px', borderRadius: '50%', background: '#22c55e' }} />
                <span>NOAA GFS (0.25°)</span>
              </span>
            </div>
            <div style={{ fontSize: '10px', color: '#94a3b8', letterSpacing: '0.2px' }}>
              10-Day Seamless Horizon (Past 5d ➔ Today ➔ Next 5d)
            </div>
          </div>
        </div>

        {/* Right: Region Switcher & Actions */}
        <div style={{ display: 'flex', alignItems: 'center', gap: '7px' }}>
          {/* India / Global View Selector */}
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              background: 'rgba(0, 0, 0, 0.45)',
              padding: '2px',
              borderRadius: '9px',
              border: '1px solid rgba(255, 255, 255, 0.08)',
              gap: '2px',
            }}
          >
            <button
              onClick={() => handleProfileSwitch('india_test')}
              style={{
                padding: '4px 10px',
                borderRadius: '7px',
                fontSize: '11px',
                fontWeight: activeProfile === 'india_test' ? 700 : 500,
                background:
                  activeProfile === 'india_test'
                    ? 'linear-gradient(135deg, #0284c7 0%, #0ea5e9 100%)'
                    : 'transparent',
                color: activeProfile === 'india_test' ? '#ffffff' : '#94a3b8',
                border: 'none',
                cursor: 'pointer',
                display: 'flex',
                alignItems: 'center',
                gap: '4px',
                transition: 'all 0.18s ease',
              }}
              title="Focus Indian Subcontinent (0–40°N, 60–102°E)"
            >
              <span>🇮🇳</span>
              <span>India</span>
            </button>

            <button
              onClick={() => handleProfileSwitch('global')}
              style={{
                padding: '4px 10px',
                borderRadius: '7px',
                fontSize: '11px',
                fontWeight: activeProfile === 'global' ? 700 : 500,
                background:
                  activeProfile === 'global'
                    ? 'linear-gradient(135deg, #10b981 0%, #059669 100%)'
                    : 'transparent',
                color: activeProfile === 'global' ? '#ffffff' : '#94a3b8',
                border: 'none',
                cursor: 'pointer',
                display: 'flex',
                alignItems: 'center',
                gap: '4px',
                transition: 'all 0.18s ease',
              }}
              title="Global GFS Grid Worldwide"
            >
              <Globe2 style={{ width: '12px', height: '12px' }} />
              <span>Global</span>
            </button>
          </div>

          {/* Refresh Pipeline Button */}
          <button
            onClick={handleRefresh}
            disabled={isRefreshing}
            className="btn-action"
            style={{ borderRadius: '9px', padding: '5px 10px', fontSize: '11px' }}
            title="Refresh Meteorological Data Pipeline"
          >
            <RefreshCw
              style={{
                width: '12px',
                height: '12px',
                animation: isRefreshing ? 'spin 1s linear infinite' : 'none',
              }}
            />
            <span>Refresh</span>
          </button>

          {/* Pipeline Health & Download Dashboard Button */}
          <button
            onClick={() => setShowPipelineDashboard(true)}
            className="btn-action"
            style={{ borderRadius: '9px', padding: '5px 10px', fontSize: '11px' }}
            title="Data Download & Pipeline Health Dashboard"
          >
            <Activity style={{ width: '12px', height: '12px', color: '#38bdf8' }} />
            <span>Pipeline</span>
          </button>
        </div>
      </header>

      {/* Floating Left: Live Zoom Level Indicator (below NavigationControl) */}
      <div
        className="glass-panel"
        style={{
          position: 'absolute',
          top: '176px',
          left: '16px',
          zIndex: 10,
          padding: '4px 9px',
          borderRadius: '8px',
          fontSize: '11px',
          fontWeight: 700,
          fontFamily: 'var(--font-mono)',
          color: '#38bdf8',
          background: 'rgba(11, 18, 33, 0.88)',
          border: '1px solid rgba(56, 189, 248, 0.3)',
          pointerEvents: 'none',
          userSelect: 'none',
        }}
        title="Current Map Zoom Level"
      >
        ZL {currentZoom.toFixed(1)}
      </div>

      {/* Floating Right: Modern Vertical Weather Layers Dock */}
      <div style={{ position: 'absolute', top: '74px', right: '16px', zIndex: 10 }}>
        <WeatherLayerControl
          variables={variables}
          activeVariable={activeVariable}
          isLayerVisible={isLayerVisible}
          opacity={opacity}
          basemapStyle={basemapStyle}
          isLegendVisible={isLegendVisible}
          onSelectVariable={(newVar) => {
            setActiveVariable(newVar);
            if (newVar === 'cloud_cover') {
              setOpacity(0.60); // Optimal default cloud opacity balancing cloud visibility and satellite basemap
            }
          }}
          onToggleVisibility={() => setIsLayerVisible((prev) => !prev)}
          onOpacityChange={setOpacity}
          onBasemapChange={setBasemapStyleState}
          onToggleLegend={() => setIsLegendVisible(!isLegendVisible)}
          onResetOpacity={() =>
            setOpacity(
              activeVariable === 'cloud_cover' ? 0.60 : activeVariable === 'snow_depth' ? 0.70 : 0.65
            )
          }
        />
      </div>

      {/* Floating Bottom Region: Stacked Weather Legend & 10-Day Multi-Day Timeline Scrubber */}
      <div
        style={{
          position: 'absolute',
          bottom: '16px',
          left: '16px',
          right: '16px',
          zIndex: 10,
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'center',
          pointerEvents: 'none',
          gap: '8px',
        }}
      >
        {/* Dynamic Weather Legend: Always sits directly above the timeline without any overlap */}
        {activeVariable && isLayerVisible && isLegendVisible && (
          <div
            style={{
              width: '100%',
              maxWidth: '1240px',
              display: 'flex',
              justifyContent: 'flex-start',
              alignItems: 'flex-end',
              pointerEvents: 'auto',
            }}
          >
            <div style={{ marginLeft: '4px' }}>
              <WeatherLegend
                activeVariable={activeVariable}
                apiBaseUrl={API_BASE_URL}
              />
            </div>
          </div>
        )}

        {/* 10-Day Multi-Day Timeline Scrubber */}
        <div style={{ width: '100%', maxWidth: '1240px', pointerEvents: 'auto' }}>
          <WeatherTimeControl
            timeline={timeline}
            selectedTime={selectedTime}
            currentTime={currentTime}
            model={activeModel}
            onSelectTime={setSelectedTime}
          />
        </div>
      </div>

      {/* On-Demand Weather Trend Graph & Selective Dates Modal */}
      {graphTarget && (
        <PointWeatherGraphModal
          isOpen={true}
          lat={graphTarget.lat}
          lon={graphTarget.lng}
          locationName={graphTarget.locationName}
          profile={activeProfile}
          model={activeModel}
          apiBaseUrl={API_BASE_URL}
          onClose={() => setGraphTarget(null)}
        />
      )}

      {/* Data Download & Pipeline Health Dashboard Modal */}
      <PipelineDashboardModal
        isOpen={showPipelineDashboard}
        apiBaseUrl={API_BASE_URL}
        onClose={() => setShowPipelineDashboard(false)}
      />
    </div>
  );
};
