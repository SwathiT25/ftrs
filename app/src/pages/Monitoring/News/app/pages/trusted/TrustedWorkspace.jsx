import { Outlet } from 'react-router-dom'
import { NavLink } from '../../nav'
import { api } from '../../api'
import { useApi } from '../../useApi'
import { StateChip } from '../../components/new/Chips'
import { RelativeTime, formatIST } from '../../components/RelativeTime'

const TABS = [['today', 'Today'], ['runs', 'Runs by day'], ['content', 'Content'], ['sources', 'Sources']]

/** The one place for Trusted Source: how it is doing now, every run by day, the content it collected, and the websites it reads. */
export default function TrustedWorkspace() {
  const { data } = useApi(() => api.today(), [], { pollMs: 30000 })
  const card = data?.cards?.find((c) => c.source === 'trusted')
  // The overall state comes from the scraper's own API, which can be unreachable while a crawl is clearly running.
  const state = card?.last_run?.result === 'RUNNING' ? 'RUNNING' : card?.state
  return (
    <div>
      <div className="flex items-center gap-x-4 gap-y-2 flex-wrap mb-4">
        <h1 className="text-[22px] font-semibold tracking-tight">Trusted Source</h1>
        {state && <StateChip state={state} />}
        {card?.next_run_at && state !== 'RUNNING' && (
          <span className="text-[13px]" style={{ color: 'var(--text-secondary)' }} title={formatIST(card.next_run_at)}>Next run <RelativeTime iso={card.next_run_at} /> · {formatIST(card.next_run_at)}</span>
        )}
        {data && <span className="text-[12px] ml-auto" style={{ color: 'var(--text-muted)' }}>Updated <RelativeTime iso={data.generated_at} /> · all times in IST</span>}
      </div>
      <nav className="flex gap-1 mb-6" aria-label="Trusted Source" style={{ borderBottom: '1px solid var(--border-soft)' }}>
        {TABS.map(([to, label]) => (
          <NavLink key={to} to={`/website-scraper/${to}`} className="px-4 py-2.5 text-[13.5px] font-medium -mb-px"
            style={({ isActive }) => ({ color: isActive ? 'var(--accent)' : 'var(--text-secondary)', borderBottom: `2px solid ${isActive ? 'var(--accent)' : 'transparent'}` })}>
            {label}
          </NavLink>
        ))}
      </nav>
      <Outlet context={{ card, state }} />
    </div>
  )
}
