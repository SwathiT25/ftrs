import { NavLink, useLocation } from '../nav'
import {
  LayoutDashboard, ShieldAlert, Globe2, Newspaper, Swords,
  LayoutGrid, ListChecks, ScrollText, BarChart3, Gauge, CalendarDays, FileSearch, Globe,
} from 'lucide-react'
import { StatusDot } from './Status'

const SOURCES = [
  { key: 'satp', name: 'SATP', integrated: true, Icon: ShieldAlert },
  { key: 'gdelt', name: 'GDELT', integrated: true, Icon: Globe2 },
  { key: 'website-scraper', name: 'Trusted Source', integrated: true, Icon: Newspaper },
]

const SUB_PAGES = [
  { path: '', label: 'Overview', Icon: LayoutGrid },
  { path: '/pipelines', label: 'Pipelines', Icon: ListChecks },
  { path: '/logs', label: 'Logs', Icon: ScrollText },
  { path: '/statistics', label: 'Statistics', Icon: BarChart3 },
]

const SOURCE_PAGES = [
  { path: '/today', label: 'Today', Icon: Gauge },
  { path: '/runs', label: 'Runs by day', Icon: CalendarDays },
  { path: '/content', label: 'Content', Icon: FileSearch },
  { path: '/pipelines', label: 'Pipelines', Icon: ListChecks },
  { path: '/statistics', label: 'Trends', Icon: BarChart3 },
]

const TRUSTED_PAGES = [
  { path: '/today', label: 'Today', Icon: Gauge },
  { path: '/runs', label: 'Runs by day', Icon: CalendarDays },
  { path: '/content', label: 'Content', Icon: FileSearch },
  { path: '/sources', label: 'Sources', Icon: Globe },
]

export function Sidebar({ sourceStatuses = {}, overallHealthy = true }) {
  const location = useLocation()

  return (
    <aside
      className="w-[240px] shrink-0 h-full min-h-0 flex flex-col"
      style={{ background: 'var(--bg-elevated)', borderRight: '1px solid var(--border-soft)' }}
    >
      <div className="px-4 py-3.5" style={{ borderBottom: '1px solid var(--border-soft)' }}>
        <div className="newsmon-label">NEWS MONITORING</div>
        <div className="text-[11.5px] mt-0.5" style={{ color: 'var(--text-muted)' }}>Ingestion pipeline health</div>
      </div>

      <nav className="flex-1 overflow-y-auto py-3 px-3">
        <NavLink
          to="/"
          end
          className="flex items-center gap-2.5 px-3 py-2.5 rounded-xl text-[13.5px] font-medium mb-4 transition-colors hover:bg-[var(--surface-hover)]"
          style={({ isActive }) => ({
            background: isActive ? 'var(--accent-soft)' : 'transparent',
            color: isActive ? 'var(--accent)' : 'var(--text-primary)',
          })}
        >
          <LayoutDashboard size={16.5} strokeWidth={2.1} />
          Dashboard
        </NavLink>

        <div className="mb-2 px-3 text-[10.5px] font-semibold tracking-[0.08em] uppercase" style={{ color: 'var(--text-muted)' }}>
          Sources
        </div>

        {SOURCES.map((src) => {
          const isSourceActive = location.pathname.startsWith(`/${src.key}`)
          const status = sourceStatuses[src.key]
          const Icon = src.Icon
          return (
            <div key={src.key} className="mb-0.5">
              <NavLink
                to={`/${src.key}`}
                className="flex items-center justify-between gap-2 px-3 py-2.5 rounded-xl text-[13.5px] font-medium transition-colors hover:bg-[var(--surface-hover)]"
                style={{
                  background: isSourceActive ? 'var(--surface)' : 'transparent',
                  color: src.integrated ? 'var(--text-primary)' : 'var(--text-muted)',
                }}
              >
                <span className="flex items-center gap-2.5">
                  <Icon size={16} strokeWidth={2} style={{ color: src.integrated ? 'var(--text-secondary)' : 'var(--text-muted)' }} />
                  {src.name}
                </span>
                {src.integrated
                  ? status && <StatusDot status={status} />
                  : <span className="text-[10px] px-1.5 py-0.5 rounded" style={{ background: 'var(--border-soft)', color: 'var(--text-muted)' }}>soon</span>}
              </NavLink>
              {isSourceActive && src.integrated && (
                <div className="ml-4 mt-0.5 mb-1.5 flex flex-col gap-0.5 pl-3" style={{ borderLeft: '1px solid var(--border-soft)' }}>
                  {(src.key === 'website-scraper' ? TRUSTED_PAGES : SOURCE_PAGES).map((sp) => {
                    const SubIcon = sp.Icon
                    return (
                      <NavLink
                        key={sp.path}
                        to={`/${src.key}${sp.path}`}
                        end={sp.path === ''}
                        className="flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-[12.5px] transition-colors hover:bg-[var(--surface-hover)]"
                        style={({ isActive }) => ({
                          color: isActive ? 'var(--accent)' : 'var(--text-secondary)',
                          background: isActive ? 'var(--accent-soft)' : 'transparent',
                        })}
                      >
                        <SubIcon size={13.5} strokeWidth={2} />
                        {sp.label}
                      </NavLink>
                    )
                  })}
                </div>
              )}
            </div>
          )
        })}
      </nav>

      <div
        className="mx-3 mb-3 px-3.5 py-3 rounded-xl flex items-center gap-2.5"
        style={{ background: 'var(--surface)', border: '1px solid var(--border-soft)' }}
      >
        <div className="w-1.5 h-1.5 rounded-full shrink-0" style={{ background: overallHealthy ? 'var(--status-healthy)' : 'var(--status-warning)', boxShadow: `0 0 0 3px ${overallHealthy ? 'var(--status-healthy-bg)' : 'var(--status-warning-bg)'}` }} />
        <div className="text-[11.5px] leading-snug" style={{ color: 'var(--text-secondary)' }}>
          {overallHealthy ? 'All sources reporting' : 'Some sources need attention'}
        </div>
      </div>
    </aside>
  )
}
