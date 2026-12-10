import { useState } from 'react'
import { useParams } from 'react-router-dom'
import { Link } from '../../nav'
import { Check, Copy } from 'lucide-react'
import { api } from '../../api'
import { useApi } from '../../useApi'
import { Card, ErrorState, Loading } from '../../components/Primitives'
import { ResultChip } from '../../components/new/Chips'
import { Stepper } from '../../components/new/Stepper'
import { StackBar } from '../../components/StackBar'
import { TsRunSites } from '../../components/TsRunSites'
import { RunGantt } from '../../components/charts/RunGantt'
import { GdeltRunSteps } from '../../components/GdeltRunSteps'
import { formatDateTime } from '../../components/RelativeTime'
import { FAILURE_TYPES, SEVERITY, SOURCES, duration } from '../../plain'

export default function RunTracker() {
  const { source, runId } = useParams()
  return <RunTrackerView source={source} runId={runId} />
}

const defaultBack = () => ({ to: '/runs', label: '← All runs' })
const defaultRunLink = (src, id) => `/runs/${src}/${id}`

/**
 * One run, explained. Used by the Run Tracker page and by the Trusted Source workspace.
 * backTo(run) -> { to, label } and runLink(source, id) let the caller keep navigation inside its own screens.
 */
export function RunTrackerView({ source, runId, backTo = defaultBack, runLink = defaultRunLink, children }) {
  const { data, loading, error } = useApi(() => api.run(source, runId), [source, runId], { pollMs: 20000 })
  const [more, setMore] = useState(false)
  const [copied, setCopied] = useState(false)
  if (loading && !data) return <Loading />
  if (error && !data) return <ErrorState message={error.message} />
  const { run, stages, where_stopped: where, compare, items, issue_ids: linked } = data
  const copy = async () => { try { await navigator.clipboard.writeText(window.location.href); setCopied(true); setTimeout(() => setCopied(false), 1500) } catch { /* ignore */ } }
  return (
    <div>
      <Link to={backTo(run).to} className="text-[12.5px]" style={{ color: 'var(--text-muted)' }}>{backTo(run).label}</Link>
      <div className="flex items-center gap-4 flex-wrap mt-2 mb-1">
        <h1 className="text-[22px] font-semibold tracking-tight">{SOURCES[run.source]} · {run.pipeline_label}</h1>
        <ResultChip result={run.result} label={run.result_label} />
        <button onClick={copy} className="ml-auto text-[12.5px] flex items-center gap-1.5 px-3 py-1.5 rounded-lg" style={{ background: 'var(--surface)', border: '1px solid var(--border-soft)', color: 'var(--text-secondary)' }}>
          {copied ? <Check size={14} /> : <Copy size={14} />}{copied ? 'Link copied' : 'Copy link'}
        </button>
      </div>
      <div className="text-[13px] flex flex-wrap gap-x-6 gap-y-1 mb-5" style={{ color: 'var(--text-secondary)' }}>
        <span>Started {formatDateTime(run.started_at)}</span>
        <span>{run.finished_at ? `Finished ${formatDateTime(run.finished_at)}` : 'Still running'}</span>
        <span>Took {duration(run.duration_seconds)}</span>
        {run.trigger && <span>Started by: {run.trigger}</span>}
      </div>

      {where && (
        <div className="rounded-xl px-5 py-4 mb-5" style={{ background: 'var(--status-critical-bg)', border: '1px solid var(--status-critical)44' }}>
          <div className="text-[14px] font-semibold">Where did it stop? At “{where.label}”.</div>
          {where.reason && <div className="text-[13.5px] mt-1">{where.reason}</div>}
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-[1.2fr_1fr]">
        <Card>
          <h2 className="text-[15px] font-semibold mb-4">What happened, step by step</h2>
          <Stepper stages={stages} />
        </Card>
        <div className="flex flex-col gap-5">
          {run.breakdown && <Card><h2 className="text-[15px] font-semibold mb-3">The result in numbers</h2><StackBar data={run.breakdown} hide={run.source === 'gdelt' ? ['failed'] : []} /></Card>}
          {compare && (
            <Card>
              <h2 className="text-[15px] font-semibold mb-2">Compared with the run before</h2>
              <div className="text-[13.5px] flex flex-col gap-1.5" style={{ color: 'var(--text-secondary)' }}>
                <div>Before: <Link to={runLink(compare.source, compare.id)} className="underline" style={{ color: 'var(--accent)' }}>{compare.result_label}</Link>, started {formatDateTime(compare.started_at)}</div>
                {run.source !== 'gdelt' && compare.failed_delta != null && <div>{compare.failed_delta === 0 ? 'Same number of failures.' : `${Math.abs(compare.failed_delta).toLocaleString()} ${compare.failed_delta > 0 ? 'more' : 'fewer'} failures.`}</div>}
                {compare.duration_delta_seconds != null && Math.abs(compare.duration_delta_seconds) >= 60 && <div>{duration(Math.abs(compare.duration_delta_seconds))} {compare.duration_delta_seconds > 0 ? 'slower' : 'faster'}.</div>}
              </div>
            </Card>
          )}
          {linked.length > 0 && <RelatedIssues ids={linked} />}
          {run.source !== 'gdelt' && items.failure_types && Object.keys(items.failure_types).length > 0 && (
            <Card>
              <h2 className="text-[15px] font-semibold mb-3">Why links failed</h2>
              {Object.entries(items.failure_types).sort((a, b) => b[1] - a[1]).map(([k, v]) => (
                <div key={k} className="flex justify-between text-[13px] py-1"><span>{FAILURE_TYPES[k] || k}</span><span className="font-mono-data">{v.toLocaleString()}</span></div>
              ))}
            </Card>
          )}
          {items.messages?.length > 0 && (
            <Card>
              <h2 className="text-[15px] font-semibold mb-3">Warnings in this run</h2>
              {items.messages.map((m, i) => <div key={i} className="text-[13px] py-1">{m.text}</div>)}
            </Card>
          )}
        </div>
      </div>

      {run.source === 'trusted' && run.pipeline !== 'trusted_articles' && <section className="mt-7"><h2 className="text-[16px] font-semibold mb-3">Websites in this run</h2><Card><TsRunSites runId={run.id} /></Card></section>}

      {children}

      {(run.source === 'trusted' || run.source === 'gdelt') && (
        <section className="mt-6">
          <button onClick={() => setMore((v) => !v)} aria-expanded={more} className="text-[13px] underline" style={{ color: 'var(--accent)' }}>{more ? 'Hide' : 'Show'} more detail</button>
          {more && <div className="mt-3">{run.source === 'trusted' && run.pipeline !== 'trusted_articles' ? <RunGantt runId={run.id} /> : <Card><GdeltRunSteps runId={run.id} scope={run.source === 'trusted' ? 'trusted' : 'gdelt'} /></Card>}</div>}
        </section>
      )}
    </div>
  )
}

function RelatedIssues({ ids }) {
  const { data } = useApi(() => api.issues('all'), [])
  const list = (data?.issues || []).filter((i) => ids.includes(i.id))
  if (!list.length) return null
  return (
    <Card>
      <h2 className="text-[15px] font-semibold mb-2">Problems this run belongs to</h2>
      {/* Not links: the Problems screens (/issues) are not part of News Monitoring here. */}
      {list.map((i) => <div key={i.id} className="text-[13.5px] py-1" style={{ color: SEVERITY[i.severity]?.color }}>{i.title}</div>)}
    </Card>
  )
}
