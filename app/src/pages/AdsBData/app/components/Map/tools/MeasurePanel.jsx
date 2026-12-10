import { useState } from 'react';
import { fmtDist, fmtBearing } from '../../../lib/geo';
import ToolPanelShell, { PanelButton } from './ToolPanelShell';
import { toolTheme, measureLegs, measureText, copyText } from './toolUtils';

export default function MeasurePanel({ state, onClear, onClose, onStartFromSelected, canStartFromSelected, isDark }) {
  const t = toolTheme(isDark);
  const [copied, setCopied] = useState('');
  const { points, finished, speedKts } = state;
  const { legs, totalKm } = measureLegs(points, speedKts);

  const copy = async () => {
    setCopied((await copyText(measureText(state))) ? 'Copied' : 'Copy failed');
    setTimeout(() => setCopied(''), 1800);
  };

  return (
    <ToolPanelShell title="MEASURE" isDark={isDark} onClose={onClose}>
      <div style={{ color: t.muted }} className="leading-snug">
        {finished
          ? 'Measurement finished. Click to start a new one.'
          : points.length
            ? 'Click to add points. Double-click, Enter or right-click to finish. Backspace undoes, Esc clears.'
            : 'Click the map to start. Points snap to aircraft within 12 px.'}
      </div>
      <div className="flex flex-wrap items-center gap-1.5">
        <PanelButton isDark={isDark} primary onClick={onStartFromSelected} disabled={!canStartFromSelected}
          title={canStartFromSelected ? 'Start at the selected aircraft' : 'Select an aircraft first'}>
          FROM SELECTED
        </PanelButton>
      </div>

      {legs.length > 0 ? (
        <div className="flex flex-col gap-1">
          {legs.map(l => (
            <div key={l.n} className="rounded-lg px-2 py-1" style={{ backgroundColor: t.rowBg }}>
              <div className="flex items-baseline justify-between gap-2">
                <span style={{ color: t.muted }}>#{l.n}</span>
                <span className="font-bold">{fmtDist(l.km)}</span>
                <span style={{ color: t.accent }}>{fmtBearing(l.bearing)}</span>
              </div>
              {(l.from || l.to) && <div className="truncate" style={{ color: t.muted }}>{l.from || 'point'} → {l.to || 'point'}</div>}
              {l.eta && <div style={{ color: t.muted }}>≈ {l.eta} at {Math.round(speedKts)} kts</div>}
            </div>
          ))}
          <div className="flex items-baseline justify-between pt-1 border-t" style={{ borderColor: t.border }}>
            <span style={{ color: t.muted }}>TOTAL</span>
            <span className="font-bold text-[11px]">{fmtDist(totalKm)}</span>
          </div>
        </div>
      ) : (
        <div style={{ color: t.muted }}>{points.length ? 'Add a second point to get a distance.' : 'No points yet.'}</div>
      )}

      <div className="flex items-center gap-1.5 pt-1">
        <PanelButton isDark={isDark} onClick={copy} disabled={legs.length === 0}>COPY</PanelButton>
        <PanelButton isDark={isDark} onClick={onClear} disabled={points.length === 0}>CLEAR</PanelButton>
        <span style={{ color: t.muted }}>{copied}</span>
      </div>
    </ToolPanelShell>
  );
}
