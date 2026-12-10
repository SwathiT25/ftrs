import React, { useState, useEffect, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import { useApiResource } from '../hooks/useApiResource'
import { tsApi } from '../api/tsClient'
import SectionHeader from '../components/SectionHeader'
import Badge from '../../components/ui/Badge'

export default function LogsPage() {
  const navigate = useNavigate()
  const [logLevel, setLogLevel] = useState('')
  const [searchTerm, setSearchTerm] = useState('')
  const [selectedRunId, setSelectedRunId] = useState('system')
  const [autoRefresh, setAutoRefresh] = useState(true)
  const [autoScroll, setAutoScroll] = useState(true)
  const [copySuccess, setCopySuccess] = useState(false)
  const terminalRef = useRef(null)

  // Fetch recent runs to populate dropdown
  const recentRuns = useApiResource(() => tsApi.listRuns({ page: 1, page_size: 10 }), [])
  
  // Fetch logs
  const logsResource = useApiResource(
    () => {
      if (selectedRunId && selectedRunId !== 'system') {
        return tsApi.getRunLog(selectedRunId, {
          level: logLevel || undefined,
          search: searchTerm || undefined,
          limit: 500,
        })
      }
      return tsApi.getLogs({
        level: logLevel || undefined,
        search: searchTerm || undefined,
        limit: 500,
      })
    },
    [selectedRunId, logLevel, searchTerm]
  )

  // Polling every 5 seconds if autoRefresh is enabled
  useEffect(() => {
    if (!autoRefresh) return
    const timer = setInterval(() => {
      logsResource.refetch()
    }, 5000)
    return () => clearInterval(timer)
  }, [autoRefresh, selectedRunId, logLevel, searchTerm])

  // Scroll to bottom when new logs arrive if autoScroll is enabled
  useEffect(() => {
    if (autoScroll && terminalRef.current) {
      terminalRef.current.scrollTop = terminalRef.current.scrollHeight
    }
  }, [logsResource.data, autoScroll])

  const lines = logsResource.data?.lines || []
  const logFile = logsResource.data?.log_file || 'TrustedSources.log'

  const handleCopyLogs = () => {
    if (lines.length === 0) return
    navigator.clipboard.writeText(lines.join('\n')).then(() => {
      setCopySuccess(true)
      setTimeout(() => setCopySuccess(false), 2000)
    })
  }

  const handleDownloadLogs = () => {
    if (lines.length === 0) return
    const blob = new Blob([lines.join('\n')], { type: 'text/plain;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `scraper_${selectedRunId}_${new Date().toISOString().slice(0, 10)}.log`
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)
  }

  return (
    <section className="view-section active">
      <div className="content-card">
        <SectionHeader
          title="System &amp; Crawl Logs"
          subtitle={`Authoritative execution logs from ${logFile}`}
          actions={
            <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
              <button
                type="button"
                className="btn btn-sm btn-outline"
                onClick={() => logsResource.refetch()}
                disabled={logsResource.loading}
                title="Refresh log viewer"
              >
                <i className={`fa-solid fa-arrows-rotate ${logsResource.loading ? 'fa-spin' : ''}`} /> Refresh
              </button>
              <button
                type="button"
                className="btn btn-sm btn-outline"
                onClick={handleCopyLogs}
                disabled={lines.length === 0}
                title="Copy all visible lines to clipboard"
              >
                <i className={`fa-solid ${copySuccess ? 'fa-check text-success' : 'fa-copy'}`} /> {copySuccess ? 'Copied!' : 'Copy'}
              </button>
              <button
                type="button"
                className="btn btn-sm btn-outline"
                onClick={handleDownloadLogs}
                disabled={lines.length === 0}
                title="Download log file"
              >
                <i className="fa-solid fa-download" /> Download
              </button>
            </div>
          }
        />

        <div className="card-body" style={{ padding: '1.25rem' }}>
          {/* Controls Bar */}
          <div style={{ display: 'flex', gap: '1rem', flexWrap: 'wrap', alignItems: 'center', marginBottom: '1rem' }}>
            {/* Run Selector */}
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
              <label style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>Target Run:</label>
              <select
                className="form-control"
                value={selectedRunId}
                onChange={(e) => setSelectedRunId(e.target.value)}
                style={{ fontSize: '0.8rem', padding: '4px 8px', maxWidth: '240px' }}
              >
                <option value="system">Live Scraper Log (System)</option>
                {(recentRuns.data?.items || []).map((r) => (
                  <option key={r.run_id} value={r.run_id}>
                    Run {r.run_id.slice(0, 8)} ({r.status})
                  </option>
                ))}
              </select>
            </div>

            {/* Level Filter */}
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
              <label style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>Level:</label>
              <div style={{ display: 'flex', gap: '4px' }}>
                {['', 'INFO', 'WARNING', 'ERROR'].map((lvl) => (
                  <button
                    key={lvl || 'ALL'}
                    type="button"
                    className={`btn btn-xs ${logLevel === lvl ? 'btn-primary' : 'btn-outline'}`}
                    onClick={() => setLogLevel(lvl)}
                    style={{ fontSize: '0.72rem', padding: '2px 8px' }}
                  >
                    {lvl || 'ALL'}
                  </button>
                ))}
              </div>
            </div>

            {/* Search Filter */}
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flex: 1, minWidth: '180px' }}>
              <input
                type="text"
                className="form-control"
                placeholder="Search logs (domain, keyword, error)..."
                value={searchTerm}
                onChange={(e) => setSearchTerm(e.target.value)}
                style={{ fontSize: '0.8rem', padding: '4px 8px' }}
              />
              {searchTerm && (
                <button
                  type="button"
                  className="btn btn-xs btn-outline"
                  onClick={() => setSearchTerm('')}
                >
                  Clear
                </button>
              )}
            </div>

            {/* Auto Options */}
            <div style={{ display: 'flex', gap: '12px', alignItems: 'center', fontSize: '0.8rem' }}>
              <label style={{ display: 'flex', alignItems: 'center', gap: '4px', cursor: 'pointer' }}>
                <input
                  type="checkbox"
                  checked={autoRefresh}
                  onChange={(e) => setAutoRefresh(e.target.checked)}
                />
                Auto-refresh (5s)
              </label>
              <label style={{ display: 'flex', alignItems: 'center', gap: '4px', cursor: 'pointer' }}>
                <input
                  type="checkbox"
                  checked={autoScroll}
                  onChange={(e) => setAutoScroll(e.target.checked)}
                />
                Auto-scroll
              </label>
            </div>
          </div>

          {/* Terminal Box */}
          <div
            ref={terminalRef}
            style={{
              background: '#0d1117',
              border: '1px solid rgba(255, 255, 255, 0.1)',
              borderRadius: '8px',
              padding: '1rem',
              fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
              fontSize: '0.78rem',
              lineHeight: '1.5',
              height: '560px',
              overflowY: 'auto',
              color: '#c9d1d9',
              boxShadow: 'inset 0 2px 8px rgba(0, 0, 0, 0.5)',
            }}
          >
            {logsResource.loading && lines.length === 0 ? (
              <div style={{ textAlign: 'center', padding: '2rem', color: 'var(--text-muted)' }}>
                <i className="fa-solid fa-spinner fa-spin" style={{ marginRight: '8px' }} /> Loading log records...
              </div>
            ) : lines.length === 0 ? (
              <div style={{ textAlign: 'center', padding: '2rem', color: 'var(--text-muted)' }}>
                No log lines match current filters.
              </div>
            ) : (
              lines.map((line, idx) => {
                let color = '#c9d1d9'
                if (line.includes('| ERROR') || line.includes('ERROR') || line.includes('FAILED')) {
                  color = '#f87171' // red
                } else if (line.includes('| WARNING') || line.includes('WARNING')) {
                  color = '#fbbf24' // amber
                } else if (line.includes('SUCCESS') || line.includes('status=SUCCESS')) {
                  color = '#34d399' // emerald
                } else if (line.includes('| INFO')) {
                  color = '#67e8f9' // cyan
                }

                return (
                  <div key={idx} style={{ display: 'flex', gap: '12px', whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>
                    <span style={{ color: '#484f58', userSelect: 'none', width: '40px', textAlign: 'right', flexShrink: 0 }}>
                      {idx + 1}
                    </span>
                    <span style={{ color }}>{line}</span>
                  </div>
                )
              })
            )}
          </div>

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: '8px', fontSize: '0.75rem', color: 'var(--text-muted)' }}>
            <span>Showing {lines.length} lines</span>
            <span>File: <code>{logFile}</code></span>
          </div>
        </div>
      </div>
    </section>
  )
}
