/** A row of mutually exclusive choices, shown as pressed/unpressed buttons. options = [[value, label], ...] */
export function FilterChips({ value, set, options, label }) {
  return (
    <div className="flex items-center gap-2 flex-wrap" role="group" aria-label={label}>
      {options.map(([k, text]) => (
        <button key={String(k) || 'all'} type="button" onClick={() => set(k)} aria-pressed={value === k} className="px-3 py-1.5 rounded-lg text-[12.5px] font-medium"
          style={{ background: value === k ? 'var(--accent-soft)' : 'var(--surface)', color: value === k ? 'var(--accent)' : 'var(--text-secondary)', border: '1px solid var(--border-soft)' }}>{text}</button>
      ))}
    </div>
  )
}
