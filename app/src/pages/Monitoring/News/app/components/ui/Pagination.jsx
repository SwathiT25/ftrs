import { ChevronLeft, ChevronRight } from 'lucide-react'

const btn = { background: 'var(--surface)', border: '1px solid var(--border-soft)', color: 'var(--text-primary)' }

export function Pagination({ page, pages, onPage }) {
  if (pages <= 1) return null
  return (
    <nav className="flex items-center justify-center gap-3 mt-4 text-[13px]" aria-label="Pages">
      <button type="button" disabled={page <= 1} onClick={() => onPage(page - 1)} className="px-3 py-1.5 rounded-lg flex items-center gap-1 disabled:opacity-40" style={btn}><ChevronLeft size={15} />Previous</button>
      <span style={{ color: 'var(--text-secondary)' }}>Page <strong className="font-mono-data">{page.toLocaleString()}</strong> of <span className="font-mono-data">{pages.toLocaleString()}</span></span>
      <button type="button" disabled={page >= pages} onClick={() => onPage(page + 1)} className="px-3 py-1.5 rounded-lg flex items-center gap-1 disabled:opacity-40" style={btn}>Next<ChevronRight size={15} /></button>
    </nav>
  )
}
