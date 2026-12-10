import { useState } from 'react';
import { useTheme } from '../../../context/ThemeContext';
import { useFlight } from '../../../context/FlightContext';

function getGeodesicDistance(lat1, lon1, lat2, lon2) {
  if (lat1 == null || lon1 == null || lat2 == null || lon2 == null) return null;
  const R = 6371000; // Earth radius in meters
  const dLat = (lat2 - lat1) * Math.PI / 180;
  const dLon = (lon2 - lon1) * Math.PI / 180;
  const a =
    Math.sin(dLat / 2) * Math.sin(dLat / 2) +
    Math.cos(lat1 * Math.PI / 180) * Math.cos(lat2 * Math.PI / 180) *
    Math.sin(dLon / 2) * Math.sin(dLon / 2);
  const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  return R * c;
}

export default function PredictionTab() {
  const { isDark } = useTheme();
  const { predictions, loadingPredictions, selectedFlight, focusOnMap } = useFlight();
  const [activeHorizon, setActiveHorizon] = useState(5);

  const cardCls = isDark
    ? 'bg-slate-950/40 border-slate-800/80 backdrop-blur-sm'
    : 'bg-white border-slate-100 shadow-sm';
  
  const labelCls = `text-[9px] font-display font-bold tracking-[0.2em] ${isDark ? 'text-slate-500' : 'text-slate-400'}`;

  const predList = Array.isArray(predictions)
    ? predictions
    : (predictions?.latest || predictions?.raw || []);

  const hasPredictions = predList.length > 0;

  // Filter predictions matching selected horizon
  const activePred = hasPredictions
    ? predList.find(p => p.horizon_minutes === activeHorizon)
    : null;

  const isGrounded = !!selectedFlight?.isGrounded;
  const isLoading = loadingPredictions || predictions == null;

  // Calculate error distance in meters
  const forecastDisplacement = activePred && selectedFlight && selectedFlight.latLon
    ? getGeodesicDistance(
        selectedFlight.latLon[0],
        selectedFlight.latLon[1],
        activePred.predicted_lat,
        activePred.predicted_lon
      )
    : null;

  return (
    <div className="space-y-6">
      {/* Model State Status */}
      <div className={`p-5 rounded-2xl border ${cardCls}`}>
        <div className="flex items-center gap-3 mb-4">
          <div className={`w-2.5 h-2.5 rounded-full ${hasPredictions && !isGrounded ? 'bg-indigo-500 animate-pulse' : (isDark ? 'bg-slate-800' : 'bg-slate-200')}`} />
          <span className={labelCls}>PREDICTION DATA STATUS</span>
        </div>
        <p className={`text-[12px] font-display font-black tracking-wider ${hasPredictions && !isGrounded ? 'text-indigo-400' : (isDark ? 'text-slate-600' : 'text-slate-400')}`}>
          {isLoading && !hasPredictions && !isGrounded ? 'LOADING PREDICTION DATA...' : hasPredictions && !isGrounded ? 'PREDICTION RECORDS AVAILABLE' : 'NO FORECAST FOR THIS AIRCRAFT'}
        </p>
        <p className={`text-[11px] mt-2 leading-relaxed ${isDark ? 'text-slate-400' : 'text-slate-500'}`}>
          {isGrounded 
            ? 'Aircraft is currently grounded. Trajectory predictions are disabled. (Note: When ground speed drops to 0 or ≤1 knot, the aircraft is classified as grounded even if the reported transponder altitude is non-zero, which typically happens when parked at high-elevation airports or due to stale/stuck sensors).'
            : hasPredictions
            ? 'Forecast records are available from the prediction service.'
            : isLoading
            ? 'Requesting forecasts from the prediction service.'
            : 'The prediction service returned no records for this aircraft. Forecasts are stored per aircraft once generated; if none are stored, the server tries to build one from the aircraft\'s live position and recent track, and returns nothing when the aircraft has no live position or too little track history yet (or the predictor is unavailable). Forecasts also appear automatically if it starts reporting.'}
        </p>
      </div>

      {isGrounded ? (
        <div className={`p-8 rounded-2xl border flex flex-col items-center justify-center gap-3 text-center ${cardCls}`}
             style={{ borderColor: 'rgba(239, 68, 68, 0.25)', background: 'rgba(239, 68, 68, 0.03)' }}>
          <div className="w-10 h-10 rounded-full bg-red-950/20 flex items-center justify-center">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#ef4444" strokeWidth="2">
              <circle cx="12" cy="12" r="10" />
              <path d="M12 8v4" />
              <path d="M12 16h.01" />
            </svg>
          </div>
          <span className="text-[10px] font-display font-bold tracking-widest text-red-500 uppercase">
            AIRCRAFT IS GROUNDED
          </span>
          <p className={`text-[11px] leading-relaxed max-w-[280px] ${isDark ? 'text-slate-400' : 'text-slate-500'}`}>
            Trajectory predictions are only compiled for airborne aircraft. Speed = 0 or on-ground signal indicates the aircraft is parked, rendering coordinates static.
          </p>
        </div>
      ) : hasPredictions ? (
        <>
          {/* Horizon Pills Navigation */}
          <div className="space-y-2">
            <span className={labelCls}>FORECAST HORIZONS</span>
            <div className={`p-1 rounded-xl border flex gap-1 ${isDark ? 'bg-slate-950/60 border-slate-900' : 'bg-slate-50 border-slate-200'}`}>
              {[5, 10, 15].map(min => (
                <button
                  key={min}
                  onClick={() => setActiveHorizon(min)}
                  className={`flex-1 py-2 rounded-lg text-[10px] font-display font-bold tracking-widest transition-all duration-300 ${
                    activeHorizon === min
                      ? 'bg-indigo-600 text-white shadow-lg shadow-indigo-600/30'
                      : `text-slate-400 hover:text-slate-300 ${isDark ? 'hover:bg-slate-900/40' : 'hover:bg-slate-100'}`
                  }`}
                >
                  +{min} MIN
                </button>
              ))}
            </div>
          </div>

          {activePred ? <>
          {/* Forecast Position Comparison Grid */}
          <div className="grid grid-cols-2 gap-3">
            <div
              className={`p-4 rounded-xl border flex flex-col gap-1.5 ${cardCls} ${activePred.predicted_lat != null && activePred.predicted_lon != null ? 'cursor-pointer hover:border-indigo-500/60' : ''}`}
              title="Show forecast position on map"
              onClick={() => focusOnMap?.({ lat: activePred.predicted_lat, lon: activePred.predicted_lon })}
            >
              <span className={`text-[9px] font-display font-bold tracking-wider text-indigo-400`}>
                FORECAST ({activeHorizon}M)
              </span>
              <span className={`text-[12px] font-mono font-bold tracking-wide ${isDark ? 'text-slate-200' : 'text-slate-800'}`}>
                {activePred.predicted_lat?.toFixed(4)}°, {activePred.predicted_lon?.toFixed(4)}°
              </span>
            </div>

            <div
              className={`p-4 rounded-xl border flex flex-col gap-1.5 ${cardCls} ${selectedFlight.latLon ? 'cursor-pointer hover:border-blue-500/60' : ''}`}
              title="Show current position on map"
              onClick={() => selectedFlight.latLon && focusOnMap?.({ lat: selectedFlight.latLon[0], lon: selectedFlight.latLon[1] })}
            >
              <span className={`text-[9px] font-display font-bold tracking-wider text-blue-400`}>
                CURRENT POSITION
              </span>
              <span className={`text-[12px] font-mono font-bold tracking-wide ${isDark ? 'text-slate-200' : 'text-slate-800'}`}>
                {selectedFlight.latLon ? `${selectedFlight.latLon[0].toFixed(4)}°, ${selectedFlight.latLon[1].toFixed(4)}°` : 'N/A'}
              </span>
            </div>
          </div>

          {/* Separation Error analysis */}
          <div className="space-y-2">
            <span className={labelCls}>FORECAST DISPLACEMENT</span>
            <div className={`p-5 rounded-xl border relative overflow-hidden ${cardCls}`}
                 style={{ borderLeft: '4px solid rgb(79, 70, 229)' }}>
              <span className={`text-[10px] font-display font-bold ${isDark ? 'text-slate-400' : 'text-slate-500'}`}>
                Distance from current position
              </span>
              <div className="flex items-baseline gap-1 mt-1">
                <span className={`text-2xl font-mono font-black ${isDark ? 'text-white' : 'text-slate-900'}`}>
                  {forecastDisplacement != null ? Math.round(forecastDisplacement).toLocaleString() : '---'}
                </span>
                <span className={`text-[10px] font-display font-bold ${isDark ? 'text-slate-500' : 'text-slate-400'}`}>
                  METERS
                </span>
              </div>
              <p className={`text-[10px] mt-2 leading-relaxed ${isDark ? 'text-slate-500' : 'text-slate-400'}`}>
                Great-circle distance from the current reported position to the forecast coordinate. This is displacement, not prediction accuracy.
              </p>
            </div>
          </div>

          {/* Model displacement offsets */}
          <div className="space-y-2">
            <span className={labelCls}>FORECAST DISPLACEMENT OFFSETS</span>
            <div className="grid grid-cols-2 gap-3">
              <div className={`p-4 rounded-xl border flex flex-col gap-1 ${cardCls}`}>
                <span className={`text-[9px] font-display font-bold tracking-wider ${isDark ? 'text-slate-500' : 'text-slate-400'}`}>
                  NORTH OFFSET
                </span>
                <div className="flex items-baseline gap-1">
                  <span className={`text-lg font-mono font-black ${isDark ? 'text-slate-200' : 'text-slate-800'}`}>
                    {activePred.delta_north_m ? Math.round(activePred.delta_north_m).toLocaleString() : '0'}
                  </span>
                  <span className="text-[9px] font-display font-bold text-slate-500">M</span>
                </div>
              </div>

              <div className={`p-4 rounded-xl border flex flex-col gap-1 ${cardCls}`}>
                <span className={`text-[9px] font-display font-bold tracking-wider ${isDark ? 'text-slate-500' : 'text-slate-400'}`}>
                  EAST OFFSET
                </span>
                <div className="flex items-baseline gap-1">
                  <span className={`text-lg font-mono font-black ${isDark ? 'text-slate-200' : 'text-slate-800'}`}>
                    {activePred.delta_east_m ? Math.round(activePred.delta_east_m).toLocaleString() : '0'}
                  </span>
                  <span className="text-[9px] font-display font-bold text-slate-500">M</span>
                </div>
              </div>
            </div>
          </div>
          </> : <p className={`text-[11px] text-center py-5 ${isDark ? 'text-slate-400' : 'text-slate-500'}`}>No forecast is available for the selected horizon (+{activeHorizon} min). Select another horizon.</p>}
        </>
      ) : null}
    </div>
  );
}
