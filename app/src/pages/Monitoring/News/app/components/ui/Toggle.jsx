/** An on/off switch. Give it a label so screen readers can say what it switches. */
export function Toggle({ on, onChange, disabled, label }) {
  return (
    <button
      type="button" role="switch" aria-checked={on} aria-label={label} disabled={disabled} onClick={() => onChange(!on)}
      className="relative w-10 h-[22px] rounded-full transition-colors disabled:opacity-60 shrink-0"
      style={{ background: on ? 'var(--accent)' : 'var(--border)' }}
    >
      <span className="absolute top-[3px] w-4 h-4 rounded-full bg-white transition-all" style={{ left: on ? 21 : 3 }} />
    </button>
  )
}
