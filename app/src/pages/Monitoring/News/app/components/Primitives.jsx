export function PageHeader({ title, subtitle, right }) {
  return (
    <div className="flex items-start justify-between mb-6 gap-4">
      <div>
        <h1 className="text-[22px] font-semibold tracking-tight">{title}</h1>
        {subtitle && (
          <p className="mt-1.5 text-[13.5px] max-w-2xl" style={{ color: 'var(--text-secondary)' }}>
            {subtitle}
          </p>
        )}
      </div>
      {right}
    </div>
  )
}

export function Card({ children, className = '', style = {} }) {
  return (
    <div
      className={`rounded-2xl p-5 ${className}`}
      style={{ background: 'var(--surface)', border: '1px solid var(--border-soft)', boxShadow: 'var(--shadow-card)', ...style }}
    >
      {children}
    </div>
  )
}

export function MetricTile({ label, value, sub, accent }) {
  return (
    <div
      className="rounded-xl p-4"
      style={{ background: 'var(--surface)', border: '1px solid var(--border-soft)' }}
    >
      <div className="text-[12px] mb-1.5" style={{ color: 'var(--text-secondary)' }}>{label}</div>
      <div className="text-[26px] font-semibold font-mono-data leading-none" style={{ color: accent || 'var(--text-primary)' }}>
        {value}
      </div>
      {sub && <div className="text-[12px] mt-1.5" style={{ color: 'var(--text-muted)' }}>{sub}</div>}
    </div>
  )
}

export function EmptyState({ title, message }) {
  return (
    <div
      className="rounded-xl p-10 text-center"
      style={{ background: 'var(--surface)', border: '1px dashed var(--border)' }}
    >
      <div className="text-[14.5px] font-medium mb-1.5">{title}</div>
      <div className="text-[13px] max-w-md mx-auto" style={{ color: 'var(--text-secondary)' }}>{message}</div>
    </div>
  )
}

export function Loading() {
  return (
    <div className="flex items-center gap-2.5 py-16 justify-center" style={{ color: 'var(--text-muted)' }}>
      <div
        className="w-4 h-4 rounded-full border-2 animate-spin"
        style={{ borderColor: 'var(--border)', borderTopColor: 'var(--accent)' }}
      />
      <span className="text-[13px]">Loading…</span>
    </div>
  )
}

export function ErrorState({ message }) {
  return (
    <div
      className="rounded-xl p-6 text-[13.5px]"
      style={{ background: 'var(--status-critical-bg)', border: '1px solid var(--status-critical)', color: 'var(--text-primary)' }}
    >
      Couldn't load this page — {message || 'the monitoring service may be unreachable.'}
    </div>
  )
}
