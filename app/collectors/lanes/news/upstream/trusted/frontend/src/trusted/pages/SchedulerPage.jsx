import React, { useEffect, useState } from 'react'
import { useApiResource } from '../hooks/useApiResource'
import { tsApi } from '../api/tsClient'
import { fmtDate } from '../utils/formatters'
import SectionHeader from '../components/SectionHeader'
import StatusChip from '../components/StatusChip'
import RunsTable from '../components/RunsTable'
import ConfirmDialog from '../components/ConfirmDialog'
import SourceSelector from '../components/SourceSelector'
import Toast from '../components/Toast'
import Modal from '../../components/ui/Modal'
import Toggle from '../../components/ui/Toggle'

const EMPTY_FORM = {
  frequency: 'every_8_hours',
  interval_hours: 8,
  schedule_time_hour: 6,
  schedule_time_minute: 0,
  schedule_time_weekday: 0,
  schedule_time_day: 1,
  mode: 'keyword',
  keyword_ids: [],
  source_ids: [],
  incremental: true,
  engine: 'fast',
  match_type: 'phrase',
  case_sensitive: false,
  exact_match: false,
  ignore_robots: false,
  active: true,
}

const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']


export default function SchedulerPage() {
  const schedules = useApiResource(() => tsApi.listSchedules(), [])
  const keywords = useApiResource(() => tsApi.listKeywords(), [])
  const sources = useApiResource(() => tsApi.listSources(), [])

  const [formOpen, setFormOpen] = useState(false)
  const [editingId, setEditingId] = useState(null)
  const [form, setForm] = useState(EMPTY_FORM)
  const [keywordAll, setKeywordAll] = useState(true)
  const [sourceOverride, setSourceOverride] = useState(false)
  const [sourceAll, setSourceAll] = useState(true)
  const [submitting, setSubmitting] = useState(false)
  const [formError, setFormError] = useState(null)
  const [preview, setPreview] = useState(null)
  const [previewLoading, setPreviewLoading] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState(null)
  const [deleting, setDeleting] = useState(false)
  const [runsFor, setRunsFor] = useState(null)
  const [toast, setToast] = useState(null)
  const [runningNowId, setRunningNowId] = useState(null)

  const scheduleRuns = useApiResource(
    () => (runsFor ? tsApi.scheduleRuns(runsFor.id) : Promise.resolve([])),
    [runsFor && runsFor.id]
  )
  const scheduleRunsHasRunning = (scheduleRuns.data || []).some((r) => r.status === 'RUNNING')
  useEffect(() => {
    if (!runsFor || !scheduleRunsHasRunning) return
    const id = setInterval(scheduleRuns.refetch, 4000)
    return () => clearInterval(id)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runsFor, scheduleRunsHasRunning])

  // Most recent run per schedule, fetched once for the whole table (not one
  // request per row) -- lets the Scheduler page show live "N/61 sites done"
  // progress and last-run status inline, instead of requiring a trip to the
  // Pipelines page to see whether a fired schedule is still running.
  const recentRuns = useApiResource(() => tsApi.listRuns({ trigger: 'schedule', limit: 100 }), [])
  // schedule_id on a PipelineRun is NOT a real foreign key (schedules stay
  // hard-deletable without losing run history) -- and SearchSchedule.id is
  // a plain SQLite integer primary key with no AUTOINCREMENT, so a deleted
  // schedule's id can be reused by a brand-new one. Without the
  // created_at check below, a fresh schedule could show an old, unrelated
  // schedule's failed/aborted run before it had ever fired itself
  // (confirmed live 2026-08-25). The backend also disassociates old runs
  // on delete now (routers/trusted_sources.py) -- this is belt-and-suspenders
  // for any run that slipped through before that fix existed.
  const scheduleById = {}
  for (const s of (Array.isArray(schedules.data) ? schedules.data : [])) scheduleById[s.id] = s
  const latestRunBySchedule = {}
  for (const r of recentRuns.data?.items || []) {
    if (!r.schedule_id) continue
    const owningSchedule = scheduleById[r.schedule_id]
    if (owningSchedule && new Date(r.started_at) < new Date(owningSchedule.created_at)) continue
    const existing = latestRunBySchedule[r.schedule_id]
    if (!existing || new Date(r.started_at) > new Date(existing.started_at)) {
      latestRunBySchedule[r.schedule_id] = r
    }
  }
  const anyScheduleRunRunning = Object.values(latestRunBySchedule).some((r) => r.status === 'RUNNING')
  useEffect(() => {
    // Always poll while this page is mounted, not just once something is
    // already known to be RUNNING -- gating the interval on
    // anyScheduleRunRunning meant a newly-fired run could never be
    // *discovered* in the first place (nothing was polling to notice it
    // had started), so "Run Now" never visibly updated anything until a
    // manual page reload (confirmed live 2026-08-25). Poll faster while
    // something's active, slower otherwise, but never stop entirely.
    const id = setInterval(recentRuns.refetch, anyScheduleRunRunning ? 4000 : 8000)
    return () => clearInterval(id)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [anyScheduleRunRunning])

  const list = Array.isArray(schedules.data) ? schedules.data : []
  const keywordItems = keywords.data?.keywords || []
  const keywordGroups = keywords.data?.groups || {}
  const sourceItems = sources.data?.urls || []
  const sourceGroups = sources.data?.groups || {}

  const notify = (message, isError) => {
    setToast({ message, isError })
    setTimeout(() => setToast(null), 6000)
  }

  const openAdd = () => {
    setEditingId(null)
    setForm(EMPTY_FORM)
    setKeywordAll(true)
    setSourceOverride(false)
    setSourceAll(true)
    setFormError(null)
    setPreview(null)
    setFormOpen(true)
  }

  const openEdit = (s) => {
    setEditingId(s.id)
    const cfg = s.config || {}
    setForm({ ...EMPTY_FORM, ...cfg, active: s.active })
    const ids = cfg.keyword_ids || []
    setKeywordAll(ids.length === 0)
    const srcIds = cfg.source_ids || []
    setSourceOverride(srcIds.length > 0)
    setSourceAll(srcIds.length === 0)
    setFormError(null)
    setPreview(null)
    setFormOpen(true)
  }

  const runPreview = async () => {
    setPreviewLoading(true)
    try {
      const ids = keywordAll ? [] : form.keyword_ids
      const srcIds = (form.mode === 'full_dump' || sourceOverride) && !sourceAll ? form.source_ids : []
      const result = await tsApi.previewSchedule(ids, srcIds, form.mode)
      setPreview(result)
    } catch (err) {
      notify(err.message || 'Preview failed.', true)
    } finally {
      setPreviewLoading(false)
    }
  }

  const submitForm = async () => {
    setSubmitting(true)
    setFormError(null)
    try {
      const payload = {
        ...form,
        keyword_ids: keywordAll ? [] : form.keyword_ids,
        source_ids: (form.mode === 'full_dump' || sourceOverride) && !sourceAll ? form.source_ids : [],
      }
      if (editingId) {
        await tsApi.updateSchedule(editingId, payload)
        notify('Schedule updated.')
      } else {
        await tsApi.createSchedule(payload)
        notify('Schedule created.')
      }
      setFormOpen(false)
      schedules.refetch()
    } catch (err) {
      setFormError(err.message || 'Failed to save schedule.')
    } finally {
      setSubmitting(false)
    }
  }

  const toggleActive = async (s) => {
    try {
      await tsApi.toggleSchedule(s.id)
      schedules.refetch()
    } catch (err) {
      notify(err.message || 'Failed to toggle schedule.', true)
    }
  }

  const runNow = async (s) => {
    setRunningNowId(s.id)
    try {
      const res = await tsApi.runScheduleNow(s.id)
      const n = res.search_ids?.length || 0
      notify(n > 0
        ? `Queued ${n} crawl job(s) -- check the Pipelines page to watch progress.`
        : 'No crawl jobs were queued (nothing resolved to an enabled source -- check keywords/sources are enabled).', n === 0)
      // The queue worker picks up the new SearchQuery within ~2s, and its
      // PipelineRun row (the thing that actually drives the status chip
      // below) is only created once process_search_query() really starts
      // -- a moment after that, not instantly. Without an explicit
      // refetch here, this page had no other way to ever discover a
      // newly-fired run existed (see the polling useEffect above), so
      // "Run Now" visibly did nothing until a manual reload.
      recentRuns.refetch()
      setTimeout(recentRuns.refetch, 3000)
      setTimeout(recentRuns.refetch, 8000)
    } catch (err) {
      notify(err.message || 'Failed to run schedule now.', true)
    } finally {
      setRunningNowId(null)
    }
  }

  const confirmDelete = async () => {
    setDeleting(true)
    try {
      await tsApi.deleteSchedule(deleteTarget.id)
      notify('Schedule deleted.')
      setDeleteTarget(null)
      schedules.refetch()
    } catch (err) {
      notify(err.message || 'Failed to delete schedule.', true)
    } finally {
      setDeleting(false)
    }
  }

  return (
    <section className="view-section active">
      <Toast toast={toast} onClose={() => setToast(null)} />
      <div className="content-card">
        <SectionHeader
          title="Crawl Scheduler"
          subtitle={`${list.length} schedule(s) configured`}
          actions={
            <>
              <button className="btn btn-sm btn-outline" onClick={schedules.refetch} disabled={schedules.loading}>
                <i className={`fa-solid fa-arrows-rotate ${schedules.loading ? 'fa-spin' : ''}`}></i> Refresh
              </button>
              <button className="btn btn-sm btn-primary" onClick={openAdd}>
                <i className="fa-solid fa-plus"></i> New Schedule
              </button>
            </>
          }
        />

        <div className="card-body p-0 scroll-table-container">
          <table className="data-table">
            <thead>
              <tr>
                <th>Frequency</th><th>Time</th><th>Mode</th><th>Keywords</th><th>Sources</th><th>Incremental</th><th>Engine</th><th>Next Run</th><th>Last Run</th><th>Status / Progress</th><th>Active</th><th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {schedules.loading && (
                <tr><td colSpan={12} className="text-center py-5 text-muted"><i className="fa-solid fa-spinner fa-spin"></i> Loading schedules...</td></tr>
              )}
              {schedules.error && (
                <tr><td colSpan={12} className="text-center py-5 text-muted">Failed to load schedules.</td></tr>
              )}
              {!schedules.loading && list.length === 0 && (
                <tr><td colSpan={12} className="text-center py-5 text-muted">No schedules yet. Create one to automate keyword crawls.</td></tr>
              )}
              {list.map((s) => {
                const cfg = s.config || {}
                const kwCount = (cfg.keyword_ids || []).length
                const srcCount = (cfg.source_ids || []).length
                const isFullDump = cfg.mode === 'full_dump'
                const latestRun = latestRunBySchedule[s.id]
                return (
                  <tr key={s.id}>
                    <td>{s.frequency === 'every_8_hours' || s.frequency === 'interval_8h' ? `Every ${cfg.interval_hours || 8} hours` : <span style={{ textTransform: 'capitalize' }}>{s.frequency}</span>}</td>
                    <td>{s.frequency === 'every_8_hours' || s.frequency === 'interval_8h' ? `Dynamic (+${cfg.interval_hours || 8}h Asia/Kolkata)` : `${String(cfg.schedule_time_hour ?? 0).padStart(2, '0')}:${String(cfg.schedule_time_minute ?? 0).padStart(2, '0')} IST`}</td>
                    <td>{isFullDump ? 'Full dump' : 'Keyword'}</td>
                    <td>{isFullDump ? '--' : (kwCount === 0 ? 'All enabled' : `${kwCount} keyword(s)`)}</td>
                    <td>{srcCount === 0 ? 'All enabled' : `${srcCount} source(s)`}</td>
                    <td>{cfg.incremental === false ? 'Off' : 'On'}</td>
                    <td>{cfg.engine || 'fast'}</td>
                    <td>{fmtDate(s.next_run)}</td>
                    <td>{fmtDate(s.last_run || latestRun?.started_at)}</td>
                    <td>
                      {!latestRun && <span className="text-muted">No runs yet</span>}
                      {latestRun && (
                        <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                          <StatusChip status={latestRun.status} />
                          {latestRun.status === 'RUNNING' && latestRun.live_progress ? (
                            <span className="text-muted" style={{ fontSize: '0.8rem' }}>
                              {/* sites_attempted alone reaches its max the moment every
                                  seed's adapter-dispatch phase finishes (near-instant for
                                  a domain with no registered adapter) -- NOT when the real
                                  crawl finishes, so a 2-site run showed "2/2 attempted"
                                  within seconds while still hours from done (confirmed
                                  live 2026-08-30). Lead with the real succeeded count from
                                  live_site_outcomes instead, same source
                                  PipelineRunDetailPage.jsx uses; keep attempted as
                                  supporting context only. */}
                              {(latestRun.live_site_outcomes || []).filter((s) => ['SUCCESS', 'EMPTY', 'STALE', 'COMPLETED'].includes(s.status)).length}
                              {' / '}{latestRun.live_progress.sites_total} succeeded
                              {' '}({latestRun.live_progress.sites_attempted} attempted
                              {latestRun.live_progress.current_site ? `, on ${latestRun.live_progress.current_site}` : '...'})
                            </span>
                          ) : (
                            latestRun.status !== 'RUNNING' && (
                              <span className="text-muted" style={{ fontSize: '0.8rem' }}>
                                {latestRun.sites_succeeded ?? 0}/{latestRun.sites_total ?? 0} succeeded, {latestRun.urls_matched ?? 0} matched
                              </span>
                            )
                          )}
                        </div>
                      )}
                    </td>
                    <td><Toggle id={`sched-${s.id}`} checked={!!s.active} onChange={() => toggleActive(s)} /></td>
                    <td style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
                      <button className="btn btn-xs btn-outline" title={latestRun?.status === 'RUNNING' ? 'Run in progress' : 'Run now'} onClick={() => runNow(s)} disabled={runningNowId === s.id || latestRun?.status === 'RUNNING'}>
                        {(runningNowId === s.id || latestRun?.status === 'RUNNING') ? <i className="fa-solid fa-spinner fa-spin"></i> : <i className="fa-solid fa-play"></i>}
                      </button>
                      <button className="btn btn-xs btn-outline" title="View recent runs" onClick={() => setRunsFor(s)}><i className="fa-solid fa-clock-rotate-left"></i></button>
                      <button className="btn btn-xs btn-outline" title="Edit schedule" onClick={() => openEdit(s)}><i className="fa-solid fa-pen"></i></button>
                      <button className="btn btn-xs btn-outline" title="Delete schedule" style={{ color: 'var(--accent-red)' }} onClick={() => setDeleteTarget(s)}>
                        <i className="fa-solid fa-trash"></i>
                      </button>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </div>

      <Modal
        isOpen={formOpen}
        onClose={() => setFormOpen(false)}
        title={editingId ? 'Edit Schedule' : 'New Schedule'}
        footer={
          <>
            <button className="btn btn-outline" onClick={() => setFormOpen(false)} disabled={submitting}>Cancel</button>
            <button className="btn btn-primary" onClick={submitForm} disabled={submitting}>
              {submitting ? 'Saving...' : 'Save Schedule'}
            </button>
          </>
        }
      >
        {formError && <div style={{ color: 'var(--accent-red)', marginBottom: '0.75rem', fontSize: '0.85rem' }}>{formError}</div>}

        <div className="form-grid-2">
          <div className="form-group">
            <label className="form-label">Mode</label>
            <select className="form-control" value={form.mode} onChange={(e) => setForm((f) => ({ ...f, mode: e.target.value }))}>
              <option value="keyword">Keyword search (uncapped)</option>
              <option value="full_dump">Full dump -- no keyword, last 90 days</option>
            </select>
          </div>
          <div className="form-group">
            <label className="form-label">Frequency</label>
            <select className="form-control" value={form.frequency} onChange={(e) => setForm((f) => ({ ...f, frequency: e.target.value }))}>
              <option value="every_8_hours">Every 8 hours (Dynamic Asia/Kolkata)</option>
              <option value="daily">Daily</option>
              <option value="weekly">Weekly</option>
              <option value="monthly">Monthly</option>
            </select>
          </div>
          <div className="form-group">
            <label className="form-label">Crawl Engine</label>
            <select className="form-control" value={form.engine} onChange={(e) => setForm((f) => ({ ...f, engine: e.target.value }))}>
              <option value="fast">Fast HTTP Engine</option>
              <option value="lightpanda">Lightpanda JS Engine</option>
              <option value="dynamic">Dynamic Headless Engine</option>
            </select>
          </div>
          {form.frequency === 'every_8_hours' ? (
            <div className="form-group">
              <label className="form-label">Interval (Hours, Asia/Kolkata)</label>
              <input type="number" min={1} max={24} className="form-control" value={form.interval_hours ?? 8}
                onChange={(e) => setForm((f) => ({ ...f, interval_hours: Number(e.target.value) }))} />
            </div>
          ) : (
            <>
              <div className="form-group">
                <label className="form-label">Hour (0-23, IST)</label>
                <input type="number" min={0} max={23} className="form-control" value={form.schedule_time_hour}
                  onChange={(e) => setForm((f) => ({ ...f, schedule_time_hour: Number(e.target.value) }))} />
              </div>
              <div className="form-group">
                <label className="form-label">Minute (0-59, IST)</label>
                <input type="number" min={0} max={59} className="form-control" value={form.schedule_time_minute}
                  onChange={(e) => setForm((f) => ({ ...f, schedule_time_minute: Number(e.target.value) }))} />
              </div>
            </>
          )}
          {form.frequency === 'weekly' && (
            <div className="form-group">
              <label className="form-label">Weekday</label>
              <select className="form-control" value={form.schedule_time_weekday}
                onChange={(e) => setForm((f) => ({ ...f, schedule_time_weekday: Number(e.target.value) }))}>
                {WEEKDAYS.map((d, i) => <option key={i} value={i}>{d}</option>)}
              </select>
            </div>
          )}
          {form.frequency === 'monthly' && (
            <div className="form-group">
              <label className="form-label">Day of Month (1-31)</label>
              <input type="number" min={1} max={31} className="form-control" value={form.schedule_time_day}
                onChange={(e) => setForm((f) => ({ ...f, schedule_time_day: Number(e.target.value) }))} />
            </div>
          )}
          {form.mode === 'keyword' && (
            <div className="form-group">
              <label className="form-label">Match Type</label>
              <select className="form-control" value={form.match_type} onChange={(e) => setForm((f) => ({ ...f, match_type: e.target.value }))}>
                <option value="phrase">Phrase</option>
                <option value="boolean">Boolean</option>
              </select>
            </div>
          )}
          <div className="form-group" style={{ display: 'flex', flexDirection: 'column', gap: '6px', justifyContent: 'center' }}>
            {form.mode === 'keyword' && (
              <>
                <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '0.85rem' }}>
                  <input type="checkbox" checked={form.case_sensitive} onChange={(e) => setForm((f) => ({ ...f, case_sensitive: e.target.checked }))} /> Case sensitive
                </label>
                <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '0.85rem' }}>
                  <input type="checkbox" checked={form.exact_match} onChange={(e) => setForm((f) => ({ ...f, exact_match: e.target.checked }))} /> Exact match
                </label>
              </>
            )}
            <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '0.85rem' }}>
              <input type="checkbox" checked={form.ignore_robots} onChange={(e) => setForm((f) => ({ ...f, ignore_robots: e.target.checked }))} /> Ignore robots.txt
            </label>
            <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '0.85rem' }}>
              <input type="checkbox" checked={form.incremental} onChange={(e) => setForm((f) => ({ ...f, incremental: e.target.checked }))} /> Incremental (only fetch since last run)
            </label>
          </div>
        </div>

        {form.mode === 'keyword' && (
          <div className="form-group" style={{ marginTop: '0.75rem' }}>
            <label className="form-label">Keywords to run</label>
            <SourceSelector
              items={keywordItems}
              groups={keywordGroups}
              selectedIds={form.keyword_ids}
              allSelected={keywordAll}
              onChange={(ids) => setForm((f) => ({ ...f, keyword_ids: ids }))}
              onAllChange={setKeywordAll}
              allLabel={`Run all ${keywordItems.length} enabled keyword(s)`}
            />
          </div>
        )}

        <div className="form-group" style={{ marginTop: '0.75rem' }}>
          {form.mode === 'keyword' ? (
            <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '0.85rem', marginBottom: '0.5rem' }}>
              <input type="checkbox" checked={sourceOverride} onChange={(e) => { setSourceOverride(e.target.checked); if (e.target.checked) setSourceAll(form.source_ids.length === 0) }} />
              Restrict to specific sources (overrides each keyword's own saved targets for this schedule)
            </label>
          ) : (
            <label className="form-label">Sources to crawl</label>
          )}
          {(form.mode === 'full_dump' || sourceOverride) && (
            <SourceSelector
              items={sourceItems}
              groups={sourceGroups}
              selectedIds={form.source_ids}
              allSelected={sourceAll}
              onChange={(ids) => setForm((f) => ({ ...f, source_ids: ids }))}
              onAllChange={setSourceAll}
              allLabel={`All ${sourceItems.length} enabled source(s)`}
            />
          )}
        </div>

        <div className="form-group" style={{ marginTop: '0.5rem' }}>
          <button className="btn btn-sm btn-outline" onClick={runPreview} disabled={previewLoading}>
            {previewLoading ? 'Checking...' : 'Preview job fan-out'}
          </button>
          {preview && (
            <p className="text-muted" style={{ fontSize: '0.85rem', marginTop: '0.5rem' }}>
              This will create <strong>{preview.job_count}</strong> crawl job(s) when it fires
              {preview.jobs?.length > 0 && (
                <> -- {preview.jobs.map((j) => j.keywords.length > 0
                  ? `${j.keywords.length} keyword(s)/${j.url_count} url(s)`
                  : `full dump/${j.url_count} url(s)`).join('; ')}</>
              )}.
              {form.incremental && (
                <><br />First fire runs the full scope above; later fires only fetch articles since the last run.</>
              )}
            </p>
          )}
        </div>
      </Modal>

      <ConfirmDialog
        isOpen={!!deleteTarget}
        onClose={() => setDeleteTarget(null)}
        onConfirm={confirmDelete}
        confirming={deleting}
        title="Delete Schedule"
        message="Delete this schedule? This cannot be undone."
      />

      <Modal
        isOpen={!!runsFor}
        onClose={() => setRunsFor(null)}
        title={runsFor ? `Recent Runs -- Schedule #${runsFor.id}` : ''}
      >
        {scheduleRuns.loading && <div className="text-muted py-3">Loading...</div>}
        {!scheduleRuns.loading && <RunsTable runs={scheduleRuns.data} compact />}
      </Modal>
    </section>
  )
}
