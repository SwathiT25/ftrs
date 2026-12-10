import React, { useEffect, useState, useMemo, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import { useApiResource } from '../hooks/useApiResource'
import { tsApi } from '../api/tsClient'
import StatCard from '../components/StatCard'
import SectionHeader from '../components/SectionHeader'
import Badge from '../../components/ui/Badge'
import StatusChip from '../components/StatusChip'
import SystemOptimizationsBanner from '../components/SystemOptimizationsBanner'
import BatchExecutionGrid, { deriveClientBatchCards } from '../components/BatchExecutionGrid'

const BATCH_META_BY_NUM = {
  1: { name: 'Batch 1: Fast Core', short: 'B1 · Fast', timeout: 120, color: '#10b981', bg: 'rgba(16,185,129,0.14)' },
  2: { name: 'Batch 2: Normal Core', short: 'B2 · Normal', timeout: 240, color: '#06b6d4', bg: 'rgba(6,182,212,0.14)' },
  3: { name: 'Batch 3: Slow & Heavy Tail', short: 'B3 · Slow/Tail', timeout: 600, color: '#8b5cf6', bg: 'rgba(139,92,246,0.15)' },
  4: { name: 'Batch 4: Clean Empty Sweep', short: 'B4 · Empty', timeout: 90, color: '#94a3b8', bg: 'rgba(148,163,184,0.14)' },
  5: { name: 'Batch 5: Blocked / Dead Fail-Fast', short: 'B5 · Fail-Fast', timeout: 60, color: '#ef4444', bg: 'rgba(239,68,68,0.14)' },
  6: { name: 'Batch 6: Unstable / Bounded Triage', short: 'B6 · Bounded', timeout: 300, color: '#f59e0b', bg: 'rgba(245,158,11,0.14)' },
}

function resolveClientBatchInfo(rec, src) {
  const cat = String(rec?.category || src?.category || '').toUpperCase()
  let bnum = Number(rec?.batch_number || src?.batch_number || 0)
  if (cat === 'A') bnum = 1
  else if (cat === 'B') bnum = 2
  else if (cat === 'C' || cat === 'D') bnum = 3
  else if (cat === 'G') bnum = 4
  else if (cat === 'F') bnum = 5
  else if (cat === 'E') bnum = 6
  else if (!bnum || bnum < 1 || bnum > 6) bnum = 2
  const meta = BATCH_META_BY_NUM[bnum] || BATCH_META_BY_NUM[2]
  const tLim = rec?.site_timeout_sec || src?.proposed_timeout_s || (cat === 'C' ? 360 : cat === 'D' ? 600 : meta.timeout)
  return {
    batch_number: bnum,
    batch_name: rec?.batch_name || src?.batch_name || meta.name,
    batch_short: meta.short,
    site_timeout_sec: tLim,
  }
}

function resolveClientOptimizations(rec, src) {
  if (Array.isArray(rec?.applied_optimizations) && rec.applied_optimizations.length > 0) {
    return rec.applied_optimizations
  }
  const s = { ...src, ...rec }
  const out = []
  if (s.previous_url && s.previous_url !== s.url) out.push('Seed URL Repaired')
  if (s.adapter_override || s.previous_adapter) {
    const adp = String(s.adapter || s.adapter_used || '').toLowerCase()
    out.push(adp === 'feed' ? 'RSS Feed Switched' : `Adapter: ${adp || 'upgraded'}`)
  }
  const ssl = String(s.ssl_mode || 'strict').toLowerCase()
  if (ssl === 'http1') out.push('SSL HTTP/1.1 Fix')
  else if (ssl === 'relaxed' || ssl === 'http_fallback') out.push('SSL Fixed')
  if (String(s.render_mode || '').toLowerCase() === 'playwright' || s.render_js) out.push('Headless JS Mode')
  if (s.prev_vpn_unlocked) out.push('Direct No-VPN Verified')
  if (String(s.category || '').toUpperCase() === 'F' || ['BLOCKED', 'DEAD'].includes(String(s.access_status || '').toUpperCase())) {
    out.push('60s Fail-Fast Isolated')
  }
  return out
}

function fixBadgeClass(label) {
  const low = String(label || '').toLowerCase()
  if (low.includes('fail-fast') || low.includes('isolated')) return 'ts-fix-badge fix-isolated'
  if (low.includes('ssl')) return 'ts-fix-badge fix-ssl'
  if (low.includes('no-vpn')) return 'ts-fix-badge fix-novpn'
  return 'ts-fix-badge'
}

// Health status -> badge variant mapping
const HEALTH_BADGE = {
  healthy: { status: 'completed', label: 'Healthy' },
  partial: { status: 'stopped', label: 'Partial' },
  failed: { status: 'failed', label: 'Failed' },
  running: { status: 'processing', label: 'Running' },
  uncrawled: { status: 'pending', label: 'Not crawled yet' },
}

const STATUS_ORDER = {
  failed: 0,
  partial: 1,
  running: 2,
  healthy: 3,
  uncrawled: 4,
}

// 12-Hour AM/PM IST Formatter
function formatIST(isoStr, includeSeconds = true, dbFormat = false) {
  if (!isoStr) return '—'
  const d = new Date(isoStr)
  if (isNaN(d.getTime())) return '—'
  try {
    const parts = new Intl.DateTimeFormat('en-IN', {
      timeZone: 'Asia/Kolkata',
      day: '2-digit',
      month: 'short',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: true,
    }).formatToParts(d)
    const map = {}
    parts.forEach((p) => { map[p.type] = p.value })
    const period = map.dayPeriod ? map.dayPeriod.toUpperCase() : ''
    if (dbFormat) {
      return `${map.day}-${map.month}-${map.year} ${map.hour}:${map.minute}:${map.second} ${period} IST`
    }
    if (includeSeconds) {
      return `${map.hour}:${map.minute}:${map.second} ${period} IST`
    }
    return `${map.hour}:${map.minute} ${period} IST`
  } catch (e) {
    return d.toLocaleString('en-IN', { timeZone: 'Asia/Kolkata' }) + ' IST'
  }
}

function formatDuration(seconds, startedAt, finishedAt) {
  let s = seconds
  if ((s === null || s === undefined) && startedAt && finishedAt) {
    const diffMs = new Date(finishedAt).getTime() - new Date(startedAt).getTime()
    if (diffMs >= 0) s = Math.round(diffMs / 1000)
  }
  if (s === null || s === undefined || isNaN(s) || s < 0) return '—'
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  const rem = s % 60
  return rem > 0 ? `${m}m ${rem}s` : `${m}m`
}

function formatCountdown(targetIsoStr, nowMs) {
  if (!targetIsoStr) return null
  const targetMs = new Date(targetIsoStr).getTime()
  if (isNaN(targetMs)) return null
  const diffMs = targetMs - nowMs
  if (diffMs <= 0) return 'Due now'
  const totalSec = Math.floor(diffMs / 1000)
  const hours = Math.floor(totalSec / 3600)
  const mins = Math.floor((totalSec % 3600) / 60)
  const secs = totalSec % 60
  if (hours > 0) {
    return `${hours}h ${mins}m ${secs}s remaining`
  }
  if (mins > 0) {
    return `${mins}m ${secs}s remaining`
  }
  return `${secs}s remaining`
}

// Compact date/time formatter for Daily Schedule cards to prevent wrapping
function formatSlotTimestamp(ts) {
  if (!ts || ts === '—' || ts === '-') return '—'
  const s = String(ts).trim()
  // Match "DD-Mon-YYYY HH:MM:SS AM/PM IST" e.g. "03-Nov-2026 06:00:01 AM IST"
  const m = s.match(/^(\d{2})-([A-Za-z]{3})-(\d{4})\s+(\d{1,2}:\d{2})(?::\d{2})?\s+(AM|PM)\s+IST$/)
  if (m) {
    return `${m[1]} ${m[2]} ${m[3]}, ${m[4]} ${m[5]} IST`
  }
  return s
}

function bareDomain(url) {
  if (!url) return ''
  try {
    let clean = url.trim()
    if (!clean.startsWith('http://') && !clean.startsWith('https://')) {
      clean = 'https://' + clean
    }
    const u = new URL(clean)
    let host = u.hostname.toLowerCase()
    if (host.startsWith('www.')) host = host.slice(4)
    return host
  } catch (e) {
    return url.replace(/^https?:\/\//i, '').replace(/^www\./i, '').split('/')[0].toLowerCase()
  }
}

// Per-Website Execution Details Modal (from clicking website name or domain)
function SiteExecutionDetailsModal({ site, runInfo, onClose }) {
  if (!site) return null
  return (
    <div
      style={{
        position: 'fixed', inset: 0, zIndex: 1000,
        background: 'rgba(0,0,0,0.7)', display: 'flex',
        alignItems: 'center', justifyContent: 'center',
        padding: '1rem', overflowY: 'auto',
      }}
      onClick={(e) => { if (e.target === e.currentTarget) onClose() }}
    >
      <div
        className="content-card"
        style={{
          width: '100%', maxWidth: '640px',
          boxShadow: '0 20px 40px rgba(0,0,0,0.5)',
          border: '1px solid var(--border-subtle, rgba(255,255,255,0.1))',
        }}
      >
        <div className="card-header border-bottom" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '1rem 1.25rem' }}>
          <div>
            <h2 style={{ margin: 0, fontSize: '1.15rem', display: 'flex', alignItems: 'center', gap: '8px' }}>
              <i className="fa-solid fa-globe" style={{ color: 'var(--accent-cyan, #06b6d4)' }} />
              {site.website_name || site.name || site.domain}
            </h2>
            <div className="text-muted" style={{ fontSize: '0.8rem', marginTop: '2px' }}>
              <code>{site.domain}</code> {site.url && <a href={site.url} target="_blank" rel="noreferrer" style={{ marginLeft: '8px', color: 'var(--accent-cyan)' }}><i className="fa-solid fa-arrow-up-right-from-square" /></a>}
            </div>
          </div>
          <button className="btn btn-sm btn-outline" onClick={onClose} title="Close">
            <i className="fa-solid fa-xmark" />
          </button>
        </div>

        <div className="card-body" style={{ padding: '1.25rem', display: 'flex', flexDirection: 'column', gap: '1rem' }}>
          {/* Metadata Grid */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: '10px' }}>
            <div style={{ background: 'rgba(255,255,255,0.03)', padding: '10px', borderRadius: '6px', border: '1px solid var(--border-subtle)' }}>
              <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)', textTransform: 'uppercase' }}>Execution Status</div>
              <div style={{ marginTop: '4px' }}>
                <StatusChip status={site.status} />
              </div>
            </div>
            <div style={{ background: 'rgba(255,255,255,0.03)', padding: '10px', borderRadius: '6px', border: '1px solid var(--border-subtle)' }}>
              <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)', textTransform: 'uppercase' }}>Scheduled Slot & Run</div>
              <div style={{ fontWeight: 600, fontSize: '0.85rem', marginTop: '4px' }}>
                {runInfo?.scheduled_time || '12:00 PM IST'} {runInfo?.run_id ? `(#${runInfo.run_id.slice(0, 8)})` : ''}
              </div>
            </div>
            <div style={{ background: 'rgba(255,255,255,0.03)', padding: '10px', borderRadius: '6px', border: '1px solid var(--border-subtle)' }}>
              <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)', textTransform: 'uppercase' }}>Batch &amp; Time Limit</div>
              <div style={{ fontWeight: 600, fontSize: '0.85rem', marginTop: '4px' }}>
                {site.batch_name || `Batch ${site.batch_number || 2}`} · Max {site.site_timeout_sec || 120}s
              </div>
            </div>
            <div style={{ background: 'rgba(255,255,255,0.03)', padding: '10px', borderRadius: '6px', border: '1px solid var(--border-subtle)' }}>
              <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)', textTransform: 'uppercase' }}>Duration / Limit</div>
              <div style={{ fontWeight: 600, fontSize: '0.85rem', marginTop: '4px' }}>
                {(site.duration || site.duration_formatted || (site.duration_seconds != null ? `${site.duration_seconds}s` : '—'))} / {site.site_timeout_sec || 120}s
              </div>
            </div>
            <div style={{ background: 'rgba(255,255,255,0.03)', padding: '10px', borderRadius: '6px', border: '1px solid var(--border-subtle)' }}>
              <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)', textTransform: 'uppercase' }}>Last Updated (IST)</div>
              <div style={{ fontWeight: 600, fontSize: '0.85rem', marginTop: '4px' }}>
                {site.last_updated_formatted || formatIST(site.last_updated, true) || '—'}
              </div>
            </div>
          </div>

          {/* Article Counts */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: '10px' }}>
            <div style={{ background: 'rgba(16,185,129,0.08)', padding: '10px', borderRadius: '6px', border: '1px solid rgba(16,185,129,0.2)', textAlign: 'center' }}>
              <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)' }}>New Articles Inserted</div>
              <div style={{ fontSize: '1.25rem', fontWeight: 700, color: '#10b981', marginTop: '2px' }}>
                {site.new_articles ?? 0}
              </div>
            </div>
            <div style={{ background: 'rgba(6,182,212,0.08)', padding: '10px', borderRadius: '6px', border: '1px solid rgba(6,182,212,0.2)', textAlign: 'center' }}>
              <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)' }}>Existing Updated</div>
              <div style={{ fontSize: '1.25rem', fontWeight: 700, color: '#06b6d4', marginTop: '2px' }}>
                {site.updated_articles ?? 0}
              </div>
            </div>
            <div style={{ background: 'rgba(245,158,11,0.08)', padding: '10px', borderRadius: '6px', border: '1px solid rgba(245,158,11,0.2)', textAlign: 'center' }}>
              <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)' }}>Duplicate URLs</div>
              <div style={{ fontSize: '1.25rem', fontWeight: 700, color: '#f59e0b', marginTop: '2px' }}>
                {site.duplicates ?? 0}
              </div>
            </div>
          </div>

          {/* Error Message / Reason & Applied Fixes */}
          {(site.reason_summary || site.error_message) && (
            <div style={{
              padding: '10px 14px', borderRadius: '6px',
              background: site.status === 'FAILED' ? 'rgba(239,68,68,0.1)' : 'rgba(255,255,255,0.03)',
              border: site.status === 'FAILED' ? '1px solid rgba(239,68,68,0.3)' : '1px solid var(--border-subtle)',
              fontSize: '0.82rem',
            }}>
              <div style={{ fontWeight: 600, color: site.status === 'FAILED' ? '#ef4444' : 'var(--text-muted)', marginBottom: '4px' }}>
                <i className={`fa-solid ${site.status === 'FAILED' ? 'fa-triangle-exclamation' : 'fa-circle-info'}`} style={{ marginRight: '6px' }} />
                {site.status === 'FAILED' ? 'Reason & Failure Details' : 'Reason & System Action'}
              </div>
              <div style={{ color: 'var(--text-normal, #cbd5e1)', wordBreak: 'break-word' }}>
                {site.reason_summary || site.error_message}
              </div>
              {site.error_message && site.reason_summary && site.error_message !== site.reason_summary && (
                <div style={{ color: 'var(--text-muted)', fontSize: '0.75rem', marginTop: '4px' }}>
                  Raw diagnostic: <code>{site.error_message}</code>
                </div>
              )}
              {Array.isArray(site.applied_optimizations) && site.applied_optimizations.length > 0 && (
                <div style={{ display: 'flex', gap: '5px', flexWrap: 'wrap', marginTop: '8px' }}>
                  {site.applied_optimizations.map((opt) => (
                    <span key={opt} className={fixBadgeClass(opt)}>{opt}</span>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Telemetry Source Note */}
          <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)', borderTop: '1px solid var(--border-subtle)', paddingTop: '8px' }}>
            <i className="fa-solid fa-database" style={{ marginRight: '4px' }} />
            Authoritative source: PostgreSQL <code>raw.scraped_articles_trusted</code> &amp; SQLite <code>pipeline_runs</code>
          </div>
        </div>
      </div>
    </div>
  )
}

function ArticlesSummaryModal({ totalCount, window30d, isUnavailable, databaseSource, onClose, onNavigatePreview }) {
  return (
    <div
      style={{
        position: 'fixed', inset: 0, zIndex: 1000,
        background: 'rgba(0,0,0,0.7)', display: 'flex',
        alignItems: 'center', justifyContent: 'center',
        padding: '1rem',
      }}
      onClick={(e) => { if (e.target === e.currentTarget) onClose() }}
    >
      <div
        className="content-card"
        style={{
          width: '100%', maxWidth: '600px',
          boxShadow: '0 20px 40px rgba(0,0,0,0.5)',
          border: '1px solid var(--border-subtle, rgba(255,255,255,0.1))',
        }}
      >
        <div className="card-header border-bottom" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '1rem 1.25rem' }}>
          <h2 style={{ margin: 0, fontSize: '1.15rem', display: 'flex', alignItems: 'center', gap: '8px' }}>
            <i className="fa-solid fa-database" style={{ color: 'var(--accent-violet, #8b5cf6)' }} />
            Total Unique Articles in Database
          </h2>
          <button className="btn btn-sm btn-outline" onClick={onClose} title="Close">
            <i className="fa-solid fa-xmark" />
          </button>
        </div>

        <div className="card-body" style={{ padding: '1.25rem', display: 'flex', flexDirection: 'column', gap: '1rem' }}>
          {isUnavailable ? (
            <div style={{ textAlign: 'center', padding: '1rem', background: 'rgba(239,68,68,0.08)', borderRadius: '8px', border: '1px solid rgba(239,68,68,0.25)' }}>
              <div style={{ fontSize: '0.8rem', color: '#ef4444', textTransform: 'uppercase', fontWeight: 700 }}>Authoritative PostgreSQL Offline</div>
              <div style={{ fontSize: '1.8rem', fontWeight: 800, color: '#f87171', marginTop: '4px' }}>
                Unavailable (Offline)
              </div>
              <div style={{ fontSize: '0.8rem', color: 'var(--text-muted, #94a3b8)', marginTop: '6px', lineHeight: 1.4 }}>
                Target database <code>10.10.116.215:13355</code> (shaktidb_news) is currently unreachable.
                <br />
                The crawler continues running and buffers records in local SQLite until connection is restored.
              </div>
            </div>
          ) : (
            <div style={{ textAlign: 'center', padding: '1rem', background: 'rgba(139,92,246,0.08)', borderRadius: '8px', border: '1px solid rgba(139,92,246,0.2)' }}>
              <div style={{ fontSize: '0.8rem', color: 'var(--text-muted)', textTransform: 'uppercase' }}>Authoritative PostgreSQL Repository</div>
              <div style={{ fontSize: '2.5rem', fontWeight: 800, color: 'var(--text-bright, #fff)', marginTop: '4px' }}>
                {totalCount != null ? totalCount.toLocaleString() : '—'}
              </div>
              <div style={{ fontSize: '0.78rem', color: 'var(--accent-violet, #8b5cf6)', fontWeight: 600 }}>
                Distinct, Non-Null Article URLs (sourceurl)
              </div>
            </div>
          )}

          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', fontSize: '0.85rem' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', padding: '8px 12px', background: 'rgba(255,255,255,0.02)', borderRadius: '6px' }}>
              <span className="text-muted">Target Table:</span>
              <code>raw.scraped_articles_trusted</code>
            </div>
            <div style={{ display: 'flex', justifyContent: 'space-between', padding: '8px 12px', background: 'rgba(255,255,255,0.02)', borderRadius: '6px' }}>
              <span className="text-muted">Database Engine:</span>
              <span>PostgreSQL (shaktidb_news)</span>
            </div>
            <div style={{ display: 'flex', justifyContent: 'space-between', padding: '8px 12px', background: 'rgba(255,255,255,0.02)', borderRadius: '6px' }}>
              <span className="text-muted">Connectivity Status:</span>
              <span style={{ color: isUnavailable ? '#ef4444' : '#10b981', fontWeight: 600 }}>
                {isUnavailable ? 'Unreachable (10.10.116.215:13355)' : 'Connected'}
              </span>
            </div>
            <div style={{ display: 'flex', justifyContent: 'space-between', padding: '8px 12px', background: 'rgba(255,255,255,0.02)', borderRadius: '6px' }}>
              <span className="text-muted">Active Window (Last 30 Days):</span>
              <strong>{window30d != null ? `${window30d.toLocaleString()} articles` : (isUnavailable ? 'Unavailable' : '—')}</strong>
            </div>
            <div style={{ display: 'flex', justifyContent: 'space-between', padding: '8px 12px', background: 'rgba(255,255,255,0.02)', borderRadius: '6px' }}>
              <span className="text-muted">Deduplication Key:</span>
              <span>Unique constraint on <code>sourceurl</code></span>
            </div>
          </div>

          <button
            type="button"
            className="btn btn-primary"
            onClick={() => { onClose(); onNavigatePreview() }}
            style={{ marginTop: '0.5rem', display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '8px' }}
          >
            <i className="fa-solid fa-eye" /> View Articles in Preview
          </button>
        </div>
      </div>
    </div>
  )
}

// Modal for clicking "New Articles Inserted Today" summary card
function NewInsertionsModal({ todayTotal, publishedToday, publishedPrior, updatedToday, totalScraped, runs, onClose }) {
  return (
    <div
      style={{
        position: 'fixed', inset: 0, zIndex: 1000,
        background: 'rgba(0,0,0,0.7)', display: 'flex',
        alignItems: 'center', justifyContent: 'center',
        padding: '1rem',
      }}
      onClick={(e) => { if (e.target === e.currentTarget) onClose() }}
    >
      <div
        className="content-card"
        style={{
          width: '100%', maxWidth: '720px',
          boxShadow: '0 20px 40px rgba(0,0,0,0.5)',
          border: '1px solid var(--border-subtle, rgba(255,255,255,0.1))',
        }}
      >
        <div className="card-header border-bottom" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '1rem 1.25rem' }}>
          <h2 style={{ margin: 0, fontSize: '1.15rem', display: 'flex', alignItems: 'center', gap: '8px' }}>
            <i className="fa-solid fa-calendar-day" style={{ color: 'var(--accent-amber, #f59e0b)' }} />
            New Articles Inserted Today — Ingestion Breakdown
          </h2>
          <button className="btn btn-sm btn-outline" onClick={onClose} title="Close">
            <i className="fa-solid fa-xmark" />
          </button>
        </div>

        <div className="card-body" style={{ padding: '1.25rem', display: 'flex', flexDirection: 'column', gap: '1rem' }}>
          <div style={{ textAlign: 'center', padding: '1rem', background: 'rgba(16,185,129,0.08)', borderRadius: '8px', border: '1px solid rgba(16,185,129,0.2)' }}>
            <div style={{ fontSize: '0.8rem', color: 'var(--text-muted)', textTransform: 'uppercase' }}>Current IST Calendar Day Ingestion Window</div>
            <div style={{ fontSize: '2.5rem', fontWeight: 800, color: '#10b981', marginTop: '4px' }}>
              {todayTotal != null ? todayTotal.toLocaleString() : '0'}
            </div>
            <div style={{ fontSize: '0.78rem', color: 'var(--text-muted)' }}>
              Committed PostgreSQL inserts within <code>[00:00:00 IST to 24:00:00 IST)</code>
            </div>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: '10px' }}>
            <div style={{ background: 'rgba(255,255,255,0.02)', padding: '10px', borderRadius: '6px', border: '1px solid var(--border-subtle)' }}>
              <div style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>Published Today:</div>
              <div style={{ fontSize: '1.15rem', fontWeight: 700, color: '#10b981', marginTop: '2px' }}>
                {publishedToday != null ? publishedToday.toLocaleString() : '0'}
              </div>
            </div>
            <div style={{ background: 'rgba(255,255,255,0.02)', padding: '10px', borderRadius: '6px', border: '1px solid var(--border-subtle)' }}>
              <div style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>Published Prior (Midnight Exception):</div>
              <div style={{ fontSize: '1.15rem', fontWeight: 700, color: '#06b6d4', marginTop: '2px' }}>
                {publishedPrior != null ? publishedPrior.toLocaleString() : '0'}
              </div>
            </div>
            <div style={{ background: 'rgba(255,255,255,0.02)', padding: '10px', borderRadius: '6px', border: '1px solid var(--border-subtle)' }}>
              <div style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>Existing Records Updated (Excluded):</div>
              <div style={{ fontSize: '1.15rem', fontWeight: 700, color: 'var(--text-muted)', marginTop: '2px' }}>
                {updatedToday != null ? updatedToday.toLocaleString() : '0'}
              </div>
            </div>
            <div style={{ background: 'rgba(255,255,255,0.02)', padding: '10px', borderRadius: '6px', border: '1px solid var(--border-subtle)' }}>
              <div style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>Total Scraped / Processed Today:</div>
              <div style={{ fontSize: '1.15rem', fontWeight: 700, color: 'var(--text-bright)', marginTop: '2px' }}>
                {totalScraped != null ? totalScraped.toLocaleString() : '0'}
              </div>
            </div>
          </div>

          {/* Per-Run Breakdown Table */}
          <div>
            <div style={{ fontSize: '0.8rem', fontWeight: 600, color: 'var(--text-muted)', marginBottom: '6px', textTransform: 'uppercase' }}>
              Per-Run Verified Database Contribution
            </div>
            <table className="table" style={{ width: '100%', fontSize: '0.82rem' }}>
              <thead>
                <tr style={{ background: 'var(--bg-subtle, rgba(0,0,0,0.25))' }}>
                  <th>Slot Time (IST)</th>
                  <th>Status</th>
                  <th style={{ textAlign: 'right' }}>New Insertions</th>
                  <th style={{ textAlign: 'right' }}>Existing Updated</th>
                </tr>
              </thead>
              <tbody>
                {(runs || []).filter(r => r.run_id).map((r) => (
                  <tr key={r.run_id}>
                    <td><strong>{r.scheduled_time}</strong> <code style={{ fontSize: '0.72rem' }}>#{r.run_id.slice(0, 8)}</code></td>
                    <td><StatusChip status={r.status} /></td>
                    <td style={{ textAlign: 'right', fontWeight: 700, color: '#10b981' }}>
                      {r.new_articles_inserted ?? 0}
                    </td>
                    <td style={{ textAlign: 'right', color: 'var(--text-muted)' }}>
                      {r.existing_articles_updated ?? 0}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  )
}

// Per-Website Health Modal (from "Pipelines Healthy" card)
function PipelineHealthModal({ onClose, initialFilter = 'all' }) {
  const [filter, setFilter] = useState(initialFilter)
  const [search, setSearch] = useState('')
  const sites = useApiResource(() => tsApi.pipelineHealthSites(), [])

  const rawSites = sites.data?.sites || []
  const uniqueSites = useMemo(() => {
    const map = new Map()
    for (const s of rawSites) {
      if (!map.has(s.domain)) map.set(s.domain, s)
    }
    return Array.from(map.values())
  }, [rawSites])

  const filteredSites = useMemo(() => {
    let list = uniqueSites
    if (filter !== 'all') {
      list = list.filter((s) => s.status === filter)
    }
    if (search.trim()) {
      const q = search.trim().toLowerCase()
      list = list.filter((s) =>
        (s.domain && s.domain.toLowerCase().includes(q)) ||
        (s.label && s.label.toLowerCase().includes(q))
      )
    }
    return list.sort((a, b) => (a.domain || '').localeCompare(b.domain || ''))
  }, [uniqueSites, filter, search])

  return (
    <div
      style={{
        position: 'fixed', inset: 0, zIndex: 1000,
        background: 'rgba(0,0,0,0.65)', display: 'flex',
        alignItems: 'flex-start', justifyContent: 'center',
        paddingTop: '4vh', paddingBottom: '4vh', overflowY: 'auto',
      }}
      onClick={(e) => { if (e.target === e.currentTarget) onClose() }}
    >
      <div
        className="content-card"
        style={{
          width: '100%', maxWidth: '960px', margin: '0 1rem',
          maxHeight: '90vh', display: 'flex', flexDirection: 'column',
          boxShadow: '0 20px 40px rgba(0,0,0,0.4)',
        }}
      >
        <div className="card-header border-bottom" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '1rem 1.25rem' }}>
          <div>
            <h2 style={{ margin: 0, fontSize: '1.25rem' }}>
              <i className="fa-solid fa-heart-pulse" style={{ marginRight: '0.6rem', color: 'var(--accent-green, #10b981)' }} />
              Pipeline Health — Per Website Details
            </h2>
            <div className="text-muted" style={{ fontSize: '0.8rem', marginTop: '2px' }}>
              Showing {filteredSites.length} of {uniqueSites.length} configured sources
            </div>
          </div>
          <button className="btn btn-sm btn-outline" onClick={onClose} title="Close modal">
            <i className="fa-solid fa-xmark" />
          </button>
        </div>

        <div style={{ padding: '0.75rem 1.25rem', borderBottom: '1px solid var(--border-subtle)', display: 'flex', gap: '1rem', flexWrap: 'wrap' }}>
          <input
            type="text"
            className="form-control"
            placeholder="Search domain..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            style={{ maxWidth: '300px', fontSize: '0.85rem' }}
          />
          <div style={{ display: 'flex', gap: '6px' }}>
            {['all', 'healthy', 'partial', 'failed'].map((st) => (
              <button
                key={st}
                className={`btn btn-xs ${filter === st ? 'btn-primary' : 'btn-outline'}`}
                onClick={() => setFilter(st)}
              >
                {st.toUpperCase()}
              </button>
            ))}
          </div>
        </div>

        <div style={{ overflowY: 'auto', padding: '1rem 1.25rem' }}>
          <table className="table" style={{ width: '100%', fontSize: '0.85rem' }}>
            <thead>
              <tr>
                <th>Domain</th>
                <th>Status</th>
                <th>Last Crawl</th>
                <th>Matched Articles</th>
              </tr>
            </thead>
            <tbody>
              {filteredSites.map((s) => (
                <tr key={s.domain}>
                  <td><strong>{s.domain}</strong></td>
                  <td><Badge status={HEALTH_BADGE[s.status]?.status || 'pending'} label={HEALTH_BADGE[s.status]?.label || s.status} /></td>
                  <td className="text-muted">{formatIST(s.started_at || s.last_run_at, true, true)}</td>
                  <td><strong>{s.articles_matched ?? s.urls_matched ?? 0}</strong></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}

export default function DashboardPage() {
  const navigate = useNavigate()
  const [now, setNow] = useState(Date.now())
  const [healthModalOpen, setHealthModalOpen] = useState(false)
  const [healthModalFilter, setHealthModalFilter] = useState('all')
  const [articlesModalOpen, setArticlesModalOpen] = useState(false)
  const [newInsertionsModalOpen, setNewInsertionsModalOpen] = useState(false)
  const [selectedSiteDetails, setSelectedSiteDetails] = useState(null)
  const [selectedWebsite, setSelectedWebsite] = useState(null)

  // Website details table controls
  const [websiteSearch, setWebsiteSearch] = useState('')
  const [websiteFilter, setWebsiteFilter] = useState('All')
  const [batchFilter, setBatchFilter] = useState(null) // null = All 6 Batches
  const [adapterFilter, setAdapterFilter] = useState('All')
  const [activeDetailTab, setActiveDetailTab] = useState('summary')
  const [websitePage, setWebsitePage] = useState(1)
  const PAGE_SIZE = 25

  // Run Now & Stop Run button action states
  const [triggeringRun, setTriggeringRun] = useState(false)
  const [stoppingRun, setStoppingRun] = useState(false)
  const [actionFeedback, setActionFeedback] = useState(null)

  // Focused slot/run key for persistent interactive slot inspection
  const [focusedSlotKey, setFocusedSlotKey] = useState(null)
  const prevRunningRunIdRef = useRef(null)

  // Live second clock for IST time and countdowns
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [])

  // API resources for dashboard state and telemetry
  const sourcesResource = useApiResource(() => tsApi.listSources(), [], { pollInterval: 60000 })
  const dailyMonitor = useApiResource(() => tsApi.dailyRunsMonitor(), [], { pollInterval: 6000 })
  const overview = useApiResource(() => tsApi.statsOverview(), [], { pollInterval: 30000 })
  const health = useApiResource(() => tsApi.pipelineHealth(), [], { pollInterval: 6000 })
  const healthSites = useApiResource(() => tsApi.pipelineHealthSites(), [], { pollInterval: 6000 })

  // Active crawl detection
  const isCrawlActive = Boolean(
    dailyMonitor.data?.is_crawl_active ||
    dailyMonitor.data?.current_run?.status === 'RUNNING' ||
    (dailyMonitor.data?.interval_runs || dailyMonitor.data?.three_hourly_runs || []).some((s) => s.status === 'RUNNING')
  )

  const handleRefreshAll = () => {
    sourcesResource.refetch()
    dailyMonitor.refetch()
    overview.refetch()
    health.refetch()
    healthSites.refetch()
  }

  // Live IST Clock String (12-hour with seconds: hh:mm:ss AM/PM IST)
  const liveClockString = useMemo(() => {
    return formatIST(new Date(now).toISOString(), true)
  }, [now])

  // Schedule Info from backend (dynamic interval, Asia/Kolkata)
  const scheduleInfo = dailyMonitor.data?.schedule_info || {
    schedule_id: 155,
    frequency: 'every_8_hours',
    interval_hours: 8,
    timezone: 'Asia/Kolkata',
    cadence: 'Every 8 hours (Asia/Kolkata)',
    active: true,
    status_label: 'Dynamic 8-Hour Interval Scraping (Asia/Kolkata)',
    next_run: null,
  }

  // Next run countdown string
  const nextRunCountdown = useMemo(() => {
    return formatCountdown(scheduleInfo.next_run, now) || scheduleInfo.remaining_formatted
  }, [scheduleInfo.next_run, scheduleInfo.remaining_formatted, now])

  // Dynamic Interval Schedule Slots (computed from Asia/Kolkata anchor + interval_hours)
  const slots = useMemo(() => {
    if (dailyMonitor.data?.interval_runs && dailyMonitor.data.interval_runs.length > 0) {
      return dailyMonitor.data.interval_runs
    }
    if (dailyMonitor.data?.three_hourly_runs && dailyMonitor.data.three_hourly_runs.length > 0) {
      return dailyMonitor.data.three_hourly_runs
    }
    if (dailyMonitor.data?.runs && dailyMonitor.data.runs.length > 0) {
      return dailyMonitor.data.runs
    }
    return []
  }, [dailyMonitor.data])

  // Actively running crawl (if any)
  const runningCrawl = useMemo(() => {
    return slots.find((s) => s.status === 'RUNNING') ||
      (dailyMonitor.data?.is_crawl_active && dailyMonitor.data?.current_run?.status === 'RUNNING' ? dailyMonitor.data.current_run : null)
  }, [slots, dailyMonitor.data])

  // Most recently executed run for inspection and website fallback
  const latestExecutedRun = useMemo(() => {
    if (dailyMonitor.data?.latest_completed_run) {
      return dailyMonitor.data.latest_completed_run
    }
    const executedSlots = slots.filter((s) => s.run_id && (s.actual_start_time || s.status === 'COMPLETED' || s.status === 'PARTIAL SUCCESS' || s.status === 'FAILED'))
    if (executedSlots.length > 0) {
      return executedSlots[executedSlots.length - 1]
    }
    return null
  }, [slots, dailyMonitor.data])

  // Only auto-follow a brand-new running run when one starts, never override manual slot selection
  const runningRunId = runningCrawl?.run_id || null
  useEffect(() => {
    if (runningRunId && prevRunningRunIdRef.current && prevRunningRunIdRef.current !== runningRunId) {
      setFocusedSlotKey(null)
      setBatchFilter(null)
    }
    prevRunningRunIdRef.current = runningRunId
  }, [runningRunId])

  const getSlotKey = (s, idx) => s?.run_id || `${s?.scheduled_time || 'slot'}-${idx}`

  // Active / Inspected Current Run
  const activeCurrentRun = useMemo(() => {
    if (focusedSlotKey !== null) {
      const found = slots.find((s, i) => getSlotKey(s, i) === focusedSlotKey)
      if (found) return found
    }
    if (runningCrawl) {
      return runningCrawl
    }
    // When no crawl is currently running, point to the latest executed run (or slot 0)
    if (latestExecutedRun) {
      return latestExecutedRun
    }
    return slots[0] || null
  }, [focusedSlotKey, slots, runningCrawl, latestExecutedRun])

  // Identify next upcoming slot for visual distinction
  const nextUpcomingSlotIndex = useMemo(() => {
    const runningIdx = slots.findIndex((s) => s.status === 'RUNNING')
    if (runningIdx !== -1) return runningIdx
    const nextSchedIdx = slots.findIndex((s) => s.status === 'SCHEDULED' || s.status === 'PENDING')
    return nextSchedIdx !== -1 ? nextSchedIdx : 0
  }, [slots])

  // Full enabled website inventory from backend sources API (independent of crawl state)
  const configuredSourcesList = useMemo(() => {
    if (sourcesResource.data?.urls && Array.isArray(sourcesResource.data.urls) && sourcesResource.data.urls.length > 0) {
      return sourcesResource.data.urls.filter((s) => s && s.enabled !== false)
    }
    if (dailyMonitor.data?.configured_sources && Array.isArray(dailyMonitor.data.configured_sources) && dailyMonitor.data.configured_sources.length > 0) {
      return dailyMonitor.data.configured_sources.filter((s) => s && s.enabled !== false)
    }
    if (healthSites.data?.sites && Array.isArray(healthSites.data.sites) && healthSites.data.sites.length > 0) {
      return healthSites.data.sites
    }
    return []
  }, [sourcesResource.data, dailyMonitor.data, healthSites.data])

  // Configured sources count
  const configuredSourcesCount = configuredSourcesList.length || overview.data?.sources_enabled || 135

  // Summary Metrics
  const summarySourcesEnabled = configuredSourcesCount
  const totalArticlesInDb = overview.data?.articles_total
  const isPostgresUnavailable = overview.data?.is_fallback || Boolean(overview.error) || totalArticlesInDb == null

  // Pipelines Healthy Card: strictly reflects pipeline health API or overview pipelines_healthy
  const pipelinesHealthyDisplay = useMemo(() => {
    if (health.data?.healthy != null) {
      return `${health.data.healthy} / ${health.data.configured || configuredSourcesCount}`
    }
    if (overview.data?.pipelines_healthy != null) {
      return `${overview.data.pipelines_healthy} / ${overview.data.pipelines_configured || configuredSourcesCount}`
    }
    return `${configuredSourcesCount} / ${configuredSourcesCount}`
  }, [health.data, overview.data, configuredSourcesCount])

  const summaryTodayArticles = dailyMonitor.data?.today_summary?.today_total_articles ?? overview.data?.articles_today ?? null
  const isTodayDataUnavailable = (Boolean(dailyMonitor.error) && Boolean(overview.error)) ||
    (summaryTodayArticles == null && (Boolean(dailyMonitor.error) || Boolean(overview.error) || overview.data?.is_fallback))

  // Today's Collection Summary Breakdown Categories
  const todaySummaryMetrics = useMemo(() => {
    const ts = dailyMonitor.data?.today_summary || {}
    return [
      { label: 'New unique articles published today', value: ts.new_articles_today ?? overview.data?.articles_today ?? 0, icon: 'fa-file-circle-plus', color: '#10b981' },
      { label: 'New articles ingested today (published prior to today within window)', value: ts.new_articles_prior_window ?? 0, icon: 'fa-calendar-days', color: '#8b5cf6' },
      { label: 'Existing articles updated today', value: ts.updated_articles_today ?? 0, icon: 'fa-pen-to-square', color: '#06b6d4' },
      { label: 'Duplicate URLs encountered today', value: ts.duplicates_today ?? 0, icon: 'fa-copy', color: '#f59e0b' },
      { label: 'Rejected: outside publication window (prior/future dates)', value: ts.rejected_outside_window ?? 0, icon: 'fa-calendar-xmark', color: '#ec4899' },
      { label: 'Unknown / invalid publication dates (excluded from today)', value: ts.unknown_date_count ?? 0, icon: 'fa-circle-question', color: '#94a3b8' },
    ]
  }, [dailyMonitor.data, overview.data])

  // Run Now Handler
  const handleRunNow = async () => {
    if (triggeringRun) return
    setTriggeringRun(true)
    setActionFeedback({ type: 'info', message: 'Triggering immediate crawl...' })
    try {
      const res = await tsApi.runScheduleNow(scheduleInfo.schedule_id || 155)
      setActionFeedback({ type: 'success', message: `Immediate run triggered successfully! (Search IDs: ${res.search_ids?.join(', ') || 'OK'})` })
      setTimeout(() => {
        handleRefreshAll()
        setActionFeedback(null)
      }, 3000)
    } catch (err) {
      setActionFeedback({ type: 'error', message: `Run Now trigger failed: ${err.message || 'Error'}` })
    } finally {
      setTriggeringRun(false)
    }
  }

  // Stop Run Handler
  const handleStopRun = async () => {
    if (stoppingRun) return
    const runId = activeCurrentRun?.run_id
    if (!runId && activeCurrentRun?.status !== 'RUNNING') {
      setActionFeedback({ type: 'warning', message: 'Selected run is not currently running.' })
      return
    }
    setStoppingRun(true)
    setActionFeedback({ type: 'info', message: 'Sending graceful stop signal to active crawler...' })
    try {
      if (runId) {
        await tsApi.stopRun(runId)
      } else {
        await tsApi.stopCurrentRun()
      }
      setActionFeedback({ type: 'success', message: 'Crawl stopped successfully. Status updated to ABORTED.' })
      setTimeout(() => {
        handleRefreshAll()
        setActionFeedback(null)
      }, 2500)
    } catch (err) {
      setActionFeedback({ type: 'error', message: `Failed to stop run: ${err.message || 'Error'}` })
    } finally {
      setStoppingRun(false)
    }
  }

  // Website Execution Details Filtered List: Always preserves every configured website (135 items)
  // Overlays current run execution results where they exist, or displays 'NOT YET EXECUTED' with historical timestamps
  const rawWebsites = useMemo(() => {
    if (!configuredSourcesList || configuredSourcesList.length === 0) {
      if (activeCurrentRun?.sites && activeCurrentRun.sites.length > 0) return activeCurrentRun.sites
      if (latestExecutedRun?.sites && latestExecutedRun.sites.length > 0) return latestExecutedRun.sites
      return []
    }

    // Lookup map for selected run sites
    const currentRunSitesMap = new Map()
    if (activeCurrentRun?.sites && Array.isArray(activeCurrentRun.sites)) {
      for (const s of activeCurrentRun.sites) {
        const dom = (s.domain || bareDomain(s.url) || '').toLowerCase()
        if (dom) currentRunSitesMap.set(dom, s)
      }
    }

    // Lookup map for historical site records
    const historicalMap = new Map()
    if (dailyMonitor.data?.latest_history_by_domain) {
      for (const [dom, h] of Object.entries(dailyMonitor.data.latest_history_by_domain)) {
        if (dom) historicalMap.set(dom.toLowerCase(), h)
      }
    }
    if (healthSites.data?.sites && Array.isArray(healthSites.data.sites)) {
      for (const s of healthSites.data.sites) {
        const dom = (s.domain || bareDomain(s.url) || '').toLowerCase()
        if (dom && !historicalMap.has(dom)) historicalMap.set(dom, s)
      }
    }
    if (latestExecutedRun?.sites && Array.isArray(latestExecutedRun.sites)) {
      for (const s of latestExecutedRun.sites) {
        const dom = (s.domain || bareDomain(s.url) || '').toLowerCase()
        if (dom && !historicalMap.has(dom)) historicalMap.set(dom, s)
      }
    }

    const isCurrentRunActive = activeCurrentRun?.status === 'RUNNING' || Boolean(runningCrawl)
    const isCurrentRunScheduled = activeCurrentRun?.status === 'SCHEDULED' || activeCurrentRun?.status === 'PENDING'

    return configuredSourcesList.map((src, index) => {
      const srcUrl = src.url || ''
      const dom = (src.domain || bareDomain(srcUrl) || '').toLowerCase()
      const siteLabel = src.label || src.name || src.website_name || dom
      const currentRecord = currentRunSitesMap.get(dom)
      const histRecord = historicalMap.get(dom)
      const batchInfo = resolveClientBatchInfo(currentRecord, src)
      const optBadges = resolveClientOptimizations(currentRecord, src)

      if (currentRecord) {
        const stUpper = String(currentRecord.status || 'PASS — ARTICLES COLLECTED').toUpperCase()
        const newArt = currentRecord.new_articles ?? currentRecord.new_articles_inserted ?? currentRecord.articles_matched ?? 0
        const updArt = currentRecord.updated_articles ?? currentRecord.updated ?? currentRecord.existing_articles_updated ?? 0
        const dupArt = currentRecord.duplicates ?? currentRecord.duplicate_urls_encountered ?? currentRecord.duplicates_skipped ?? 0
        const fallbackReason =
          currentRecord.reason_summary ||
          currentRecord.error_message ||
          currentRecord.diagnostic_reason ||
          (stUpper === 'PASS — ARTICLES COLLECTED' || stUpper === 'COMPLETED' || stUpper === 'SUCCESS'
            ? (String(src.ssl_mode || '').toLowerCase() === 'http1'
                ? `SSL HTTP/1.1 mode applied — healthy (${newArt} new, ${dupArt} duplicates)`
                : `Collected cleanly (${newArt} new, ${updArt} updated, ${dupArt} duplicates)`)
            : stUpper === 'NO_NEW_ARTICLES' || stUpper === 'EMPTY'
            ? 'No new articles published in this window (HTTP 200)'
            : 'Normal')

        return {
          ...src,
          ...currentRecord,
          ...batchInfo,
          id: src.id || currentRecord.id || index + 1,
          domain: currentRecord.domain || dom,
          website_name: currentRecord.website_name || siteLabel,
          url: currentRecord.url || srcUrl,
          status: currentRecord.status || 'PASS — ARTICLES COLLECTED',
          new_articles: newArt,
          updated_articles: updArt,
          updated: updArt,
          duplicates: dupArt,
          applied_optimizations: optBadges,
          reason_summary: fallbackReason,
          last_run_time: currentRecord.last_updated_formatted || formatIST(currentRecord.finished_at || currentRecord.last_updated || currentRecord.started_at, true) || '—',
          duration: currentRecord.duration_formatted || (currentRecord.duration_seconds != null ? `${currentRecord.duration_seconds}s` : '—'),
          error_message: currentRecord.error_message || currentRecord.diagnostic_reason || fallbackReason,
          adapter_used: currentRecord.adapter_used || src.adapter || 'Generic Pipeline',
          is_historical: false,
        }
      }

      // If not in current run:
      let siteStatus = 'NOT YET EXECUTED'
      let diagnostic = `Scheduled for ${activeCurrentRun?.scheduled_time || 'upcoming slot'} (${batchInfo.batch_name}, ${batchInfo.site_timeout_sec}s budget)`
      if (isCurrentRunActive) {
        siteStatus = 'PENDING'
        diagnostic = `Queued in ${batchInfo.batch_name} (${batchInfo.site_timeout_sec}s budget)`
      } else if (isCurrentRunScheduled) {
        siteStatus = 'NOT YET EXECUTED'
        diagnostic = `Scheduled for ${activeCurrentRun?.scheduled_time || 'upcoming slot'} (${batchInfo.batch_name})`
      }

      const histLastRun = histRecord?.last_updated_formatted ||
        formatIST(histRecord?.finished_at || histRecord?.last_updated || histRecord?.started_at, true) || '—'

      return {
        ...src,
        ...batchInfo,
        id: src.id || index + 1,
        domain: dom,
        website_name: siteLabel,
        url: srcUrl,
        status: siteStatus,
        new_articles: 0,
        updated_articles: 0,
        updated: 0,
        duplicates: 0,
        applied_optimizations: optBadges,
        reason_summary: diagnostic,
        last_run_time: histLastRun,
        duration: '—',
        error_message: diagnostic,
        adapter_used: src.adapter || histRecord?.adapter_used || 'Generic Pipeline',
        is_historical: histLastRun !== '—',
        historical_run_id: histRecord?.run_id || null,
      }
    })
  }, [configuredSourcesList, activeCurrentRun, latestExecutedRun, dailyMonitor.data, healthSites.data, runningCrawl])

  // 6 Batch Cards for the currently inspected run (backend payload if ready, else client fallback)
  const activeRunBatches = useMemo(() => {
    if (Array.isArray(activeCurrentRun?.batches) && activeCurrentRun.batches.length === 6) {
      return activeCurrentRun.batches
    }
    return deriveClientBatchCards(rawWebsites)
  }, [activeCurrentRun, rawWebsites])

  // Current Run Ordered Metrics (Canonical Failed/Empty derived consistently with 6 Batch Cards)
  const runMetrics = useMemo(() => {
    const hasBatches = Array.isArray(activeRunBatches) && activeRunBatches.some((b) => Number(b.total_websites || 0) > 0)
    const canonicalFailedFromBatches = hasBatches
      ? activeRunBatches.reduce((acc, b) => acc + Number(b.failed_blocked || 0), 0)
      : (activeCurrentRun?.failed ?? activeCurrentRun?.failed_websites ?? 0)
    const canonicalEmptyFromBatches = hasBatches
      ? activeRunBatches.reduce((acc, b) => acc + Number(b.no_new_articles || 0), 0)
      : (activeCurrentRun?.empty ?? activeCurrentRun?.empty_websites ?? 0)
    const isolatedCatFFailed = hasBatches
      ? activeRunBatches
          .filter((b) => Number(b.batch_number) === 5)
          .reduce((acc, b) => acc + Number(b.failed_blocked || 0), 0)
      : (activeCurrentRun?.isolated_blocked_failed ?? 0)
    const actionableFailed = Math.max(0, canonicalFailedFromBatches - isolatedCatFFailed)
    const failedDetail =
      canonicalFailedFromBatches > 0
        ? `(${actionableFailed} actionable · ${isolatedCatFFailed} Cat F isolated)`
        : null

    return [
      { label: 'New Articles Inserted', value: activeCurrentRun?.new_articles_inserted ?? activeCurrentRun?.urls_matched ?? 0, color: '#10b981' },
      { label: 'Existing Articles Updated', value: activeCurrentRun?.existing_articles_updated ?? 0, color: '#06b6d4' },
      { label: 'Duplicate URLs Encountered', value: activeCurrentRun?.duplicate_urls_encountered ?? activeCurrentRun?.duplicates_skipped ?? 0, color: '#f59e0b' },
      { label: 'Failed Websites', value: canonicalFailedFromBatches, detail: failedDetail, color: '#ef4444' },
      { label: 'Empty Websites (0 matches)', value: canonicalEmptyFromBatches, color: '#94a3b8' },
      { label: 'Skipped Websites', value: activeCurrentRun?.skipped_websites ?? activeCurrentRun?.skipped ?? 0, color: '#64748b' },
    ]
  }, [activeCurrentRun, activeRunBatches])

  // Available adapters for filter dropdown
  const availableAdapters = useMemo(() => {
    const set = new Set()
    for (const w of rawWebsites) {
      if (w.adapter_used) set.add(w.adapter_used)
    }
    return ['All', ...Array.from(set).sort()]
  }, [rawWebsites])

  const filteredWebsites = useMemo(() => {
    let list = rawWebsites
    if (batchFilter !== null) {
      list = list.filter((w) => Number(w.batch_number) === Number(batchFilter))
    }
    if (websiteFilter !== 'All') {
      const target = websiteFilter.toUpperCase()
      if (target === 'PASS / COLLECTED' || target === 'COMPLETED') {
        list = list.filter((w) => ['PASS — ARTICLES COLLECTED', 'COMPLETED', 'SUCCESS', 'PARTIAL_SUCCESS', 'PARTIAL SUCCESS'].includes((w.status || '').toUpperCase()))
      } else if (target === 'NO NEW ARTICLES' || target === 'EMPTY') {
        list = list.filter((w) => ['NO_NEW_ARTICLES', 'EMPTY', 'STALE'].includes((w.status || '').toUpperCase()))
      } else if (target === 'FAILED') {
        list = list.filter((w) => ['FAILED', 'TIMEOUT', 'DNS_FAILURE', 'CONNECTION_FAILURE', 'ACCESS_RESTRICTED', 'VPN_ROUTE_UNAVAILABLE', 'VPN_ROUTE_UNVERIFIED', 'EXTRACTION_FAILED', 'PERSISTENCE_FAILED'].includes((w.status || '').toUpperCase()))
      } else if (target === 'NOT YET EXECUTED') {
        list = list.filter((w) => (w.status || '').toUpperCase() === 'NOT YET EXECUTED')
      } else {
        list = list.filter((w) => (w.status || '').toUpperCase() === target)
      }
    }
    if (adapterFilter !== 'All') {
      list = list.filter((w) => (w.adapter_used || 'Generic Pipeline') === adapterFilter)
    }
    if (websiteSearch.trim()) {
      const q = websiteSearch.trim().toLowerCase()
      list = list.filter((w) =>
        (w.domain && w.domain.toLowerCase().includes(q)) ||
        (w.website_name && w.website_name.toLowerCase().includes(q)) ||
        (w.name && w.name.toLowerCase().includes(q)) ||
        (w.adapter_used && w.adapter_used.toLowerCase().includes(q)) ||
        (w.reason_summary && w.reason_summary.toLowerCase().includes(q))
      )
    }
    return list
  }, [rawWebsites, batchFilter, websiteFilter, adapterFilter, websiteSearch])

  // Count per status for filter chips (reflects active batch selection if one is active)
  const filterCounts = useMemo(() => {
    const scope = batchFilter !== null ? rawWebsites.filter((w) => Number(w.batch_number) === Number(batchFilter)) : rawWebsites
    const counts = {
      All: scope.length,
      Running: 0,
      'Pass / Collected': 0,
      'No New Articles': 0,
      Failed: 0,
      Pending: 0,
      Skipped: 0,
      'Not Yet Executed': 0,
    }
    for (const w of scope) {
      const st = (w.status || '').toUpperCase()
      if (st === 'RUNNING') counts.Running++
      else if (st === 'PASS — ARTICLES COLLECTED' || st === 'COMPLETED' || st === 'SUCCESS' || st === 'PARTIAL_SUCCESS' || st === 'PARTIAL SUCCESS') counts['Pass / Collected']++
      else if (st === 'NO_NEW_ARTICLES' || st === 'EMPTY' || st === 'STALE') counts['No New Articles']++
      else if (['FAILED', 'TIMEOUT', 'DNS_FAILURE', 'CONNECTION_FAILURE', 'ACCESS_RESTRICTED', 'VPN_ROUTE_UNAVAILABLE', 'VPN_ROUTE_UNVERIFIED', 'EXTRACTION_FAILED', 'PERSISTENCE_FAILED'].includes(st)) counts.Failed++
      else if (st === 'PENDING') counts.Pending++
      else if (st === 'SKIPPED') counts.Skipped++
      else if (st === 'NOT YET EXECUTED') counts['Not Yet Executed']++
    }
    return counts
  }, [rawWebsites, batchFilter])

  // Export filtered websites to CSV
  const handleExportCSV = () => {
    if (!filteredWebsites.length) return
    const headers = ['#', 'Website Name', 'Domain', 'Batch', 'Time Limit (s)', 'Status', 'New Articles', 'Updated', 'Duplicates', 'Last Run Time IST', 'Duration', 'Reason & System Action', 'Applied Optimizations', 'Adapter']
    const rows = filteredWebsites.map((w, idx) => [
      idx + 1,
      `"${(w.website_name || w.name || w.domain || '').replace(/"/g, '""')}"`,
      `"${(w.domain || '').replace(/"/g, '""')}"`,
      `"${(w.batch_name || `Batch ${w.batch_number || 2}`).replace(/"/g, '""')}"`,
      w.site_timeout_sec ?? 120,
      `"${(w.status || '').replace(/"/g, '""')}"`,
      w.new_articles ?? 0,
      w.updated_articles ?? 0,
      w.duplicates ?? 0,
      `"${(w.latest_run_time || w.last_updated_formatted || '').replace(/"/g, '""')}"`,
      `"${(w.duration || w.duration_formatted || '—').replace(/"/g, '""')}"`,
      `"${(w.reason_summary || w.error_message || '').replace(/"/g, '""')}"`,
      `"${((w.applied_optimizations || []).join('; ')).replace(/"/g, '""')}"`,
      `"${(w.adapter_used || '').replace(/"/g, '""')}"`
    ])
    const csvContent = 'data:text/csv;charset=utf-8,' + [headers.join(','), ...rows.map(r => r.join(','))].join('\n')
    const encodedUri = encodeURI(csvContent)
    const link = document.createElement('a')
    link.setAttribute('href', encodedUri)
    link.setAttribute('download', `trusted_sources_websites_${new Date().toISOString().slice(0, 10)}.csv`)
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
  }

  const paginatedWebsites = useMemo(() => {
    const start = (websitePage - 1) * PAGE_SIZE
    return filteredWebsites.slice(start, start + PAGE_SIZE)
  }, [filteredWebsites, websitePage])

  const totalPages = Math.ceil(filteredWebsites.length / PAGE_SIZE) || 1

  // Default selected website to first item in filtered/raw websites if none selected yet
  const activeSelectedWebsite = useMemo(() => {
    if (selectedWebsite) {
      const fresh = rawWebsites.find((w) => w.domain === selectedWebsite.domain)
      return fresh || selectedWebsite
    }
    return paginatedWebsites[0] || rawWebsites[0] || null
  }, [selectedWebsite, rawWebsites, paginatedWebsites])

  // Live timer for active current run
  const isCurrentRunRunning = Boolean(runningCrawl) || activeCurrentRun?.status === 'RUNNING'
  let displayedDuration = activeCurrentRun?.total_execution_time || activeCurrentRun?.duration_formatted || '—'
  if (isCurrentRunRunning && activeCurrentRun?.actual_start_time) {
    const startMs = new Date(activeCurrentRun.actual_start_time).getTime()
    if (!isNaN(startMs)) {
      const diffSec = Math.max(0, Math.floor((now - startMs) / 1000))
      displayedDuration = formatDuration(diffSec)
    }
  }

  return (
    <section className="view-section active">
      {/* Action Feedback Banner */}
      {actionFeedback && (
        <div
          style={{
            padding: '10px 16px',
            marginBottom: '1rem',
            borderRadius: '8px',
            background:
              actionFeedback.type === 'success' ? 'rgba(16,185,129,0.15)' :
              actionFeedback.type === 'error' ? 'rgba(239,68,68,0.15)' :
              actionFeedback.type === 'warning' ? 'rgba(245,158,11,0.15)' :
              'rgba(6,182,212,0.15)',
            border: `1px solid ${
              actionFeedback.type === 'success' ? '#10b981' :
              actionFeedback.type === 'error' ? '#ef4444' :
              actionFeedback.type === 'warning' ? '#f59e0b' :
              '#06b6d4'
            }`,
            color: 'var(--text-bright, #fff)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            fontSize: '0.88rem',
          }}
        >
          <span>
            <i
              className={`fa-solid ${
                actionFeedback.type === 'success' ? 'fa-circle-check' :
                actionFeedback.type === 'error' ? 'fa-triangle-exclamation' :
                'fa-circle-info'
              }`}
              style={{ marginRight: '8px' }}
            />
            {actionFeedback.message}
          </span>
          <button className="btn btn-xs btn-outline" onClick={() => setActionFeedback(null)}>
            Dismiss
          </button>
        </div>
      )}

      {/* TOP HEADER: Timezone, Live Clock, System Status, Next Scheduled Run card, Functional Run Now button */}
      <div className="ts-top-header-banner">
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
            <span style={{ fontSize: '1.25rem', fontWeight: 700, color: 'var(--text-bright, #fff)' }}>
              <i className="fa-solid fa-clock-rotate-left" style={{ color: 'var(--accent-cyan, #06b6d4)', marginRight: '6px' }} />
              Trusted Sources Scraper
            </span>
            <div style={{
              fontSize: '0.75rem', padding: '3px 8px', borderRadius: '4px',
              background: 'rgba(6,182,212,0.12)', border: '1px solid rgba(6,182,212,0.3)', color: '#06b6d4', fontWeight: 600
            }}>
              Asia/Kolkata (IST)
            </div>
            <div style={{
              display: 'inline-flex', alignItems: 'center', gap: '6px', fontSize: '0.78rem',
              color: '#10b981', background: 'rgba(16,185,129,0.1)', padding: '3px 8px', borderRadius: '4px', border: '1px solid rgba(16,185,129,0.25)'
            }}>
              <span className="hourly-status-dot hourly-dot-completed" style={{ width: 7, height: 7, borderRadius: '50%' }} />
              System Operational
            </div>
          </div>
          <div style={{ fontSize: '0.95rem', fontWeight: 600, color: 'var(--text-bright, #fff)', marginTop: '4px' }}>
            Current IST Time: <span style={{ color: 'var(--accent-cyan, #06b6d4)' }}>{liveClockString}</span>
          </div>
        </div>

        <div style={{ display: 'flex', gap: '1rem', alignItems: 'center', flexWrap: 'wrap' }}>
          {/* Next Scheduled Run Card */}
          <div className="ts-next-run-card">
            <i className="fa-solid fa-calendar-check" style={{ fontSize: '1.25rem', color: 'var(--accent-cyan, #06b6d4)' }} />
            <div>
              <div style={{ fontSize: '0.72rem', color: 'var(--text-muted, #94a3b8)', textTransform: 'uppercase', letterSpacing: '0.5px' }}>
                Next Scheduled Run ({scheduleInfo.cadence || 'Every 8 hours (Asia/Kolkata)'})
              </div>
              <div style={{ fontSize: '0.92rem', fontWeight: 700, color: 'var(--text-bright, #fff)' }}>
                {scheduleInfo.next_run ? formatIST(scheduleInfo.next_run, false) : (scheduleInfo.next_run_ist || 'Calculating...')}
                {nextRunCountdown && (
                  <span style={{ fontSize: '0.75rem', fontWeight: 500, color: 'var(--accent-amber, #f59e0b)', marginLeft: '8px' }}>
                    ({nextRunCountdown})
                  </span>
                )}
              </div>
            </div>
          </div>

          {/* Functional Run Now Button */}
          <button
            type="button"
            className="btn btn-primary"
            onClick={handleRunNow}
            disabled={triggeringRun || isCurrentRunRunning}
            title={isCurrentRunRunning ? 'A crawl is currently in progress' : 'Trigger an immediate crawl without corrupting scheduled slot times'}
            style={{ fontWeight: 600, padding: '0.6rem 1.1rem', display: 'inline-flex', alignItems: 'center', gap: '8px' }}
          >
            <i className={`fa-solid ${triggeringRun ? 'fa-spinner fa-spin' : isCurrentRunRunning ? 'fa-spinner fa-spin' : 'fa-play'}`} />
            {triggeringRun ? 'Triggering...' : isCurrentRunRunning ? 'Crawl Running' : 'Run Now'}
          </button>

          {/* Stop Run Button (Visible only when crawl is active) */}
          {isCurrentRunRunning && (
            <button
              type="button"
              className="btn btn-outline"
              onClick={handleStopRun}
              disabled={stoppingRun}
              style={{
                borderColor: 'rgba(239, 68, 68, 0.5)',
                color: '#ef4444',
                fontWeight: 600,
                padding: '0.6rem 1rem',
                display: 'inline-flex',
                alignItems: 'center',
                gap: '6px',
              }}
              title="Stop the currently executing crawl"
            >
              <i className={`fa-solid ${stoppingRun ? 'fa-spinner fa-spin' : 'fa-stop'}`} />
              {stoppingRun ? 'Stopping...' : 'Stop Run'}
            </button>
          )}
        </div>
      </div>

      {/* SECTION 1: Exact Three Summary Cards */}
      <div className="ts-three-summary-cards">
        {/* 1. Sources Enabled */}
        <StatCard
          icon="fa-link"
          bg="bg-cyan"
          label="Sources Enabled"
          value={summarySourcesEnabled}
          loading={overview.loading && !overview.data}
          onClick={() => navigate('/ts/sources/urls')}
          style={{ cursor: 'pointer' }}
          title="Click to view configured sources"
        />
        {/* 2. Total Articles Collected Today */}
        <StatCard
          icon="fa-calendar-day"
          bg="bg-amber"
          label="Total Articles Collected Today"
          value={
            isTodayDataUnavailable
              ? 'Offline / Syncing'
              : summaryTodayArticles != null
              ? summaryTodayArticles.toLocaleString()
              : (overview.loading ? '--' : '0')
          }
          loading={overview.loading && !overview.data && !isTodayDataUnavailable}
          onClick={() => setNewInsertionsModalOpen(true)}
          style={{ cursor: 'pointer' }}
          title={isTodayDataUnavailable ? 'Remote DB unreachable — articles buffering locally' : "Click to view today's qualifying new insertions breakdown across runs"}
        />
        {/* 3. Total Unique Articles */}
        <StatCard
          icon="fa-database"
          bg="bg-violet"
          label="Total Unique Articles"
          value={
            isPostgresUnavailable
              ? 'PostgreSQL Offline'
              : totalArticlesInDb != null
              ? totalArticlesInDb.toLocaleString()
              : (overview.loading ? '--' : '0')
          }
          loading={overview.loading && !overview.data && !isPostgresUnavailable}
          onClick={() => setArticlesModalOpen(true)}
          style={{ cursor: 'pointer' }}
          title={isPostgresUnavailable ? 'Authoritative PostgreSQL unreachable (10.10.116.215:13355) — Click for status' : "Click to view authoritative PostgreSQL article repository breakdown"}
        />
      </div>

      {/* SECTION 1B: Collapsible Client Transparency & System Optimizations Banner */}
      <SystemOptimizationsBanner
        optimizations={dailyMonitor.data?.system_optimizations}
        sourcesList={configuredSourcesList}
      />

      {/* SECTION 2: Dynamic 8-Hour Continuous Schedule & Current Run Telemetry */}
      <div className="content-card" style={{ marginTop: '1.25rem' }}>
        <div className="card-header border-bottom" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '1rem 1.25rem', flexWrap: 'wrap', gap: '0.75rem' }}>
          <div>
            <h2 style={{ margin: 0, fontSize: '1.25rem', display: 'flex', alignItems: 'center', gap: '8px' }}>
              <i className="fa-solid fa-timeline" style={{ color: 'var(--accent-cyan, #06b6d4)' }} />
              Dynamic {scheduleInfo.interval_hours || 8}-Hour Continuous Schedule
            </h2>
            <div className="text-muted" style={{ fontSize: '0.82rem', marginTop: '2px' }}>
              {scheduleInfo.timezone || 'Asia/Kolkata'} (IST) • Continuous {scheduleInfo.interval_hours || 8}-hour interval
              {slots.filter((s) => s.is_scheduled_slot).length > 0 && (
                <> • {slots.filter((s) => s.is_scheduled_slot).map((s) => s.scheduled_time).join(' • ')}</>
              )}
            </div>
          </div>
          <button
            className="btn btn-sm btn-outline"
            onClick={handleRefreshAll}
            disabled={(!dailyMonitor.data && dailyMonitor.loading) || (!overview.data && overview.loading)}
            title="Refresh dashboard metrics (auto-refreshes every 6s)"
          >
            <i className={`fa-solid fa-arrows-rotate ${(dailyMonitor.isFetching || overview.isFetching) ? 'fa-spin' : ''}`} /> Refresh
          </button>
        </div>

        {/* Live 8-Hour Cycle & Current Run Status Strip */}
        <div style={{ padding: '1rem 1.25rem', borderBottom: '1px solid var(--border-subtle, rgba(255,255,255,0.08))', background: 'rgba(15, 23, 42, 0.35)' }}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(175px, 1fr))', gap: '0.75rem' }}>
            <div style={{ background: 'rgba(255,255,255,0.02)', padding: '0.65rem 0.85rem', borderRadius: '6px', border: '1px solid var(--border-subtle, rgba(255,255,255,0.08))' }}>
              <div style={{ fontSize: '0.7rem', color: 'var(--text-muted, #94a3b8)', textTransform: 'uppercase', letterSpacing: '0.4px' }}>Current Run Start Time</div>
              <div style={{ fontSize: '0.88rem', fontWeight: 700, color: 'var(--text-bright, #fff)', marginTop: '3px' }}>
                {activeCurrentRun?.actual_start_time
                  ? formatIST(activeCurrentRun.actual_start_time, true)
                  : (dailyMonitor.data?.current_run_summary?.current_run_start_formatted || '—')}
              </div>
            </div>
            <div style={{ background: 'rgba(255,255,255,0.02)', padding: '0.65rem 0.85rem', borderRadius: '6px', border: '1px solid var(--border-subtle, rgba(255,255,255,0.08))' }}>
              <div style={{ fontSize: '0.7rem', color: 'var(--text-muted, #94a3b8)', textTransform: 'uppercase', letterSpacing: '0.4px' }}>Current Run End Time</div>
              <div style={{ fontSize: '0.88rem', fontWeight: 700, color: isCurrentRunRunning ? 'var(--accent-cyan, #06b6d4)' : 'var(--text-bright, #fff)', marginTop: '3px' }}>
                {activeCurrentRun?.actual_finish_time
                  ? formatIST(activeCurrentRun.actual_finish_time, true)
                  : (isCurrentRunRunning ? `In Progress (${displayedDuration})` : (dailyMonitor.data?.current_run_summary?.current_run_end_formatted || '—'))}
              </div>
            </div>
            <div style={{ background: 'rgba(255,255,255,0.02)', padding: '0.65rem 0.85rem', borderRadius: '6px', border: '1px solid var(--border-subtle, rgba(255,255,255,0.08))' }}>
              <div style={{ fontSize: '0.7rem', color: 'var(--text-muted, #94a3b8)', textTransform: 'uppercase', letterSpacing: '0.4px' }}>Next Scheduled Run</div>
              <div style={{ fontSize: '0.88rem', fontWeight: 700, color: 'var(--text-bright, #fff)', marginTop: '3px' }}>
                {scheduleInfo.next_run ? formatIST(scheduleInfo.next_run, false) : (scheduleInfo.next_run_ist || '—')}
              </div>
            </div>
            <div style={{ background: 'rgba(255,255,255,0.02)', padding: '0.65rem 0.85rem', borderRadius: '6px', border: '1px solid var(--border-subtle, rgba(255,255,255,0.08))' }}>
              <div style={{ fontSize: '0.7rem', color: 'var(--text-muted, #94a3b8)', textTransform: 'uppercase', letterSpacing: '0.4px' }}>Remaining Time</div>
              <div style={{ fontSize: '0.88rem', fontWeight: 700, color: 'var(--accent-amber, #f59e0b)', marginTop: '3px', fontVariantNumeric: 'tabular-nums' }}>
                {nextRunCountdown || '—'}
              </div>
            </div>
            <div style={{ background: 'rgba(255,255,255,0.02)', padding: '0.65rem 0.85rem', borderRadius: '6px', border: '1px solid var(--border-subtle, rgba(255,255,255,0.08))' }}>
              <div style={{ fontSize: '0.7rem', color: 'var(--text-muted, #94a3b8)', textTransform: 'uppercase', letterSpacing: '0.4px' }}>Run Status</div>
              <div style={{ marginTop: '4px', display: 'flex', alignItems: 'center', gap: '8px' }}>
                <StatusChip status={activeCurrentRun?.status || dailyMonitor.data?.current_run_summary?.run_status || (scheduleInfo.active ? 'SCHEDULED' : 'PAUSED')} />
                {activeCurrentRun?.progress_percent != null && isCurrentRunRunning && (
                  <span style={{ fontSize: '0.76rem', color: 'var(--text-muted, #94a3b8)' }}>{activeCurrentRun.progress_percent}%</span>
                )}
              </div>
            </div>
            <div style={{ background: 'rgba(255,255,255,0.02)', padding: '0.65rem 0.85rem', borderRadius: '6px', border: '1px solid var(--border-subtle, rgba(255,255,255,0.08))' }}>
              <div style={{ fontSize: '0.7rem', color: 'var(--text-muted, #94a3b8)', textTransform: 'uppercase', letterSpacing: '0.4px' }}>Schedule Interval</div>
              <div style={{ fontSize: '0.88rem', fontWeight: 700, color: '#10b981', marginTop: '3px' }}>
                Every {scheduleInfo.interval_hours || 8} hours ({scheduleInfo.timezone || 'Asia/Kolkata'})
              </div>
            </div>
          </div>

          {/* Current Run Ordered Article & Site Telemetry */}
          {activeCurrentRun && (
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.75rem 1.5rem', marginTop: '0.75rem', paddingTop: '0.65rem', borderTop: '1px dashed rgba(255,255,255,0.07)', fontSize: '0.78rem' }}>
              {runMetrics.map((m) => (
                <div key={m.label} style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                  <span style={{ color: 'var(--text-muted, #94a3b8)' }}>{m.label}:</span>
                  <strong style={{ color: m.color }}>{Number(m.value || 0).toLocaleString()}</strong>
                  {m.detail && (
                    <span style={{ fontSize: '0.72rem', color: 'var(--text-muted, #94a3b8)' }}>{m.detail}</span>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="card-body" style={{ padding: '1.25rem' }}>
          <div className="ts-daily-schedule-grid">
            {slots.map((slot, idx) => {
              const sKey = getSlotKey(slot, idx)
              const activeKey = activeCurrentRun ? getSlotKey(activeCurrentRun, slots.indexOf(activeCurrentRun)) : null
              const isSelected = activeKey === sKey || focusedSlotKey === sKey
              const isRunning = slot.status === 'RUNNING'
              const isNextUpcoming = idx === nextUpcomingSlotIndex && slot.status !== 'COMPLETED' && !isRunning

              let badgeStatus = 'pending'
              let displayLabel = slot.status || 'SCHEDULED'
              if (slot.status === 'COMPLETED') badgeStatus = 'completed'
              else if (isRunning) badgeStatus = 'processing'
              else if (slot.status === 'PARTIAL SUCCESS') badgeStatus = 'stopped'
              else if (slot.status === 'FAILED') badgeStatus = 'failed'
              else if (slot.status === 'DEFERRED') {
                badgeStatus = 'stopped'
                displayLabel = 'DEFERRED'
              }
              else if (slot.status === 'MISSED' || slot.status === 'NOT EXECUTED') {
                badgeStatus = 'skipped'
                displayLabel = slot.status === 'MISSED' ? 'MISSED' : 'NOT EXECUTED'
              }
              else if (slot.status === 'PAUSED') {
                badgeStatus = 'stopped'
                displayLabel = 'PAUSED'
              }
              else if (slot.status === 'SCHEDULED' || slot.status === 'PENDING') {
                if (!scheduleInfo.active) {
                  badgeStatus = 'stopped'
                  displayLabel = 'PAUSED'
                } else if (isNextUpcoming) {
                  badgeStatus = 'processing'
                  displayLabel = 'NEXT UP'
                } else {
                  badgeStatus = 'pending'
                  displayLabel = 'SCHEDULED'
                }
              }

              const hasExecutedData = Boolean(
                slot.run_id &&
                (slot.actual_start_time || (slot.actual_start_formatted && slot.actual_start_formatted !== '—'))
              )

              return (
                <div
                  key={sKey}
                  className={`ts-slot-card ${isSelected ? 'active-slot' : ''} ${isNextUpcoming ? 'next-upcoming-slot' : ''}`}
                  onClick={() => {
                    setFocusedSlotKey(sKey)
                    setBatchFilter(null)
                    setWebsitePage(1)
                  }}
                  title={`Click to load metrics, 6 batch cards & websites for ${slot.scheduled_time}`}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '6px' }}>
                    <span style={{ fontWeight: 700, fontSize: '0.95rem', color: isSelected ? 'var(--accent-cyan)' : 'inherit' }}>
                      {slot.scheduled_time}
                    </span>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                      {isSelected && (
                        <span style={{
                          fontSize: '0.62rem', fontWeight: 700, padding: '1px 6px', borderRadius: '999px',
                          background: 'rgba(6,182,212,0.2)', color: '#22d3ee',
                          border: '1px solid rgba(6,182,212,0.45)', letterSpacing: '0.3px',
                        }}>
                          SELECTED
                        </span>
                      )}
                      {isRunning && (
                        <span className="hourly-status-dot hourly-dot-running" style={{ width: 8, height: 8, borderRadius: '50%' }} />
                      )}
                    </div>
                  </div>

                  <div>
                    <Badge status={badgeStatus} label={displayLabel} />
                  </div>

                  {hasExecutedData || isRunning ? (
                    <div style={{
                      background: 'rgba(0,0,0,0.25)', padding: '8px 10px', borderRadius: '4px',
                      fontSize: '0.75rem', display: 'flex', flexDirection: 'column', gap: '4px', marginTop: 'auto',
                      minHeight: '115px', justifyContent: 'space-between'
                    }}>
                      <div style={{ display: 'flex', flexDirection: 'column', gap: '3px' }}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                          <span className="text-muted">Start:</span>
                          <span style={{ whiteSpace: 'nowrap', fontVariantNumeric: 'tabular-nums' }}>
                            {formatSlotTimestamp(slot.actual_start_formatted)}
                          </span>
                        </div>
                        {slot.actual_finish_formatted && slot.actual_finish_formatted !== '—' && (
                          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                            <span className="text-muted">End:</span>
                            <span style={{ whiteSpace: 'nowrap', fontVariantNumeric: 'tabular-nums' }}>
                              {formatSlotTimestamp(slot.actual_finish_formatted)}
                            </span>
                          </div>
                        )}
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                          <span className="text-muted">New Articles:</span>
                          <strong style={{ color: (slot.new_articles_inserted || 0) > 0 ? '#10b981' : 'inherit' }}>
                            {slot.new_articles_inserted ?? 0}
                          </strong>
                        </div>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                          <span className="text-muted">Duration:</span>
                          <span>{slot.total_execution_time || slot.duration_formatted || '—'}</span>
                        </div>
                      </div>
                      {slot.run_id && (
                        <button
                          type="button"
                          className="btn btn-xs btn-outline"
                          onClick={(e) => {
                            e.stopPropagation()
                            navigate(`/ts/sources/pipelines/${slot.run_id}`)
                          }}
                          style={{
                            marginTop: '6px', fontSize: '0.72rem', padding: '3px 8px', width: '100%',
                            borderColor: 'rgba(255,255,255,0.18)', display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '4px'
                          }}
                          title="Click to view full pipeline run details"
                        >
                          <span>Run Details</span>
                          <i className="fa-solid fa-arrow-right" style={{ fontSize: '0.68rem' }} />
                        </button>
                      )}
                    </div>
                  ) : (
                    <div style={{
                      background: 'rgba(0,0,0,0.2)', padding: '12px 10px', borderRadius: '4px',
                      fontSize: '0.75rem', display: 'flex', flexDirection: 'column', gap: '8px', marginTop: 'auto',
                      minHeight: '115px', justifyContent: 'center'
                    }}>
                      {scheduleInfo.active ? (
                        <>
                          <div style={{ display: 'flex', alignItems: 'center', gap: '6px', color: 'var(--accent-cyan, #06b6d4)', fontWeight: 500 }}>
                            <i className="fa-solid fa-clock" style={{ fontSize: '0.85rem' }} />
                            <span>Automatic crawl scheduled</span>
                          </div>
                          <div style={{ fontSize: '0.73rem', color: 'var(--text-muted, #94a3b8)', lineHeight: 1.4 }}>
                            Scheduled for {slot.scheduled_time}. Automatic incremental crawl will dispatch at this slot.
                          </div>
                        </>
                      ) : (
                        <>
                          <div style={{ display: 'flex', alignItems: 'center', gap: '6px', color: '#f59e0b', fontWeight: 500 }}>
                            <i className="fa-solid fa-circle-pause" style={{ fontSize: '0.85rem' }} />
                            <span>Automatic crawling is paused</span>
                          </div>
                          <div style={{ fontSize: '0.73rem', color: 'var(--text-muted, #94a3b8)', lineHeight: 1.4 }}>
                            Scheduled for {slot.scheduled_time}. Crawls will execute when schedule is enabled.
                          </div>
                        </>
                      )}
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        </div>
      </div>

      {/* SECTION 2B: 6 Visual Batch Cards Directly Below Selected Run */}
      <BatchExecutionGrid
        batches={activeRunBatches}
        totalWebsites={rawWebsites.length}
        selectedBatchNumber={batchFilter}
        onSelectBatch={(bnum) => {
          setBatchFilter(bnum)
          setWebsitePage(1)
        }}
        runLabel={activeCurrentRun?.scheduled_time}
        runId={activeCurrentRun?.run_id}
      />

      {/* PRIMARY OPERATIONAL AREA: Two Columns (Website Execution Details Table on left, Website Details Panel on right) */}
      <div className="ts-two-col-grid" style={{ marginBottom: '2rem' }}>
        {/* Left Column: Website Execution Details */}
        <div className="content-card" style={{ display: 'flex', flexDirection: 'column' }}>
          <div className="card-header border-bottom" style={{ padding: '1rem 1.25rem' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px' }}>
              <div>
                <h2 style={{ margin: 0, fontSize: '1.15rem', display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                  <i className="fa-solid fa-list-check" style={{ color: 'var(--accent-cyan, #06b6d4)' }} />
                  Website Execution Details ({configuredSourcesCount} Websites)
                  {batchFilter !== null && (
                    <span style={{
                      fontSize: '0.72rem', fontWeight: 700, padding: '2px 8px', borderRadius: '999px',
                      background: 'rgba(6,182,212,0.16)', color: '#22d3ee',
                      border: '1px solid rgba(6,182,212,0.4)', display: 'inline-flex', alignItems: 'center', gap: '5px',
                    }}>
                      {BATCH_META_BY_NUM[batchFilter]?.name || `Batch ${batchFilter}`}
                      <button
                        type="button"
                        onClick={() => { setBatchFilter(null); setWebsitePage(1) }}
                        style={{ background: 'none', border: 'none', color: '#22d3ee', cursor: 'pointer', padding: 0, lineHeight: 1 }}
                        title="Clear batch filter"
                      >
                        ×
                      </button>
                    </span>
                  )}
                </h2>
                <div className="text-muted" style={{ fontSize: '0.78rem', marginTop: '2px' }}>
                  {isCurrentRunRunning && focusedSlotKey === null
                    ? `Showing ${filteredWebsites.length} of ${rawWebsites.length} websites for active crawl (${activeCurrentRun?.scheduled_time || '—'})`
                    : focusedSlotKey !== null
                    ? `Showing ${filteredWebsites.length} of ${rawWebsites.length} websites for selected slot (${activeCurrentRun?.scheduled_time || '—'})`
                    : `Showing ${filteredWebsites.length} of ${rawWebsites.length} configured websites (${activeCurrentRun?.scheduled_time || 'Latest Crawl'})`}
                </div>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                <button
                  type="button"
                  className="btn btn-xs btn-outline"
                  onClick={handleExportCSV}
                  title="Export filtered websites list to CSV"
                  style={{ display: 'inline-flex', alignItems: 'center', gap: '5px', fontSize: '0.75rem' }}
                >
                  <i className="fa-solid fa-file-csv" style={{ color: 'var(--accent-cyan)' }} />
                  Export CSV
                </button>
                <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '0.75rem', color: 'var(--text-muted)' }}>
                  <i className={`fa-solid fa-arrows-rotate ${dailyMonitor.isFetching ? 'fa-spin' : ''}`} style={{ color: 'var(--accent-cyan)' }} />
                  <span>Auto-refresh (6s)</span>
                </div>
              </div>
            </div>

            {/* Filter Bar & Search */}
            <div style={{ display: 'flex', gap: '0.65rem', marginTop: '10px', flexWrap: 'wrap', alignItems: 'center' }}>
              <input
                type="text"
                className="form-control"
                placeholder="Search domain, name, reason..."
                value={websiteSearch}
                onChange={(e) => {
                  setWebsiteSearch(e.target.value)
                  setWebsitePage(1)
                }}
                style={{ maxWidth: '210px', fontSize: '0.78rem', padding: '4px 8px' }}
              />

              {/* Batch Filter Dropdown */}
              <select
                className="form-control"
                value={batchFilter === null ? 'ALL' : String(batchFilter)}
                onChange={(e) => {
                  const val = e.target.value
                  setBatchFilter(val === 'ALL' ? null : Number(val))
                  setWebsitePage(1)
                }}
                style={{ maxWidth: '185px', fontSize: '0.78rem', padding: '4px 8px' }}
                title="Filter by Smart Execution Batch (1–6)"
              >
                <option value="ALL">All 6 Batches ({rawWebsites.length})</option>
                {[1, 2, 3, 4, 5, 6].map((bn) => (
                  <option key={bn} value={String(bn)}>
                    {BATCH_META_BY_NUM[bn].name}
                  </option>
                ))}
              </select>

              {/* Adapter Filter Dropdown */}
              <select
                className="form-control"
                value={adapterFilter}
                onChange={(e) => {
                  setAdapterFilter(e.target.value)
                  setWebsitePage(1)
                }}
                style={{ maxWidth: '150px', fontSize: '0.78rem', padding: '4px 8px' }}
                title="Filter by website extraction adapter"
              >
                {availableAdapters.map((adp) => (
                  <option key={adp} value={adp}>
                    {adp === 'All' ? 'All Adapters' : adp}
                  </option>
                ))}
              </select>

              {/* Status Filter Buttons */}
              <div style={{ display: 'flex', gap: '4px', flexWrap: 'wrap' }}>
                {['All', 'Running', 'Pass / Collected', 'No New Articles', 'Failed', 'Pending', 'Skipped', 'Not Yet Executed'].map((st) => (
                  <button
                    key={st}
                    type="button"
                    className={`btn btn-xs ${websiteFilter === st ? 'btn-primary' : 'btn-outline'}`}
                    onClick={() => {
                      setWebsiteFilter(st)
                      setWebsitePage(1)
                    }}
                    style={{ fontSize: '0.72rem', padding: '2px 8px' }}
                  >
                    {st} ({filterCounts[st] ?? 0})
                  </button>
                ))}
              </div>
            </div>
          </div>

          <div className="card-body p-0" style={{ overflowX: 'auto', flex: 1 }}>
            <table className="table mb-0" style={{ width: '100%', fontSize: '0.79rem' }}>
              <thead>
                <tr style={{ background: 'var(--bg-subtle, rgba(0,0,0,0.25))' }}>
                  <th style={{ padding: '8px 8px', width: '30px' }}>#</th>
                  <th style={{ padding: '8px 8px' }}>Website</th>
                  <th style={{ padding: '8px 8px' }}>Batch</th>
                  <th style={{ padding: '8px 8px' }}>Status</th>
                  <th style={{ padding: '8px 8px', whiteSpace: 'nowrap' }}>Time / Limit</th>
                  <th style={{ padding: '8px 6px', textAlign: 'right' }}>New</th>
                  <th style={{ padding: '8px 6px', textAlign: 'right' }}>Upd</th>
                  <th style={{ padding: '8px 6px', textAlign: 'right' }}>Dup</th>
                  <th style={{ padding: '8px 8px' }}>Last Run (IST)</th>
                  <th style={{ padding: '8px 8px', minWidth: '220px' }}>Reason &amp; System Action</th>
                  <th style={{ padding: '8px 8px', textAlign: 'center', width: '75px' }}>Actions</th>
                </tr>
              </thead>
              <tbody>
                {paginatedWebsites.length === 0 ? (
                  <tr>
                    <td colSpan={11} className="text-center py-4 text-muted">
                      No websites found matching filter.
                    </td>
                  </tr>
                ) : (
                  paginatedWebsites.map((w, idx) => {
                    const rowNumber = (websitePage - 1) * PAGE_SIZE + idx + 1
                    const isSelected = activeSelectedWebsite?.domain === w.domain
                    const bMeta = BATCH_META_BY_NUM[w.batch_number] || BATCH_META_BY_NUM[2]
                    const durDisplay = w.duration || w.duration_formatted || (w.duration_seconds != null ? `${w.duration_seconds}s` : '—')
                    const tLim = w.site_timeout_sec || bMeta.timeout
                    const isNearTimeout = w.duration_seconds != null && w.duration_seconds >= tLim * 0.85
                    const reasonText = w.reason_summary || w.error_message || (w.status === 'NOT YET EXECUTED' ? 'Scheduled' : 'Normal')
                    const opts = Array.isArray(w.applied_optimizations) ? w.applied_optimizations : []

                    return (
                      <tr
                        key={w.domain || idx}
                        className={isSelected ? 'selected-website-row' : ''}
                        onClick={() => setSelectedWebsite(w)}
                        style={{ cursor: 'pointer' }}
                        title="Click to inspect website details in right panel"
                      >
                        <td style={{ padding: '8px 8px', color: 'var(--text-muted)' }}>{rowNumber}</td>
                        <td style={{ padding: '8px 8px' }}>
                          <div
                            onClick={(e) => { e.stopPropagation(); setSelectedWebsite(w); setSelectedSiteDetails(w); }}
                            style={{ fontWeight: 600, cursor: 'pointer', color: 'var(--text-bright)', textDecoration: 'underline', textUnderlineOffset: '2px' }}
                            title="Click to view full site execution details modal"
                          >
                            {w.website_name || w.name || w.domain}
                          </div>
                          <code
                            onClick={(e) => { e.stopPropagation(); setSelectedWebsite(w); setSelectedSiteDetails(w); }}
                            style={{ cursor: 'pointer', color: 'var(--accent-cyan)', fontSize: '0.72rem' }}
                          >
                            {w.domain}
                          </code>
                        </td>
                        <td style={{ padding: '8px 8px' }}>
                          <span
                            className="ts-batch-pill"
                            style={{ background: bMeta.bg, color: bMeta.color, border: `1px solid ${bMeta.color}44` }}
                            title={`${bMeta.name} (Max ${tLim}s)`}
                          >
                            {bMeta.short}
                          </span>
                        </td>
                        <td style={{ padding: '8px 8px' }}>
                          <StatusChip status={w.status} />
                        </td>
                        <td style={{ padding: '8px 8px', whiteSpace: 'nowrap', fontVariantNumeric: 'tabular-nums' }}>
                          <strong style={{ color: isNearTimeout ? '#f59e0b' : 'inherit' }}>{durDisplay}</strong>
                          <span className="text-muted" style={{ fontSize: '0.72rem' }}> / {tLim}s</span>
                        </td>
                        <td style={{ padding: '8px 6px', textAlign: 'right', fontWeight: 600, color: (w.new_articles || 0) > 0 ? '#10b981' : 'inherit' }}>
                          {w.new_articles ?? 0}
                        </td>
                        <td style={{ padding: '8px 6px', textAlign: 'right', color: (w.updated_articles || 0) > 0 ? '#06b6d4' : 'inherit' }}>
                          {w.updated_articles ?? 0}
                        </td>
                        <td style={{ padding: '8px 6px', textAlign: 'right', color: (w.duplicates || 0) > 0 ? '#f59e0b' : 'inherit' }}>
                          {w.duplicates ?? 0}
                        </td>
                        <td style={{ padding: '8px 8px', fontSize: '0.73rem', color: 'var(--text-muted)' }}>
                          {w.latest_run_time || w.last_updated_formatted || formatIST(w.last_updated, true) || '—'}
                        </td>
                        <td style={{ padding: '8px 8px', maxWidth: '280px' }}>
                          <div
                            style={{
                              fontSize: '0.74rem',
                              color: ['FAILED', 'TIMEOUT', 'DNS_FAILURE', 'CONNECTION_FAILURE', 'ACCESS_RESTRICTED', 'EXTRACTION_FAILED'].includes((w.status || '').toUpperCase())
                                ? '#fca5a5'
                                : 'var(--text-normal, #cbd5e1)',
                              lineHeight: 1.35,
                            }}
                            title={w.error_message || reasonText}
                          >
                            {reasonText}
                          </div>
                          {opts.length > 0 && (
                            <div style={{ display: 'flex', gap: '4px', flexWrap: 'wrap', marginTop: '4px' }}>
                              {opts.map((opt) => (
                                <span key={opt} className={fixBadgeClass(opt)}>{opt}</span>
                              ))}
                            </div>
                          )}
                        </td>
                        <td style={{ padding: '8px 8px', textAlign: 'center' }}>
                          <div style={{ display: 'inline-flex', gap: '4px', alignItems: 'center' }}>
                            <button
                              type="button"
                              className="btn btn-xs btn-outline"
                              onClick={(e) => {
                                e.stopPropagation()
                                setSelectedWebsite(w)
                                setSelectedSiteDetails(w)
                              }}
                              title="Inspect full details"
                              style={{ padding: '2px 5px' }}
                            >
                              <i className="fa-solid fa-circle-info" style={{ color: 'var(--accent-cyan)' }} />
                            </button>
                            {w.url && (
                              <a
                                href={w.url}
                                target="_blank"
                                rel="noreferrer"
                                onClick={(e) => e.stopPropagation()}
                                className="btn btn-xs btn-outline"
                                title="Open source URL in new tab"
                                style={{ padding: '2px 5px', color: 'var(--text-muted)' }}
                              >
                                <i className="fa-solid fa-arrow-up-right-from-square" />
                              </a>
                            )}
                          </div>
                        </td>
                      </tr>
                    )
                  })
                )}
              </tbody>
            </table>

            {/* Pagination controls */}
            {totalPages > 1 && (
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '8px 12px', borderTop: '1px solid var(--border-subtle)', fontSize: '0.78rem' }}>
                <span className="text-muted">
                  Page {websitePage} of {totalPages} ({filteredWebsites.length} total)
                </span>
                <div style={{ display: 'flex', gap: '4px' }}>
                  <button
                    className="btn btn-xs btn-outline"
                    disabled={websitePage <= 1}
                    onClick={() => setWebsitePage((p) => Math.max(1, p - 1))}
                  >
                    Previous
                  </button>
                  <button
                    className="btn btn-xs btn-outline"
                    disabled={websitePage >= totalPages}
                    onClick={() => setWebsitePage((p) => Math.min(totalPages, p + 1))}
                  >
                    Next
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Right Column: Website Details (Synchronized with selected website, 4 tabs) */}
        <div className="content-card" style={{ display: 'flex', flexDirection: 'column' }}>
          <div className="card-header border-bottom" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '1rem 1.25rem' }}>
            <div>
              <h2 style={{ margin: 0, fontSize: '1.15rem', display: 'flex', alignItems: 'center', gap: '8px' }}>
                <i className="fa-solid fa-globe" style={{ color: 'var(--accent-cyan, #06b6d4)' }} />
                Website Details
              </h2>
              <div className="text-muted" style={{ fontSize: '0.78rem', marginTop: '2px' }}>
                {activeSelectedWebsite ? `Inspecting: ${activeSelectedWebsite.domain}` : 'Select a website from the table on the left'}
              </div>
            </div>
            {activeSelectedWebsite && (
              <StatusChip status={activeSelectedWebsite.status} />
            )}
          </div>

          {/* 4 Tabs Bar */}
          <div className="ts-tabs-bar">
            {[
              { id: 'summary', label: 'Summary', icon: 'fa-chart-pie' },
              { id: 'execution', label: 'Execution Details', icon: 'fa-list-ol' },
              { id: 'logs', label: 'Logs', icon: 'fa-terminal' },
              { id: 'vpn', label: 'VPN / Network', icon: 'fa-network-wired' },
            ].map((tab) => (
              <button
                key={tab.id}
                type="button"
                className={`ts-tab-btn ${activeDetailTab === tab.id ? 'active' : ''}`}
                onClick={() => setActiveDetailTab(tab.id)}
              >
                <i className={`fa-solid ${tab.icon}`} />
                {tab.label}
              </button>
            ))}
          </div>

          <div className="card-body" style={{ padding: '1.25rem', display: 'flex', flexDirection: 'column', gap: '1rem', flex: 1 }}>
            {!activeSelectedWebsite ? (
              <div className="text-center py-5 text-muted" style={{ margin: 'auto' }}>
                <i className="fa-solid fa-arrow-pointer" style={{ fontSize: '1.75rem', marginBottom: '8px', color: 'var(--text-muted)' }} /><br />
                Select any website from the execution details table on the left to inspect its parameters, scrape outcomes, and status diagnostics.
              </div>
            ) : (
              <>
                {/* Header Banner */}
                <div style={{
                  padding: '12px 14px', borderRadius: '8px',
                  background: 'rgba(6,182,212,0.06)', border: '1px solid rgba(6,182,212,0.2)',
                  display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px'
                }}>
                  <div>
                    <div style={{ fontSize: '1.05rem', fontWeight: 700, color: 'var(--text-bright, #fff)' }}>
                      {activeSelectedWebsite.website_name || activeSelectedWebsite.name || activeSelectedWebsite.domain}
                    </div>
                    <div style={{ fontSize: '0.82rem', color: 'var(--accent-cyan, #06b6d4)', display: 'flex', alignItems: 'center', gap: '6px', marginTop: '2px' }}>
                      <code>{activeSelectedWebsite.domain}</code>
                      {activeSelectedWebsite.url && (
                        <a
                          href={activeSelectedWebsite.url}
                          target="_blank"
                          rel="noreferrer"
                          title="Open website in new tab"
                          style={{ color: 'var(--accent-cyan)' }}
                        >
                          <i className="fa-solid fa-arrow-up-right-from-square" style={{ fontSize: '0.75rem' }} />
                        </a>
                      )}
                    </div>
                  </div>
                  <StatusChip status={activeSelectedWebsite.status} />
                </div>

                {/* TAB 1: Summary */}
                {activeDetailTab === 'summary' && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
                    {/* Metadata Grid */}
                    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: '10px' }}>
                      <div style={{ background: 'rgba(255,255,255,0.02)', padding: '10px 12px', borderRadius: '6px', border: '1px solid var(--border-subtle)' }}>
                        <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)', textTransform: 'uppercase' }}>Scheduled Slot &amp; Run</div>
                        <div style={{ fontWeight: 600, fontSize: '0.85rem', marginTop: '4px' }}>
                          {activeCurrentRun?.scheduled_time || '—'} {activeCurrentRun?.run_id ? `(#${activeCurrentRun.run_id.slice(0, 8)})` : (activeSelectedWebsite.latest_run_id ? `(#${activeSelectedWebsite.latest_run_id.slice(0, 8)})` : '')}
                        </div>
                      </div>
                      <div style={{ background: 'rgba(255,255,255,0.02)', padding: '10px 12px', borderRadius: '6px', border: '1px solid var(--border-subtle)' }}>
                        <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)', textTransform: 'uppercase' }}>Execution Duration</div>
                        <div style={{ fontWeight: 600, fontSize: '0.85rem', marginTop: '4px' }}>
                          {activeSelectedWebsite.duration || activeSelectedWebsite.duration_formatted || (activeSelectedWebsite.duration_seconds ? `${activeSelectedWebsite.duration_seconds}s` : '—')}
                        </div>
                      </div>
                      <div style={{ background: 'rgba(255,255,255,0.02)', padding: '10px 12px', borderRadius: '6px', border: '1px solid var(--border-subtle)' }}>
                        <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)', textTransform: 'uppercase' }}>Last Execution Time (IST)</div>
                        <div style={{ fontWeight: 600, fontSize: '0.85rem', marginTop: '4px' }}>
                          {activeSelectedWebsite.latest_run_time || activeSelectedWebsite.last_updated_formatted || formatIST(activeSelectedWebsite.last_updated, true) || '—'}
                        </div>
                      </div>
                      <div style={{ background: 'rgba(255,255,255,0.02)', padding: '10px 12px', borderRadius: '6px', border: '1px solid var(--border-subtle)' }}>
                        <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)', textTransform: 'uppercase' }}>Latest Successful Run</div>
                        <div style={{ fontWeight: 600, fontSize: '0.85rem', marginTop: '4px', color: activeSelectedWebsite.latest_successful_run ? '#10b981' : 'inherit' }}>
                          {activeSelectedWebsite.latest_successful_run || ((activeSelectedWebsite.new_articles || 0) > 0 ? (activeSelectedWebsite.latest_run_time || 'Recorded') : '—')}
                        </div>
                      </div>
                    </div>

                    {/* Article Statistics */}
                    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: '10px' }}>
                      <div style={{ background: 'rgba(16,185,129,0.08)', padding: '10px', borderRadius: '6px', border: '1px solid rgba(16,185,129,0.2)', textAlign: 'center' }}>
                        <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)' }}>New Inserted</div>
                        <div style={{ fontSize: '1.25rem', fontWeight: 700, color: '#10b981', marginTop: '2px' }}>
                          {activeSelectedWebsite.new_articles ?? 0}
                        </div>
                      </div>
                      <div style={{ background: 'rgba(6,182,212,0.08)', padding: '10px', borderRadius: '6px', border: '1px solid rgba(6,182,212,0.2)', textAlign: 'center' }}>
                        <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)' }}>Updated Today</div>
                        <div style={{ fontSize: '1.25rem', fontWeight: 700, color: '#06b6d4', marginTop: '2px' }}>
                          {activeSelectedWebsite.updated_articles ?? 0}
                        </div>
                      </div>
                      <div style={{ background: 'rgba(245,158,11,0.08)', padding: '10px', borderRadius: '6px', border: '1px solid rgba(245,158,11,0.2)', textAlign: 'center' }}>
                        <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)' }}>Duplicate URLs</div>
                        <div style={{ fontSize: '1.25rem', fontWeight: 700, color: '#f59e0b', marginTop: '2px' }}>
                          {activeSelectedWebsite.duplicates ?? 0}
                        </div>
                      </div>
                    </div>

                    {/* Execution Diagnostics / Error Note */}
                    <div style={{
                      padding: '10px 14px', borderRadius: '6px',
                      background: activeSelectedWebsite.error_message ? 'rgba(239,68,68,0.1)' : 'rgba(255,255,255,0.02)',
                      border: activeSelectedWebsite.error_message ? '1px solid rgba(239,68,68,0.3)' : '1px solid var(--border-subtle)',
                      fontSize: '0.82rem',
                    }}>
                      <div style={{ fontWeight: 600, color: activeSelectedWebsite.error_message ? '#ef4444' : 'var(--text-muted)', marginBottom: '4px' }}>
                        <i className={`fa-solid ${activeSelectedWebsite.error_message ? 'fa-triangle-exclamation' : 'fa-circle-info'}`} style={{ marginRight: '6px' }} />
                        {activeSelectedWebsite.error_message ? 'Execution Diagnostic Reason' : 'Execution Note'}
                      </div>
                      <div style={{ color: 'var(--text-normal, #cbd5e1)', wordBreak: 'break-word', lineHeight: 1.4 }}>
                        {activeSelectedWebsite.error_message || (
                          activeSelectedWebsite.status === 'PASS — ARTICLES COLLECTED' || activeSelectedWebsite.status === 'COMPLETED'
                            ? 'Crawl finished successfully. Discovered links processed and matched articles committed.'
                            : activeSelectedWebsite.status === 'NO_NEW_ARTICLES' || activeSelectedWebsite.status === 'EMPTY'
                            ? 'Website scanned normally; no qualifying articles published in the current window.'
                            : activeSelectedWebsite.status === 'RUNNING'
                            ? 'Website crawl is actively executing in the queue worker.'
                            : 'Website is configured and assigned to an upcoming schedule slot.'
                        )}
                      </div>
                    </div>

                    {/* Suggested Next Action */}
                    <div style={{
                      padding: '10px 14px', borderRadius: '6px',
                      background: 'rgba(6,182,212,0.06)', border: '1px solid rgba(6,182,212,0.2)',
                      fontSize: '0.82rem',
                    }}>
                      <div style={{ fontWeight: 600, color: 'var(--accent-cyan, #06b6d4)', marginBottom: '4px', display: 'flex', alignItems: 'center', gap: '6px' }}>
                        <i className="fa-solid fa-lightbulb" />
                        Suggested Next Action
                      </div>
                      <div style={{ color: 'var(--text-normal, #cbd5e1)', lineHeight: 1.4 }}>
                        {activeSelectedWebsite.suggested_action || 'Site operational. Normal automated ingestion continuing.'}
                      </div>
                    </div>
                  </div>
                )}

                {/* TAB 2: Execution Details */}
                {activeDetailTab === 'execution' && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '0.85rem' }}>
                    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: '10px' }}>
                      <div style={{ background: 'rgba(255,255,255,0.02)', padding: '10px 12px', borderRadius: '6px', border: '1px solid var(--border-subtle)' }}>
                        <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)', textTransform: 'uppercase' }}>Articles Discovered</div>
                        <div style={{ fontWeight: 700, fontSize: '1.1rem', marginTop: '2px', color: 'var(--text-bright)' }}>
                          {activeSelectedWebsite.articles_discovered ?? 0}
                        </div>
                      </div>
                      <div style={{ background: 'rgba(255,255,255,0.02)', padding: '10px 12px', borderRadius: '6px', border: '1px solid var(--border-subtle)' }}>
                        <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)', textTransform: 'uppercase' }}>Articles Crawled</div>
                        <div style={{ fontWeight: 700, fontSize: '1.1rem', marginTop: '2px', color: 'var(--text-bright)' }}>
                          {activeSelectedWebsite.articles_crawled ?? 0}
                        </div>
                      </div>
                      <div style={{ background: 'rgba(255,255,255,0.02)', padding: '10px 12px', borderRadius: '6px', border: '1px solid var(--border-subtle)' }}>
                        <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)', textTransform: 'uppercase' }}>Articles Matched</div>
                        <div style={{ fontWeight: 700, fontSize: '1.1rem', marginTop: '2px', color: '#10b981' }}>
                          {activeSelectedWebsite.articles_matched ?? 0}
                        </div>
                      </div>
                      <div style={{ background: 'rgba(255,255,255,0.02)', padding: '10px 12px', borderRadius: '6px', border: '1px solid var(--border-subtle)' }}>
                        <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)', textTransform: 'uppercase' }}>Crawl Duration (Seconds)</div>
                        <div style={{ fontWeight: 700, fontSize: '1.1rem', marginTop: '2px' }}>
                          {activeSelectedWebsite.duration_seconds != null ? `${activeSelectedWebsite.duration_seconds}s` : '—'}
                        </div>
                      </div>
                    </div>

                    <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', fontSize: '0.82rem' }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', padding: '8px 12px', background: 'rgba(255,255,255,0.02)', borderRadius: '6px' }}>
                        <span className="text-muted">Extraction Adapter / Engine:</span>
                        <code>{activeSelectedWebsite.adapter_used || 'Generic Pipeline'}</code>
                      </div>
                      <div style={{ display: 'flex', justifyContent: 'space-between', padding: '8px 12px', background: 'rgba(255,255,255,0.02)', borderRadius: '6px' }}>
                        <span className="text-muted">Transport Routing:</span>
                        <span>{activeSelectedWebsite.transport_notes || 'Direct Connection'}</span>
                      </div>
                      <div style={{ display: 'flex', justifyContent: 'space-between', padding: '8px 12px', background: 'rgba(255,255,255,0.02)', borderRadius: '6px' }}>
                        <span className="text-muted">Execution Started (IST):</span>
                        <span>{activeSelectedWebsite.started_at ? formatIST(activeSelectedWebsite.started_at, true) : '—'}</span>
                      </div>
                      <div style={{ display: 'flex', justifyContent: 'space-between', padding: '8px 12px', background: 'rgba(255,255,255,0.02)', borderRadius: '6px' }}>
                        <span className="text-muted">Execution Finished (IST):</span>
                        <span>{activeSelectedWebsite.finished_at ? formatIST(activeSelectedWebsite.finished_at, true) : '—'}</span>
                      </div>
                      <div style={{ display: 'flex', justifyContent: 'space-between', padding: '8px 12px', background: 'rgba(255,255,255,0.02)', borderRadius: '6px' }}>
                        <span className="text-muted">Historical Status Baseline:</span>
                        <span>{activeSelectedWebsite.historical_status || 'NOT YET EXECUTED'}</span>
                      </div>
                      <div style={{ display: 'flex', justifyContent: 'space-between', padding: '8px 12px', background: 'rgba(255,255,255,0.02)', borderRadius: '6px' }}>
                        <span className="text-muted">Latest Pipeline Run ID:</span>
                        <code>{activeSelectedWebsite.latest_run_id ? `#${activeSelectedWebsite.latest_run_id.slice(0, 8)}` : '—'}</code>
                      </div>
                    </div>
                  </div>
                )}

                {/* TAB 3: Logs */}
                {activeDetailTab === 'logs' && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
                    <div style={{
                      background: 'rgba(0,0,0,0.5)', padding: '12px', borderRadius: '6px',
                      fontFamily: 'monospace', fontSize: '0.76rem', color: '#cbd5e1',
                      border: '1px solid var(--border-subtle)', maxHeight: '220px', overflowY: 'auto',
                      lineHeight: 1.5
                    }}>
                      <div style={{ color: '#64748b' }}>// Site Execution Diagnostic Log</div>
                      <div>[TIMESTAMP] {activeSelectedWebsite.latest_run_time || formatIST(new Date().toISOString(), true)}</div>
                      <div>[TARGET] domain: {activeSelectedWebsite.domain}</div>
                      <div>[CONFIG] url: {activeSelectedWebsite.url}</div>
                      <div>[ADAPTER] {activeSelectedWebsite.adapter_used || 'Generic Pipeline'}</div>
                      <div>[STATUS] {activeSelectedWebsite.status}</div>
                      <div>[STATS] discovered={activeSelectedWebsite.articles_discovered ?? 0} crawled={activeSelectedWebsite.articles_crawled ?? 0} matched={activeSelectedWebsite.new_articles ?? 0}</div>
                      {activeSelectedWebsite.error_message && (
                        <div style={{ color: '#ef4444', marginTop: '4px' }}>[ERROR] {activeSelectedWebsite.error_message}</div>
                      )}
                      <div style={{ color: 'var(--accent-cyan)', marginTop: '4px' }}>
                        [ACTION] {activeSelectedWebsite.suggested_action || 'Operational. Awaiting next cycle.'}
                      </div>
                    </div>

                    <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
                      <button
                        type="button"
                        className="btn btn-xs btn-outline"
                        onClick={() => navigate('/ts/sources/logs')}
                        style={{ fontSize: '0.75rem', display: 'inline-flex', alignItems: 'center', gap: '6px' }}
                      >
                        <i className="fa-solid fa-arrow-up-right-from-square" />
                        View Full System Logs
                      </button>
                    </div>
                  </div>
                )}

                {/* TAB 4: VPN / Network */}
                {activeDetailTab === 'vpn' && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '0.85rem' }}>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', fontSize: '0.82rem' }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', padding: '8px 12px', background: 'rgba(255,255,255,0.02)', borderRadius: '6px' }}>
                        <span className="text-muted">Target Host:</span>
                        <code>{activeSelectedWebsite.domain}</code>
                      </div>
                      <div style={{ display: 'flex', justifyContent: 'space-between', padding: '8px 12px', background: 'rgba(255,255,255,0.02)', borderRadius: '6px' }}>
                        <span className="text-muted">Configured Route:</span>
                        <span>{activeSelectedWebsite.transport_notes || 'Direct Connection'}</span>
                      </div>
                      <div style={{ display: 'flex', justifyContent: 'space-between', padding: '8px 12px', background: 'rgba(255,255,255,0.02)', borderRadius: '6px' }}>
                        <span className="text-muted">Network Verification:</span>
                        {['DNS_FAILURE', 'CONNECTION_FAILURE', 'TIMEOUT', 'VPN_ROUTE_UNAVAILABLE'].includes(activeSelectedWebsite.status) ? (
                          <span style={{ color: '#ef4444', fontWeight: 600 }}>
                            <i className="fa-solid fa-triangle-exclamation" style={{ marginRight: '4px' }} />
                            Connection Issue ({activeSelectedWebsite.status})
                          </span>
                        ) : activeSelectedWebsite.status === 'VPN_ROUTE_UNVERIFIED' ? (
                          <span style={{ color: '#f59e0b', fontWeight: 600 }}>
                            <i className="fa-solid fa-circle-question" style={{ marginRight: '4px' }} />
                            Route Unverified
                          </span>
                        ) : (
                          <span style={{ color: '#10b981', fontWeight: 600 }}>
                            <i className="fa-solid fa-circle-check" style={{ marginRight: '4px' }} />
                            Direct &amp; Responsive
                          </span>
                        )}
                      </div>
                    </div>

                    <div style={{
                      padding: '10px 12px', borderRadius: '6px',
                      background: 'rgba(255,255,255,0.02)', border: '1px solid var(--border-subtle)',
                      fontSize: '0.78rem', color: 'var(--text-muted)'
                    }}>
                      <i className="fa-solid fa-shield-halved" style={{ color: 'var(--accent-cyan)', marginRight: '6px' }} />
                      Network routing verifies that target endpoints are reachable without unverified VPN tunnel dependencies or artificial route hops.
                    </div>
                  </div>
                )}

                {/* Footer Navigation */}
                <div style={{ marginTop: 'auto', display: 'flex', gap: '8px', paddingTop: '8px', borderTop: '1px solid var(--border-subtle)' }}>
                  <button
                    type="button"
                    className="btn btn-sm btn-outline"
                    onClick={() => navigate('/ts/sources/results')}
                    style={{ flex: 1, fontSize: '0.78rem', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', gap: '6px' }}
                  >
                    <i className="fa-solid fa-newspaper" /> View Articles in Preview
                  </button>
                  <button
                    type="button"
                    className="btn btn-sm btn-outline"
                    onClick={() => navigate('/ts/sources/urls')}
                    style={{ flex: 1, fontSize: '0.78rem', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', gap: '6px' }}
                  >
                    <i className="fa-solid fa-sliders" /> Source Config
                  </button>
                </div>
              </>
            )}
          </div>
        </div>
      </div>

      {/* Per-Website Health Modal */}
      {healthModalOpen && (
        <PipelineHealthModal
          initialFilter={healthModalFilter}
          onClose={() => setHealthModalOpen(false)}
        />
      )}

      {/* Total Unique Articles Modal */}
      {articlesModalOpen && (
        <ArticlesSummaryModal
          totalCount={totalArticlesInDb}
          window30d={overview.data?.articles_window}
          isUnavailable={isPostgresUnavailable}
          databaseSource={overview.data?.database_source}
          onClose={() => setArticlesModalOpen(false)}
          onNavigatePreview={() => navigate('/ts/sources/results')}
        />
      )}

      {/* New Articles Inserted Today Modal */}
      {newInsertionsModalOpen && (
        <NewInsertionsModal
          todayTotal={summaryTodayArticles}
          publishedToday={dailyMonitor.data?.today_summary?.new_articles_today}
          publishedPrior={dailyMonitor.data?.today_summary?.new_articles_prior_window}
          updatedToday={dailyMonitor.data?.today_summary?.updated_articles_today}
          totalScraped={dailyMonitor.data?.today_summary?.today_total_articles || overview.data?.articles_today}
          runs={slots}
          onClose={() => setNewInsertionsModalOpen(false)}
        />
      )}

      {/* Site Execution Details Modal */}
      {selectedSiteDetails && (
        <SiteExecutionDetailsModal
          site={selectedSiteDetails}
          runInfo={activeCurrentRun}
          onClose={() => setSelectedSiteDetails(null)}
        />
      )}
    </section>
  )
}
