import React from 'react'

const BATCH_ACCENTS = {
  1: { border: '#10b981', badgeBg: 'rgba(16,185,129,0.15)', badgeText: '#34d399', pill: 'Fast Core' },
  2: { border: '#06b6d4', badgeBg: 'rgba(6,182,212,0.15)', badgeText: '#22d3ee', pill: 'Normal Core' },
  3: { border: '#8b5cf6', badgeBg: 'rgba(139,92,246,0.15)', badgeText: '#c4b5fd', pill: 'Slow & Heavy Tail' },
  4: { border: '#94a3b8', badgeBg: 'rgba(148,163,184,0.15)', badgeText: '#cbd5e1', pill: 'Clean Empty Sweep' },
  5: { border: '#ef4444', badgeBg: 'rgba(239,68,68,0.15)', badgeText: '#fca5a5', pill: 'Blocked / Fail-Fast' },
  6: { border: '#f59e0b', badgeBg: 'rgba(245,158,11,0.15)', badgeText: '#fcd34d', pill: 'Bounded Triage' },
}

export const FALLBACK_6_BATCH_META = [
  {
    batch_number: 1, batch_name: 'Batch 1: Fast Core', batch_short: 'Fast Core', category: 'A',
    timeout_s: 120, timeout_label: '120s / site', concurrency: 8, concurrency_label: '8 concurrent',
    retry_policy: 'max 2 (5s/10s transient only)',
    purpose: 'High-speed newsrooms & RSS/WordPress feeds delivering articles cleanly under ~45s',
  },
  {
    batch_number: 2, batch_name: 'Batch 2: Normal Core', batch_short: 'Normal Core', category: 'B',
    timeout_s: 240, timeout_label: '240s / site', concurrency: 6, concurrency_label: '6 concurrent',
    retry_policy: 'max 2 (5s/15s transient only)',
    purpose: 'Standard portals and multi-section websites averaging ~1–2 minutes',
  },
  {
    batch_number: 3, batch_name: 'Batch 3: Slow & Heavy Tail', batch_short: 'Slow & Heavy Tail', category: 'C+D',
    timeout_s: 600, timeout_label: '360s–600s / site', concurrency: 4, concurrency_label: '3–4 concurrent',
    retry_policy: 'max 1 (15s/20s transient only)',
    purpose: 'Large international archives, slow endpoints, and headless JS/SPA websites (Cat C+D)',
  },
  {
    batch_number: 4, batch_name: 'Batch 4: Clean Empty Sweep', batch_short: 'Clean Empty Sweep', category: 'G',
    timeout_s: 90, timeout_label: '90s / site', concurrency: 6, concurrency_label: '6 concurrent',
    retry_policy: '0 retries on clean EMPTY',
    purpose: 'Healthy HTTP 200 sources that publish infrequently or have 0 new articles',
  },
  {
    batch_number: 5, batch_name: 'Batch 5: Blocked / Dead Fail-Fast', batch_short: 'Blocked / Dead Fail-Fast', category: 'F',
    timeout_s: 60, timeout_label: '60s / site', concurrency: 4, concurrency_label: '4 concurrent',
    retry_policy: '0 retries (fail-fast)',
    purpose: 'Cloudflare/WAF blocked, 403/404, robots-disallowed, DNS/origin-dead sites isolated at 60s',
  },
  {
    batch_number: 6, batch_name: 'Batch 6: Unstable / Bounded Triage', batch_short: 'Unstable / Bounded Triage', category: 'E',
    timeout_s: 300, timeout_label: '300s / site', concurrency: 5, concurrency_label: '5 concurrent',
    retry_policy: 'max 2 (10s/20s exp backoff)',
    purpose: 'Intermittent/flaky portals protected by <=20-link depth-1 cap & 5-article micro-commits',
  },
]

export function deriveClientBatchCards(websites = []) {
  const byNum = new Map(FALLBACK_6_BATCH_META.map((m) => [m.batch_number, []]))
  for (const w of websites) {
    let bnum = Number(w.batch_number)
    if (!bnum || !byNum.has(bnum)) {
      const cat = String(w.category || '').toUpperCase()
      if (cat === 'A') bnum = 1
      else if (cat === 'B') bnum = 2
      else if (cat === 'C' || cat === 'D') bnum = 3
      else if (cat === 'G') bnum = 4
      else if (cat === 'F') bnum = 5
      else if (cat === 'E') bnum = 6
      else bnum = 2
    }
    byNum.get(bnum).push(w)
  }

  return FALLBACK_6_BATCH_META.map((meta) => {
    const bsites = byNum.get(meta.batch_number) || []
    let collected = 0
    let empty = 0
    let failed = 0
    let running = 0
    let pending = 0
    let newArt = 0
    let updArt = 0
    let dups = 0
    const durs = []

    for (const s of bsites) {
      const st = String(s.status || '').toUpperCase()
      if (['PASS — ARTICLES COLLECTED', 'COMPLETED', 'SUCCESS', 'PARTIAL_SUCCESS', 'PARTIAL SUCCESS'].includes(st)) collected++
      else if (['NO_NEW_ARTICLES', 'EMPTY', 'STALE'].includes(st)) empty++
      else if (['FAILED', 'TIMEOUT', 'DNS_FAILURE', 'CONNECTION_FAILURE', 'ACCESS_RESTRICTED', 'VPN_ROUTE_UNAVAILABLE', 'VPN_ROUTE_UNVERIFIED', 'EXTRACTION_FAILED', 'PERSISTENCE_FAILED'].includes(st)) failed++
      else if (st === 'RUNNING') running++
      else pending++

      newArt += Number(s.new_articles ?? 0)
      updArt += Number(s.updated_articles ?? s.updated ?? 0)
      dups += Number(s.duplicates ?? 0)
      if (s.duration_seconds != null && !isNaN(Number(s.duration_seconds))) {
        durs.push(Number(s.duration_seconds))
      }
    }

    const avgDur = durs.length > 0 ? Math.round((durs.reduce((a, b) => a + b, 0) / durs.length) * 10) / 10 : null
    const wallSec = durs.length > 0 ? Math.max(1, Math.round(durs.reduce((a, b) => a + b, 0) / Math.max(1, meta.concurrency))) : null
    const fmtWall = wallSec == null ? '—' : wallSec >= 60 ? `${Math.floor(wallSec / 60)}m ${wallSec % 60}s` : `${wallSec}s`

    let bStatus = 'DONE'
    if (running > 0) bStatus = 'RUNNING'
    else if (pending === bsites.length && bsites.length > 0) bStatus = 'PENDING'
    else if (failed > 0 && collected + empty > 0) bStatus = 'PARTIAL'
    else if (failed > 0 && collected + empty === 0) bStatus = 'ISOLATED'

    return {
      ...meta,
      status: bStatus,
      total_websites: bsites.length,
      collected_passed: collected,
      no_new_articles: empty,
      failed_blocked: failed,
      running,
      pending,
      new_articles: newArt,
      updated_articles: updArt,
      duplicates: dups,
      avg_duration_sec: avgDur,
      batch_wall_sec: wallSec,
      batch_wall_formatted: fmtWall,
    }
  })
}

export default function BatchExecutionGrid({
  batches = [],
  totalWebsites = 0,
  selectedBatchNumber = null,
  onSelectBatch,
  runLabel = null,
  runId = null,
}) {
  if (!batches || batches.length === 0) return null

  const totalFailedAll = batches.reduce((acc, b) => acc + Number(b.failed_blocked || 0), 0)
  const isolatedCatFFailed = batches
    .filter((b) => Number(b.batch_number) === 5)
    .reduce((acc, b) => acc + Number(b.failed_blocked || 0), 0)
  const actionableFailedAll = Math.max(0, totalFailedAll - isolatedCatFFailed)

  return (
    <div className="content-card" style={{ marginTop: '1.25rem', marginBottom: '1.25rem' }}>
      <div
        className="card-header border-bottom"
        style={{
          display: 'flex', alignItems: 'center', justifyContent: 'space-between',
          flexWrap: 'wrap', gap: '0.75rem', padding: '1rem 1.25rem',
        }}
      >
        <div>
          <h2 style={{ margin: 0, fontSize: '1.15rem', display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
            <i className="fa-solid fa-cubes" style={{ color: 'var(--accent-cyan, #06b6d4)' }} />
            <span>6-Batch Smart Execution Breakdown</span>
            {runLabel && (
              <span style={{
                fontSize: '0.76rem', fontWeight: 700, padding: '2px 9px', borderRadius: '999px',
                background: 'rgba(6,182,212,0.14)', color: '#22d3ee',
                border: '1px solid rgba(6,182,212,0.35)',
              }}>
                {runLabel}{runId ? ` · #${String(runId).slice(0, 8)}` : ''}
              </span>
            )}
            {totalFailedAll > 0 && (
              <span style={{
                fontSize: '0.72rem', fontWeight: 600, padding: '2px 9px', borderRadius: '999px',
                background: 'rgba(239,68,68,0.12)', color: '#fca5a5',
                border: '1px solid rgba(239,68,68,0.3)',
              }}>
                Failed/Blk: {totalFailedAll} ({actionableFailedAll} actionable · {isolatedCatFFailed} Cat F isolated)
              </span>
            )}
          </h2>
          <div className="text-muted" style={{ fontSize: '0.78rem', marginTop: '2px' }}>
            Click any Batch Card to filter the Website Execution Details table below by execution speed tier &amp; error isolation group.
          </div>
        </div>

        <button
          type="button"
          className={`btn btn-xs ${selectedBatchNumber === null ? 'btn-primary' : 'btn-outline'}`}
          onClick={() => onSelectBatch && onSelectBatch(null)}
          style={{ fontWeight: 600, fontSize: '0.76rem', padding: '5px 12px' }}
        >
          All 6 Batches ({totalWebsites || batches.reduce((acc, b) => acc + (b.total_websites || 0), 0)})
        </button>
      </div>

      <div className="card-body" style={{ padding: '1.15rem' }}>
        <div className="ts-batch-grid">
          {batches.map((b) => {
            const bnum = b.batch_number
            const isSelected = selectedBatchNumber === bnum
            const accent = BATCH_ACCENTS[bnum] || BATCH_ACCENTS[2]
            const statusColor =
              b.status === 'RUNNING' ? '#22d3ee' :
              b.status === 'DONE' ? '#10b981' :
              b.status === 'ISOLATED' ? '#ef4444' :
              b.status === 'PENDING' ? '#94a3b8' : '#f59e0b'

            return (
              <div
                key={bnum}
                className={`ts-batch-card ${isSelected ? 'selected-batch' : ''}`}
                style={{ borderTop: `3px solid ${accent.border}` }}
                onClick={() => onSelectBatch && onSelectBatch(isSelected ? null : bnum)}
                title={b.purpose}
              >
                {/* Prominent Header: Batch Title + Category + Time Budget + Execution Time */}
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '8px' }}>
                  <div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                      <span style={{
                        fontSize: '0.88rem', fontWeight: 800,
                        color: isSelected ? '#22d3ee' : 'var(--text-bright, #fff)',
                      }}>
                        {b.batch_name}
                      </span>
                      <span style={{
                        fontSize: '0.67rem', fontWeight: 700, padding: '1px 6px', borderRadius: '4px',
                        background: accent.badgeBg, color: accent.badgeText,
                      }}>
                        Cat {b.category}
                      </span>
                    </div>
                    <div style={{ fontSize: '0.73rem', color: 'var(--text-muted, #94a3b8)', marginTop: '3px', lineHeight: 1.3 }}>
                      {b.purpose}
                    </div>
                  </div>
                  <span style={{
                    fontSize: '0.66rem', fontWeight: 700, padding: '2px 7px', borderRadius: '999px',
                    background: 'rgba(255,255,255,0.06)', color: statusColor, border: `1px solid ${statusColor}55`,
                    whiteSpace: 'nowrap', flexShrink: 0,
                  }}>
                    {b.status === 'RUNNING' && <i className="fa-solid fa-spinner fa-spin" style={{ marginRight: '4px' }} />}
                    {b.status}
                  </span>
                </div>

                {/* Prominent Timing & Budget Strip */}
                <div style={{
                  display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '6px',
                  background: 'rgba(0,0,0,0.28)', borderRadius: '6px', padding: '6px 9px',
                  border: '1px solid rgba(255,255,255,0.06)', fontSize: '0.73rem',
                }}>
                  <span title="Per-website maximum execution timeout">
                    <i className="fa-regular fa-clock" style={{ color: accent.badgeText, marginRight: '4px' }} />
                    <strong style={{ color: '#fff' }}>Max {b.timeout_label || `${b.timeout_s}s / website`}</strong>
                  </span>
                  <span style={{ color: 'var(--text-muted, #94a3b8)' }}>
                    Avg:{' '}
                    <strong style={{ color: '#e2e8f0' }}>
                      {b.avg_duration_sec != null ? `${b.avg_duration_sec}s / site` : '—'}
                    </strong>
                    {' · '}Wall:{' '}
                    <strong style={{ color: '#e2e8f0' }}>{b.batch_wall_formatted || '—'}</strong>
                  </span>
                </div>

                {/* Website Status & Article Counters */}
                <div className="ts-batch-mini-stats">
                  <div className="ts-batch-mini-cell">
                    <div className="ts-batch-mini-label">Websites</div>
                    <div className="ts-batch-mini-val" style={{ color: '#fff' }}>{b.total_websites ?? 0}</div>
                  </div>
                  <div className="ts-batch-mini-cell">
                    <div className="ts-batch-mini-label">Collected</div>
                    <div className="ts-batch-mini-val" style={{ color: '#10b981' }}>{b.collected_passed ?? 0}</div>
                  </div>
                  <div className="ts-batch-mini-cell">
                    <div className="ts-batch-mini-label">No New</div>
                    <div className="ts-batch-mini-val" style={{ color: '#94a3b8' }}>{b.no_new_articles ?? 0}</div>
                  </div>
                  <div className="ts-batch-mini-cell">
                    <div className="ts-batch-mini-label">{bnum === 5 ? 'Isolated (Cat F)' : 'Failed'}</div>
                    <div className="ts-batch-mini-val" style={{ color: (b.failed_blocked || 0) > 0 ? '#ef4444' : '#64748b' }}>
                      {b.failed_blocked ?? 0}
                    </div>
                  </div>
                </div>

                <div style={{
                  display: 'flex', justifyContent: 'space-between', alignItems: 'center',
                  fontSize: '0.74rem', paddingTop: '2px', borderTop: '1px dashed rgba(255,255,255,0.08)',
                }}>
                  <div style={{ display: 'flex', gap: '10px', flexWrap: 'wrap' }}>
                    <span>New: <strong style={{ color: '#10b981' }}>{(b.new_articles ?? 0).toLocaleString()}</strong></span>
                    <span>Upd: <strong style={{ color: '#06b6d4' }}>{(b.updated_articles ?? 0).toLocaleString()}</strong></span>
                    <span>Dup: <strong style={{ color: '#f59e0b' }}>{(b.duplicates ?? 0).toLocaleString()}</strong></span>
                  </div>
                  <span style={{ fontSize: '0.68rem', color: isSelected ? '#22d3ee' : 'var(--text-muted, #94a3b8)', fontWeight: isSelected ? 700 : 400 }}>
                    {isSelected ? '✓ Filtered' : `${b.concurrency_label || `${b.concurrency} conc`} · Click to filter`}
                  </span>
                </div>
              </div>
            )
          })}
        </div>
      </div>
    </div>
  )
}
