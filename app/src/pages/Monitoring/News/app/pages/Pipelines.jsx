import { useParams } from 'react-router-dom'
import { Link } from '../nav'
import { useApi } from '../useApi'
import { useSourceKey } from '../useSourceKey'
import { SOURCE_CONFIG } from '../sourceConfig'
import { PageHeader, Loading, ErrorState, Card } from '../components/Primitives'
import { StatusBadge, statusMeta } from '../components/Status'
import { RelativeTime } from '../components/RelativeTime'
import { UptimeStrip, UptimeLabel } from '../components/UptimeStrip'

export default function Pipelines() {
  const sourceKey = useSourceKey()
  const cfg = SOURCE_CONFIG[sourceKey]
  const { data, loading, error } = useApi(() => cfg.pipelines(), [sourceKey], { pollMs: 30000 })

  if (loading) return <Loading />
  if (error) return <ErrorState message={error.message} />

  return (
    <div>
      <PageHeader
        title={`${cfg.name} Pipelines`}
        subtitle="Health and recent success rate for every tracked pipeline. Bars: green = Success, orange = Partial (finished with warnings), red = Failed, grey/blank = no run recorded yet (fewer than 30 runs). Hover a bar for its time. Click a row for full run history and error detail."
      />

      {data.error && (
        <Card className="mb-4">
          <div className="text-[13px] font-medium" style={{ color: 'var(--status-warning)' }}>Live pipeline data unavailable</div>
          <div className="text-[12.5px] mt-1" style={{ color: 'var(--text-secondary)' }}>{data.error}</div>
        </Card>
      )}

      <div className="flex flex-col gap-2">
        {(data.pipelines || []).map((p) => (
          <Link key={p.key} to={`/${sourceKey}/pipelines/${p.key}`}>
            <Card
              className="!py-3.5 transition-colors hover:brightness-110"
              style={{ borderLeft: `3px solid ${statusMeta(p.status.status).color}` }}
            >
              <div className="flex items-center justify-between gap-4 mb-2.5">
                <div className="flex items-center gap-3 min-w-0">
                  <div className="text-[13.5px] font-medium">{p.label}</div>
                  <StatusBadge status={p.status.status} />
                </div>
                {p.total_runs > 0 && (
                  <div className="flex items-center gap-4 shrink-0">
                    <UptimeLabel percent={p.status.uptime_percent} />
                    {p.status.clean_percent != null && p.status.clean_percent < p.status.uptime_percent && (
                      <span className="text-[11px] font-mono-data" style={{ color: 'var(--text-muted)' }} title="Uptime counts Success and Partial runs as up. Fully clean = Success only.">{p.status.clean_percent}% fully clean</span>
                    )}
                    <span className="text-[12px] font-mono-data" style={{ color: 'var(--text-secondary)' }}>
                      {p.status.last_activity ? <RelativeTime iso={p.status.last_activity} /> : ''}
                    </span>
                  </div>
                )}
              </div>
              {p.total_runs > 0 && p.status.reason && (
                <div className="text-[12px] mb-2" style={{ color: 'var(--text-secondary)' }} title="Why this status">
                  <span style={{ color: 'var(--text-muted)' }}>Why this status: </span>{p.status.reason}
                </div>
              )}
              {p.total_runs > 0 ? (
                <>
                  <UptimeStrip bars={p.status.run_strip} height={20} />
                  {hasWarnings(p.status.run_strip) && (
                    <div className="text-[11.5px] mt-1.5" style={{ color: 'var(--status-warning)' }}>
                      Some recent runs completed with data-quality warnings — see Logs for detail.
                    </div>
                  )}
                  <div className="text-[11px] font-mono-data mt-1.5" style={{ color: 'var(--text-muted)' }}>
                    {p.total_runs} run{p.total_runs === 1 ? '' : 's'} found in the log files
                    {p.avg_duration_seconds != null && <> · average run time {formatDuration(p.avg_duration_seconds)}</>}
                  </div>
                </>
              ) : (
                <div className="text-[12.5px] italic" style={{ color: 'var(--text-muted)' }}>
                  {p.total_runs == null ? 'Historical run count unavailable; showing the latest status returned by the API.' : 'No runs recorded for this pipeline.'}
                </div>
              )}
            </Card>
          </Link>
        ))}
      </div>
    </div>
  )
}

function hasWarnings(bars) {
  if (!bars) return false
  return bars.some((b) => b.status === 'WARNING')
}

function formatDuration(seconds) {
  if (seconds < 60) return `${seconds.toFixed(1)}s`
  const min = Math.floor(seconds / 60)
  const sec = Math.round(seconds % 60)
  return `${min}m ${sec}s`
}
