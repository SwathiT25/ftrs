import { toolTheme } from './toolUtils';

// Floating card shared by the measure and area panels. Top-left, under the WATCHLIST button,
// clear of the zoom control / hidden-aircraft chip (bottom-left), legend (bottom-right) and
// the detail panel + toolbar (right).
export default function ToolPanelShell({ title, isDark, onClose, children, width = 300 }) {
  const t = toolTheme(isDark);
  return (
    <div
      data-adsb-tool-ui
      className="absolute z-[1002] rounded-2xl border shadow-2xl backdrop-blur-md flex flex-col font-mono"
      style={{
        // Below the WATCHLIST pill and the FILTER OPTIONS card (which ends ~102px down the map).
        top: '112px', left: '14px', width, maxWidth: 'calc(100% - 28px)',
        maxHeight: 'calc(100% - 112px - 80px)',
        backgroundColor: t.bg, borderColor: t.border, color: t.text,
      }}
    >
      <div className="flex items-center justify-between px-3 py-2 border-b flex-shrink-0" style={{ borderColor: t.border }}>
        <div className="text-[10px] font-bold tracking-widest" style={{ color: t.accent }}>{title}</div>
        <button type="button" onClick={onClose} aria-label={`Close ${title}`} title="Close (Esc)"
          className="text-[12px] font-bold leading-none px-1.5 py-0.5 rounded-md cursor-pointer hover:opacity-70"
          style={{ color: t.muted }}>✕</button>
      </div>
      <div className="px-3 py-2 overflow-y-auto min-h-0 flex flex-col gap-2 text-[10px]">{children}</div>
    </div>
  );
}

export function PanelButton({ isDark, onClick, disabled, children, primary, title }) {
  const t = toolTheme(isDark);
  return (
    <button type="button" onClick={onClick} disabled={disabled} title={title}
      className="px-2.5 py-1 rounded-lg border text-[9px] font-bold tracking-wider cursor-pointer transition-opacity disabled:opacity-40 disabled:cursor-not-allowed hover:opacity-80"
      style={{
        borderColor: primary ? t.accent : t.border,
        backgroundColor: primary ? 'rgba(59,130,246,0.15)' : 'transparent',
        color: primary ? t.accent : t.text,
      }}>
      {children}
    </button>
  );
}
