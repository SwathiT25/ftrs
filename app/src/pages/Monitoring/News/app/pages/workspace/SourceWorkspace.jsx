import { Outlet } from 'react-router-dom'
import { NavLink } from '../../nav'
import { api } from '../../api'
import { useApi } from '../../useApi'
import { StateChip } from '../../components/new/Chips'
import { RelativeTime, formatIST } from '../../components/RelativeTime'
import { SourceKeyContext } from '../../useSourceKey'

export const WORKSPACES = {
  gdelt: { name: 'GDELT', tabs: [['today', 'Today'], ['runs', 'Runs by day'], ['content', 'Content'], ['pipelines', 'Pipelines'], ['statistics', 'Trends']] },
  satp: { name: 'SATP', tabs: [['today', 'Today'], ['runs', 'Runs by day'], ['content', 'Content'], ['pipelines', 'Pipelines'], ['statistics', 'Trends']] },
}

/** The one place for a source: how it is doing now, every run by day, the content it collected, its pipelines and its trends. Same layout for GDELT and SATP as for Trusted Source. */
export default function SourceWorkspace({ sourceKey }) {
  const cfg = WORKSPACES[sourceKey]
  const { data } = useApi(() => api.today(), [], { pollMs: 30000 })
  const card = data?.cards?.find((c) => c.source === sourceKey)
  const state = card?.last_run?.result === 'RUNNING' ? 'RUNNING' : card?.state
  return (
    <SourceKeyContext.Provider value={sourceKey}>
      <div>
        <div className="flex items-center gap-x-4 gap-y-2 flex-wrap mb-4">
          <h1 className="text-[22px] font-semibold tracking-tight">{cfg.name}</h1>
          {state && <StateChip state={state} />}
          {card?.next_run_at && state !== 'RUNNING' && (
            <span className="text-[13px]" style={{ color: 'var(--text-secondary)' }} title={formatIST(card.next_run_at)}>Next run <RelativeTime iso={card.next_run_at} /> · {formatIST(card.next_run_at)}</span>
          )}
          {data && <span className="text-[12px] ml-auto" style={{ color: 'var(--text-muted)' }}>Updated <RelativeTime iso={data.generated_at} /> · all times in IST</span>}
        </div>
        <nav className="flex gap-1 mb-6 overflow-x-auto" aria-label={cfg.name} style={{ borderBottom: '1px solid var(--border-soft)' }}>
          {cfg.tabs.map(([to, label]) => (
            <NavLink key={to} to={`/${sourceKey}/${to}`} className="px-4 py-2.5 text-[13.5px] font-medium -mb-px whitespace-nowrap"
              style={({ isActive }) => ({ color: isActive ? 'var(--accent)' : 'var(--text-secondary)', borderBottom: `2px solid ${isActive ? 'var(--accent)' : 'transparent'}` })}>
              {label}
            </NavLink>
          ))}
        </nav>
        <Outlet context={{ card, state, sourceKey }} />
      </div>
    </SourceKeyContext.Provider>
  )
}
