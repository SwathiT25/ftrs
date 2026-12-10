import { useState, useEffect } from 'react';
import { useTheme } from '../context/ThemeContext';
import { useFlight } from '../context/FlightContext';
import { serverNow } from '../lib/serverClock';
import { formatTime } from '../../../../lib/dateFormat'

export default function StatusBar() {
  const { isDark } = useTheme();
  const { flights, loading, error, isLive } = useFlight();

  const anomalyCount = flights.filter(f => f.status === 'anomaly').length;
  const watchCount = flights.filter(f => f.status === 'watch').length;
  const [now, setNow] = useState(() => serverNow());
  useEffect(() => {
    const timer = setInterval(() => setNow(serverNow()), 1000);
    return () => clearInterval(timer);
  }, []);
  const nowLabel = formatTime(now, undefined, { seconds: true });

  const dim = isDark ? '#71717a' : '#71717a';
  const sep = isDark ? '#1e293b' : '#cbd5e1';
  const bg = isDark ? '#060814' : '#f8fafc';
  const borderTop = isDark ? '#16223A' : '#e2e8f0';

  function Sep() {
    return <span className="font-mono text-[9px] select-none opacity-60" style={{ color: sep }}>|</span>;
  }

  return (
    <div
      className="h-8 flex items-center justify-between px-4 flex-shrink-0 gap-4 select-none z-20"
      style={{ backgroundColor: bg, borderTop: `1px solid ${borderTop}` }}
    >
      <div className="flex items-center gap-2.5 flex-shrink-0">
        <div className="flex items-center gap-1.5 whitespace-nowrap">
          <span
            className={`w-1.5 h-1.5 rounded-full flex-shrink-0 ${loading ? 'bg-amber-400' : error ? 'bg-red-500' : isLive ? 'bg-green-500' : 'bg-blue-400'}`}
          />
          <span className="font-mono text-[9.5px] font-semibold tracking-wider" style={{ color: dim }}>
            {loading ? (isLive ? 'LOADING LIVE DATA' : 'LOADING HISTORY') : error ? (isLive ? 'LIVE DATA ERROR' : 'HISTORY ERROR') : isLive ? 'LIVE DATA LOADED' : 'HISTORICAL VIEW'}
          </span>
        </div>
      </div>

      <div className="flex items-center gap-2.5 min-w-0 flex-shrink-0">
        <span className="font-mono text-[9.5px] font-medium tracking-wider whitespace-nowrap" style={{ color: dim }}>
          {flights.length} {isLive ? 'LIVE VIEW FLIGHTS' : 'HISTORICAL FLIGHTS'}
        </span>
        <Sep />
        <span className="font-mono text-[9.5px] font-medium tracking-wider whitespace-nowrap" style={{ color: dim }}>
          {nowLabel}
        </span>
        <Sep />
        <span className="font-mono text-[9.5px] font-medium tracking-wider whitespace-nowrap opacity-60" style={{ color: dim }}>
          v1.0.0
        </span>
      </div>
    </div>
  );
}
