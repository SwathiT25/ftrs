import { Search, X } from 'lucide-react'

export function SearchInput({ value, onChange, placeholder, label, className = '', onSubmit }) {
  return (
    <div className={`relative ${className}`}>
      <Search size={15} className="absolute left-3 top-1/2 -translate-y-1/2" style={{ color: 'var(--text-muted)' }} aria-hidden />
      <input type="search" aria-label={label || placeholder} value={value} placeholder={placeholder} onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => { if (e.key === 'Enter' && onSubmit) onSubmit() }}
        className="w-full rounded-lg pl-9 pr-8 py-2 text-[13px] outline-none focus:ring-1"
        style={{ background: 'var(--surface)', border: '1px solid var(--border)', color: 'var(--text-primary)' }} />
      {value && (
        <button type="button" aria-label="Clear" onClick={() => onChange('')} className="absolute right-2 top-1/2 -translate-y-1/2 p-1 rounded" style={{ color: 'var(--text-muted)' }}><X size={14} /></button>
      )}
    </div>
  )
}
