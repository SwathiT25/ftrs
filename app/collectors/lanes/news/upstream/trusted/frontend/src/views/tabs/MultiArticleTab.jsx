import React, { useState, useEffect } from 'react'
import { api } from '../../api/client'
import { tsApi } from '../../trusted/api/tsClient'
import { formatISTDateTime, formatISTDate, formatISTTime } from '../../utils/dates'
import ConfiguredWebsiteDropdown from './ConfiguredWebsiteDropdown'

export default function MultiArticleTab() {
  const [sourceType, setSourceType] = useState('new') // 'new' | 'configured'
  const [domain, setDomain] = useState('')
  const [dateRange, setDateRange] = useState('today') // 'today' | 'last_1_day' | 'last_7_days' | 'last_15_days' | 'custom'
  const [customStart, setCustomStart] = useState('')
  const [customEnd, setCustomEnd] = useState('')
  const [maxArticles, setMaxArticles] = useState(30)
  const [persist, setPersist] = useState(true)

  // Configured sources count
  const [configuredSourcesCount, setConfiguredSourcesCount] = useState(0)


  // UI state
  const [loading, setLoading] = useState(false)
  const [progressStep, setProgressStep] = useState(0)
  const [error, setError] = useState(null)
  const [result, setResult] = useState(null)
  const [filterQuery, setFilterQuery] = useState('')
  const [expandedArticles, setExpandedArticles] = useState({})
  const [copiedIndex, setCopiedIndex] = useState(null)

  // Save to trusted sources state
  const [savingSource, setSavingSource] = useState(false)
  const [sourceSaveStatus, setSourceSaveStatus] = useState(null)
  const [sourceLabel, setSourceLabel] = useState('')
  const [sourceGroup, setSourceGroup] = useState('General News')

  // Configured websites for autocomplete
  const [configuredSources, setConfiguredSources] = useState([])
  const [domainSuggestions, setDomainSuggestions] = useState([])

  useEffect(() => {
    let mounted = true
    const loadSources = async () => {
      try {
        let sources = []
        try {
          const res = await tsApi.listSources()
          if (Array.isArray(res)) sources = res
          else if (res?.urls) sources = res.urls
          else if (res?.sources) sources = res.sources
        } catch (_) {
          const res = await api.getConfigUrls()
          if (res?.urls) sources = res.urls
        }

        if (mounted && sources.length > 0) {
          setConfiguredSources(sources)
          const doms = sources.map(s => {
            const raw = s.url || s.domain || ''
            try {
              const u = raw.includes('://') ? new URL(raw) : new URL(`https://${raw}`)
              return u.hostname.replace(/^www\./, '').toLowerCase()
            } catch (_) {
              return raw.replace(/^https?:\/\//, '').split('/')[0].replace(/^www\./, '').toLowerCase()
            }
          }).filter(Boolean)
          setDomainSuggestions(Array.from(new Set(doms)).sort())
        }
      } catch (err) {
        console.warn('Could not load configured sources for autocomplete:', err)
      }
    }
    loadSources()
    return () => { mounted = false }
  }, [])

  // Set default custom date range to past 3 days in IST
  useEffect(() => {
    const now = new Date()
    const todayStr = now.toISOString().split('T')[0]
    const threeDaysAgo = new Date(now.getTime() - 3 * 24 * 3600 * 1000).toISOString().split('T')[0]
    setCustomEnd(todayStr)
    setCustomStart(threeDaysAgo)
  }, [])

  const handleQuickSuggestion = (chip) => {
    if (sourceType === 'configured') {
      const isConfigured = domainSuggestions.some(
        (d) => d.toLowerCase() === chip.toLowerCase()
      )
      if (isConfigured) {
        setDomain(chip)
        setError(null)
      } else {
        setError(
          `'${chip}' is not a configured trusted source. Please select a website from the dropdown or switch to the 'Newly Added Website' tab to collect from it.`
        )
      }
    } else {
      setDomain(chip)
      setError(null)
    }
  }

  const handleStartCollection = async (e) => {
    if (e && e.preventDefault) e.preventDefault()

    const cleanDomain = domain.trim()
    if (!cleanDomain) {
      setError(
        sourceType === 'configured'
          ? 'Please select a configured website from the dropdown.'
          : 'Please enter a website domain or URL.'
      )
      return
    }

    if (sourceType === 'configured') {
      const isConfigured = domainSuggestions.some(
        (d) => d.toLowerCase() === cleanDomain.toLowerCase()
      )
      if (!isConfigured) {
        setError(
          `'${cleanDomain}' is not a configured trusted source. Please select a website from the dropdown or switch to 'Newly Added Website'.`
        )
        return
      }
    }

    if (dateRange === 'custom') {
      if (!customStart || !customEnd) {
        setError('Please select both start and end dates for the custom date range.')
        return
      }
      if (customStart > customEnd) {
        setError('Custom start date cannot be later than end date.')
        return
      }
    }

    setLoading(true)
    setError(null)
    setResult(null)
    setSourceSaveStatus(null)
    setProgressStep(1)

    // Simulate progressive step indication for long requests
    const stepTimer1 = setTimeout(() => setProgressStep(2), 2500)
    const stepTimer2 = setTimeout(() => setProgressStep(3), 6000)
    const stepTimer3 = setTimeout(() => setProgressStep(4), 10000)

    const payload = {
      domain: cleanDomain,
      date_range: dateRange,
      custom_start: dateRange === 'custom' ? customStart : null,
      custom_end: dateRange === 'custom' ? customEnd : null,
      max_articles: Number(maxArticles) || 30,
      persist: persist,
    }

    try {
      const data = await api.collectMultiArticles(payload)
      clearTimeout(stepTimer1)
      clearTimeout(stepTimer2)
      clearTimeout(stepTimer3)
      setProgressStep(5)

      if (data && (data.success || data.status === 'UNSUPPORTED' || data.status === 'EMPTY_DATE_RANGE' || data.status === 'PARTIAL_SUCCESS')) {
        setResult(data)
        // Prepopulate source label from website info
        if (data.website?.label) {
          setSourceLabel(data.website.label)
        } else if (data.website?.domain) {
          setSourceLabel(data.website.domain.split('.')[0].toUpperCase())
        }
      } else {
        throw new Error(data?.message || data?.error || 'Multi-article collection failed.')
      }
    } catch (err) {
      console.error('Multi-article collection error:', err)
      setError(err.message || 'An error occurred during multi-article collection.')
    } finally {
      clearTimeout(stepTimer1)
      clearTimeout(stepTimer2)
      clearTimeout(stepTimer3)
      setLoading(false)
    }
  }

  const handleReset = () => {
    setDomain('')
    setResult(null)
    setError(null)
    setSourceSaveStatus(null)
    setFilterQuery('')
    setExpandedArticles({})
  }

  const toggleExpand = (idx) => {
    setExpandedArticles(prev => ({
      ...prev,
      [idx]: !prev[idx]
    }))
  }

  const toggleExpandAll = () => {
    if (!result?.articles) return
    const allExpanded = result.articles.every((_, i) => expandedArticles[i])
    const nextState = {}
    result.articles.forEach((_, i) => {
      nextState[i] = !allExpanded
    })
    setExpandedArticles(nextState)
  }

  const handleCopyText = (content, idx) => {
    if (!content) return
    navigator.clipboard.writeText(content).then(() => {
      setCopiedIndex(idx)
      setTimeout(() => setCopiedIndex(null), 2500)
    }).catch(() => {
      setCopiedIndex(idx)
      setTimeout(() => setCopiedIndex(null), 2500)
    })
  }

  const handleSaveToTrustedSources = async () => {
    if (!result?.website?.domain) return
    setSavingSource(true)
    setSourceSaveStatus(null)

    try {
      const resp = await api.saveMultiArticleSource({
        domain: result.website.domain,
        label: sourceLabel.trim() || result.website.label || result.website.domain,
        group: sourceGroup,
      })

      if (resp && resp.success) {
        setSourceSaveStatus({
          type: 'success',
          message: resp.message || `Website '${result.website.domain}' saved to Trusted Sources!`,
        })
      } else {
        throw new Error(resp?.message || 'Failed to save website.')
      }
    } catch (err) {
      setSourceSaveStatus({
        type: 'error',
        message: err.message || 'Could not save website to Trusted Sources.',
      })
    } finally {
      setSavingSource(false)
    }
  }

  const filteredArticles = (result?.articles || []).filter(art => {
    if (!filterQuery) return true
    const q = filterQuery.toLowerCase()
    return (
      (art.title && art.title.toLowerCase().includes(q)) ||
      (art.description && art.description.toLowerCase().includes(q)) ||
      (art.author && art.author.toLowerCase().includes(q)) ||
      (art.url && art.url.toLowerCase().includes(q))
    )
  })

  return (
    <div className="multi-article-view" id="multi-article-container">
      {/* 1. Informative Banner */}
      <div className="sa-banner" id="ma-info-banner">
        <i className="fa-solid fa-layer-group"></i>
        <div>
          <strong>Multi-Article Collection:</strong> Discover and collect multiple articles from newly added or configured websites across user-selected date ranges in Indian Standard Time (IST). Reuses existing adapters, extracts full article content, and persists directly into the database.
        </div>
      </div>

      {/* 2. Mode Subtabs */}
      <div className="sa-subtabs-nav" role="tablist">
        <button
          type="button"
          id="ma-subtab-new-website"
          className={`sa-subtab-btn ${sourceType === 'new' ? 'active' : ''}`}
          onClick={() => {
            setSourceType('new')
            setError(null)
            setDomain('')
          }}
          role="tab"
          aria-selected={sourceType === 'new'}
        >
          <i className="fa-solid fa-globe"></i>
          <span>Newly Added Website</span>
        </button>

        <button
          type="button"
          id="ma-subtab-configured-website"
          className={`sa-subtab-btn ${sourceType === 'configured' ? 'active' : ''}`}
          onClick={() => {
            setSourceType('configured')
            setError(null)
            setDomain('')
          }}
          role="tab"
          aria-selected={sourceType === 'configured'}
        >
          <i className="fa-solid fa-shield-halved"></i>
          <span>Configured Trusted Source</span>
        </button>
      </div>

      {/* 3. Main Collection Form */}
      <div className="sa-form-card" id="ma-form-card">
        <form onSubmit={handleStartCollection} className="ma-form">
          {/* Domain / Website Input */}
          {sourceType === 'configured' ? (
            <div className="form-group mb-3">
              <label className="form-label font-weight-bold" htmlFor="ma-website-domain-input">
                <i className="fa-solid fa-shield-halved mr-1"></i> Website Domain or URL <span className="text-danger">*</span>
              </label>
              <ConfiguredWebsiteDropdown
                id="ma-website-domain-input"
                value={domain}
                onChange={(selectedDomain) => {
                  setDomain(selectedDomain)
                  setError(null)
                }}
                disabled={loading}
                onSourcesLoaded={(count, list) => {
                  setConfiguredSourcesCount(count)
                  if (list && list.length > 0) {
                    setDomainSuggestions(list.map(s => s.domain))
                  }
                }}
              />
              <small className="form-text text-muted">
                {configuredSourcesCount > 0
                  ? `Choose from ${configuredSourcesCount} configured trusted sources.`
                  : `Choose from ${domainSuggestions.length || 135} configured trusted sources.`}
              </small>

              {/* Quick Suggestions */}
              <div className="ma-quick-chips mt-2">
                <span className="text-muted small mr-2">Quick suggestions:</span>
                {['thehindu.com', 'indianexpress.com', 'ndtv.com', 'hindustantimes.com', 'livemint.com'].map(chip => (
                  <button
                    key={chip}
                    type="button"
                    className="btn btn-sm btn-outline-info py-0 px-2 mr-1 mb-1"
                    onClick={() => handleQuickSuggestion(chip)}
                    disabled={loading}
                  >
                    {chip}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="form-group mb-3">
              <label className="form-label font-weight-bold" htmlFor="ma-website-domain-input">
                <i className="fa-solid fa-link mr-1"></i> Website Domain or URL <span className="text-danger">*</span>
              </label>
              <div className="input-group">
                <input
                  id="ma-website-domain-input"
                  type="text"
                  className="form-control"
                  placeholder="e.g., thehindu.com, ndtv.com, or https://indianexpress.com"
                  value={domain}
                  onChange={(e) => setDomain(e.target.value)}
                  disabled={loading}
                  list="configured-domains-list"
                  required
                />
                {domain && (
                  <button
                    type="button"
                    className="btn btn-outline-secondary"
                    onClick={() => setDomain('')}
                    disabled={loading}
                    title="Clear input"
                  >
                    <i className="fa-solid fa-xmark"></i>
                  </button>
                )}
              </div>
              <datalist id="configured-domains-list">
                {domainSuggestions.map(d => (
                  <option key={d} value={d} />
                ))}
              </datalist>
              <small className="form-text text-muted">
                Enter any news or publication website. The scraper will automatically detect adapters, RSS/Atom feeds, and sitemaps.
              </small>

              {/* Quick Suggestions */}
              <div className="ma-quick-chips mt-2">
                <span className="text-muted small mr-2">Quick suggestions:</span>
                {['thehindu.com', 'indianexpress.com', 'ndtv.com', 'hindustantimes.com', 'livemint.com'].map(chip => (
                  <button
                    key={chip}
                    type="button"
                    className="btn btn-sm btn-outline-info py-0 px-2 mr-1 mb-1"
                    onClick={() => handleQuickSuggestion(chip)}
                    disabled={loading}
                  >
                    {chip}
                  </button>
                ))}
              </div>
            </div>
          )}

          {/* Date-Range Selector */}
          <div className="form-group mb-3">
            <label className="form-label font-weight-bold">
              <i className="fa-regular fa-calendar-days mr-1"></i> Publication Date Range (IST) <span className="text-danger">*</span>
            </label>
            <div className="ma-date-range-grid" role="radiogroup" aria-label="Date Range Selector">
              {[
                { id: 'today', label: 'Today', desc: 'Calendar Day (00:00 - 23:59 IST)', badge: 'Calendar Day' },
                { id: 'last_1_day', label: 'Last 1 Day', desc: 'Rolling 24 Hours prior', badge: 'Rolling' },
                { id: 'last_7_days', label: 'Last 7 Days', desc: 'Rolling 7 Days (168h)', badge: 'Rolling' },
                { id: 'last_15_days', label: 'Last 15 Days', desc: 'Rolling 15 Days (360h)', badge: 'Rolling' },
                { id: 'custom', label: 'Custom Range', desc: 'Custom Start & End Dates', badge: 'Custom IST' },
              ].map(opt => (
                <label
                  key={opt.id}
                  className={`ma-date-option-card ${dateRange === opt.id ? 'active' : ''}`}
                >
                  <input
                    type="radio"
                    name="dateRangeOption"
                    value={opt.id}
                    checked={dateRange === opt.id}
                    onChange={() => setDateRange(opt.id)}
                    disabled={loading}
                    className="sr-only"
                  />
                  <div className="ma-date-option-header">
                    <span className="font-weight-bold">{opt.label}</span>
                    <span className="badge badge-secondary small">{opt.badge}</span>
                  </div>
                  <div className="ma-date-option-desc">{opt.desc}</div>
                </label>
              ))}
            </div>

            {/* Custom Date Pickers */}
            {dateRange === 'custom' && (
              <div className="ma-custom-dates-row mt-3 p-3 border rounded bg-dark-subtle">
                <div className="row">
                  <div className="col-md-6 mb-2">
                    <label className="form-label small font-weight-bold">
                      Start Date (IST 00:00:00)
                    </label>
                    <input
                      type="date"
                      className="form-control"
                      value={customStart}
                      onChange={(e) => setCustomStart(e.target.value)}
                      disabled={loading}
                      max={customEnd || undefined}
                      required
                    />
                  </div>
                  <div className="col-md-6 mb-2">
                    <label className="form-label small font-weight-bold">
                      End Date (IST 23:59:59)
                    </label>
                    <input
                      type="date"
                      className="form-control"
                      value={customEnd}
                      onChange={(e) => setCustomEnd(e.target.value)}
                      disabled={loading}
                      min={customStart || undefined}
                      required
                    />
                  </div>
                </div>
                <small className="text-muted">
                  Boundaries are calculated in Indian Standard Time (Asia/Kolkata, UTC+05:30) and converted to UTC for database comparison.
                </small>
              </div>
            )}
          </div>

          {/* Collection Options: Limits and DB Persistence */}
          <div className="form-row mb-3">
            <div className="col-md-4 mb-2">
              <label className="form-label font-weight-bold small">
                <i className="fa-solid fa-list-ol mr-1"></i> Max Articles Limit
              </label>
              <input
                type="number"
                className="form-control"
                min="1"
                max="100"
                value={maxArticles}
                onChange={(e) => setMaxArticles(e.target.value)}
                disabled={loading}
              />
              <small className="form-text text-muted">Safety cap for single on-demand crawl (1 to 100).</small>
            </div>
            <div className="col-md-8 mb-2 d-flex align-items-center">
              <div className="custom-control custom-checkbox mt-3">
                <input
                  type="checkbox"
                  className="custom-control-input"
                  id="persistCheckbox"
                  checked={persist}
                  onChange={(e) => setPersist(e.target.checked)}
                  disabled={loading}
                />
                <label className="custom-control-label font-weight-bold" htmlFor="persistCheckbox">
                  Persist extracted articles to database (CrawledURL / SearchQuery pipeline)
                </label>
                <div className="text-muted small">
                  Enables deduplication, provenance tracking, and storage of full article content.
                </div>
              </div>
            </div>
          </div>

          {/* Form Actions */}
          <div className="d-flex align-items-center gap-2">
            <button
              type="submit"
              className="btn btn-primary px-4"
              disabled={loading || !domain.trim()}
              id="ma-start-collection-btn"
            >
              {loading ? (
                <>
                  <span className="spinner-border spinner-border-sm mr-2" role="status" aria-hidden="true"></span>
                  Collecting Articles...
                </>
              ) : (
                <>
                  <i className="fa-solid fa-play mr-1"></i> Start Multi-Article Collection
                </>
              )}
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={handleReset}
              disabled={loading}
            >
              <i className="fa-solid fa-rotate-left mr-1"></i> Clear
            </button>
          </div>
        </form>

        {/* Loading Progress State */}
        {loading && (
          <div className="ma-progress-banner mt-4 p-3 border rounded">
            <div className="d-flex align-items-center mb-2">
              <div className="spinner-grow spinner-grow-sm text-primary mr-2" role="status"></div>
              <strong className="text-primary">
                {progressStep === 1 && "Step 1/4: Validating domain and resolving adapter strategy..."}
                {progressStep === 2 && "Step 2/4: Discovering article URLs via RSS/Atom feeds, Sitemaps & HTML..."}
                {progressStep === 3 && "Step 3/4: Filtering articles against IST date boundaries and extracting full text..."}
                {progressStep >= 4 && "Step 4/4: Persisting articles into database and finalizing statistics..."}
              </strong>
            </div>
            <div className="progress" style={{ height: '6px' }}>
              <div
                className="progress-bar progress-bar-striped progress-bar-animated bg-info"
                role="progressbar"
                style={{ width: `${Math.min(progressStep * 25, 95)}%` }}
              ></div>
            </div>
            <div className="text-muted small mt-2">
              This process discovers live article links, downloads full content, parses publication timestamps, and updates the database pipeline.
            </div>
          </div>
        )}

        {/* Error Alert */}
        {error && (
          <div className="alert alert-danger mt-4 d-flex align-items-center" role="alert">
            <i className="fa-solid fa-triangle-exclamation mr-2 fa-lg"></i>
            <div>
              <strong>Collection Error:</strong> {error}
            </div>
          </div>
        )}
      </div>

      {/* 4. Results Section */}
      {result && (
        <div className="ma-results-container mt-4" id="ma-results-section">
          {/* Header & Status Banner */}
          <div className={`ma-status-banner mb-3 p-3 rounded d-flex justify-content-between align-items-center ${
            result.status === 'SUCCESS' ? 'bg-success-subtle border-success' :
            result.status === 'PARTIAL_SUCCESS' ? 'bg-warning-subtle border-warning' :
            result.status === 'EMPTY_DATE_RANGE' ? 'bg-info-subtle border-info' :
            'bg-danger-subtle border-danger'
          } border`}>
            <div>
              <h5 className="mb-1 font-weight-bold">
                <i className={`fa-solid ${
                  result.status === 'SUCCESS' ? 'fa-circle-check text-success' :
                  result.status === 'PARTIAL_SUCCESS' ? 'fa-triangle-exclamation text-warning' :
                  result.status === 'EMPTY_DATE_RANGE' ? 'fa-circle-info text-info' :
                  'fa-circle-xmark text-danger'
                } mr-2`}></i>
                {result.website?.label || result.website?.domain || 'Target Website'} — Collection {result.status}
              </h5>
              <div className="small text-muted">
                <strong>Adapter:</strong> {result.website?.adapter_used} ({result.website?.adapter_type}) |{' '}
                <strong>Date Range:</strong> {result.date_range?.definition} |{' '}
                <strong>IST Window:</strong> {result.date_range?.since_ist} to {result.date_range?.until_ist}
              </div>
            </div>
            <div>
              <span className={`badge badge-${
                result.status === 'SUCCESS' ? 'success' :
                result.status === 'PARTIAL_SUCCESS' ? 'warning' :
                result.status === 'EMPTY_DATE_RANGE' ? 'info' : 'danger'
              } p-2`}>
                {result.status}
              </span>
            </div>
          </div>

          {/* Diagnostic Card for Unsupported / Bot-Protected Websites */}
          {result.diagnostic && (
            <div className="card border-warning mb-3 shadow-sm">
              <div className="card-header bg-warning-subtle font-weight-bold text-warning-emphasis">
                <i className="fa-solid fa-shield-virus mr-2"></i> Diagnostic Information & Safe Handling
              </div>
              <div className="card-body">
                <div className="mb-2">
                  <strong>Diagnostic Code:</strong> <span className="badge badge-secondary">{result.diagnostic.code}</span>
                </div>
                <div className="mb-2">
                  <strong>Reason:</strong> {result.diagnostic.reason}
                </div>
                <div className="mb-2 text-muted small">
                  <strong>Technical Details:</strong> {result.diagnostic.details}
                </div>
                <div className="alert alert-info py-2 px-3 small mb-0">
                  <i className="fa-solid fa-lightbulb mr-1"></i> <strong>Recommendation:</strong> {result.diagnostic.recommendation}
                </div>
              </div>
            </div>
          )}

          {/* Accurate Collection Statistics Cards Grid */}
          <div className="ma-stats-grid mb-4">
            <div className="ma-stat-card">
              <div className="ma-stat-val text-primary">{result.stats?.urls_discovered ?? 0}</div>
              <div className="ma-stat-lbl">Discovered URLs</div>
            </div>
            <div className="ma-stat-card">
              <div className="ma-stat-val text-info">{result.stats?.articles_eligible ?? 0}</div>
              <div className="ma-stat-lbl">Eligible in Range</div>
            </div>
            <div className="ma-stat-card">
              <div className="ma-stat-val text-success">{result.stats?.articles_extracted ?? 0}</div>
              <div className="ma-stat-lbl">Extracted Full</div>
            </div>
            <div className="ma-stat-card">
              <div className="ma-stat-val text-primary">{result.stats?.articles_inserted ?? 0}</div>
              <div className="ma-stat-lbl">DB Inserted</div>
            </div>
            <div className="ma-stat-card">
              <div className="ma-stat-val text-warning">{result.stats?.articles_updated ?? 0}</div>
              <div className="ma-stat-lbl">DB Updated</div>
            </div>
            <div className="ma-stat-card">
              <div className="ma-stat-val text-secondary">{result.stats?.duplicates_skipped ?? 0}</div>
              <div className="ma-stat-lbl">Duplicates Skipped</div>
            </div>
            <div className="ma-stat-card">
              <div className="ma-stat-val text-danger">{result.stats?.persistence_failed ?? 0}</div>
              <div className="ma-stat-lbl">Persistence Failed</div>
            </div>
          </div>

          {/* Save to Trusted Sources Banner (If Website Not Yet Configured) */}
          {!result.website?.is_configured && result.status !== 'UNSUPPORTED' && result.status !== 'FAILED' && (
            <div className="card border-primary mb-4 shadow-sm bg-dark-subtle">
              <div className="card-body d-flex flex-wrap justify-content-between align-items-center">
                <div className="mr-3 mb-2 mb-md-0">
                  <h6 className="font-weight-bold mb-1 text-primary">
                    <i className="fa-solid fa-circle-plus mr-1"></i> Add '{result.website?.domain}' to Trusted Sources?
                  </h6>
                  <p className="small text-muted mb-0">
                    This website was verified successfully. Adding it will include it in scheduled automatic crawls (Schedule ID 155) with initial 90-day backfill.
                  </p>
                </div>
                <div className="d-flex align-items-center gap-2">
                  <input
                    type="text"
                    className="form-control form-control-sm"
                    placeholder="Source Label"
                    value={sourceLabel}
                    onChange={(e) => setSourceLabel(e.target.value)}
                    style={{ width: '160px' }}
                  />
                  <select
                    className="form-control form-control-sm"
                    value={sourceGroup}
                    onChange={(e) => setSourceGroup(e.target.value)}
                    style={{ width: '140px' }}
                  >
                    <option value="General News">General News</option>
                    <option value="Business">Business</option>
                    <option value="Tech">Tech</option>
                    <option value="National">National</option>
                    <option value="International">International</option>
                  </select>
                  <button
                    type="button"
                    className="btn btn-sm btn-primary"
                    onClick={handleSaveToTrustedSources}
                    disabled={savingSource}
                  >
                    {savingSource ? (
                      <span className="spinner-border spinner-border-sm" role="status"></span>
                    ) : (
                      <>
                        <i className="fa-solid fa-floppy-disk mr-1"></i> Save Source
                      </>
                    )}
                  </button>
                </div>
              </div>
              {sourceSaveStatus && (
                <div className={`p-2 small ${sourceSaveStatus.type === 'success' ? 'text-success bg-success-subtle' : 'text-danger bg-danger-subtle'} rounded-bottom`}>
                  {sourceSaveStatus.message}
                </div>
              )}
            </div>
          )}

          {/* Articles Filter & Global Expand Controls */}
          {result.articles && result.articles.length > 0 && (
            <div className="d-flex flex-wrap justify-content-between align-items-center mb-3">
              <div className="d-flex align-items-center mb-2 mb-md-0" style={{ maxWidth: '400px', flex: 1 }}>
                <div className="input-group input-group-sm">
                  <div className="input-group-prepend">
                    <span className="input-group-text"><i className="fa-solid fa-magnifying-glass"></i></span>
                  </div>
                  <input
                    type="text"
                    className="form-control"
                    placeholder="Filter articles by title, description, or author..."
                    value={filterQuery}
                    onChange={(e) => setFilterQuery(e.target.value)}
                  />
                  {filterQuery && (
                    <div className="input-group-append">
                      <button className="btn btn-outline-secondary" onClick={() => setFilterQuery('')}>
                        <i className="fa-solid fa-xmark"></i>
                      </button>
                    </div>
                  )}
                </div>
              </div>
              <div className="d-flex align-items-center gap-2">
                <span className="text-muted small">
                  Showing {filteredArticles.length} of {result.articles.length} articles
                </span>
                <button
                  type="button"
                  className="btn btn-sm btn-outline-secondary"
                  onClick={toggleExpandAll}
                >
                  <i className="fa-solid fa-up-right-and-down-left-from-center mr-1"></i> Toggle Expand All
                </button>
              </div>
            </div>
          )}

          {/* Extracted Articles List */}
          <div className="ma-articles-list">
            {filteredArticles.length === 0 ? (
              <div className="alert alert-info text-center py-4">
                <i className="fa-solid fa-file-circle-question fa-2x mb-2 d-block"></i>
                <strong>No articles found matching the current criteria.</strong>
                <p className="small text-muted mb-0 mt-1">
                  {result.articles?.length === 0
                    ? `No articles published within the selected date range (${result.date_range?.option}) were discoverable via RSS feeds, sitemaps, or HTML discovery.`
                    : "Try clearing your search query to see all collected articles."}
                </p>
              </div>
            ) : (
              filteredArticles.map((art, idx) => {
                const isExpanded = !!expandedArticles[idx]
                return (
                  <div key={art.url || idx} className="card ma-article-card mb-3 shadow-sm border">
                    {/* Article Card Header */}
                    <div className="card-header d-flex flex-wrap justify-content-between align-items-start py-2">
                      <div style={{ flex: 1, minWidth: '260px' }} className="mr-2">
                        <div className="d-flex align-items-center gap-2 mb-1 flex-wrap">
                          <span className="badge badge-primary">{art.source_website || result.website?.domain}</span>
                          {art.is_date_verified ? (
                            <span className="badge badge-success small">
                              <i className="fa-solid fa-calendar-check mr-1"></i> Verified IST Date
                            </span>
                          ) : (
                            <span className="badge badge-warning text-dark small" title="Publication date could not be verified reliably. Kept without inventing dates.">
                              <i className="fa-solid fa-calendar-xmark mr-1"></i> Unverified Date
                            </span>
                          )}
                          <span className={`badge badge-${
                            art.persistence_status === 'INSERTED' ? 'success' :
                            art.persistence_status === 'UPDATED' ? 'warning' :
                            art.persistence_status === 'DUPLICATE_SKIPPED' ? 'secondary' : 'info'
                          } small`}>
                            DB: {art.persistence_status}
                          </span>
                          {art.extraction_status === 'FULL_CONTENT' ? (
                            <span className="badge badge-info small">Full Text</span>
                          ) : (
                            <span className="badge badge-secondary small">Description Only</span>
                          )}
                        </div>
                        <h6 className="card-title mb-1 font-weight-bold">
                          <a href={art.url} target="_blank" rel="noopener noreferrer" className="text-decoration-none">
                            {art.title || 'Untitled Article'} <i className="fa-solid fa-arrow-up-right-from-square small ml-1"></i>
                          </a>
                        </h6>
                        <div className="small text-muted d-flex flex-wrap gap-3">
                          {art.author && (
                            <span><i className="fa-solid fa-user-pen mr-1"></i> {art.author}</span>
                          )}
                          {art.published_date_ist && (
                            <span><i className="fa-regular fa-clock mr-1"></i> {art.published_date_ist}</span>
                          )}
                          <span><i className="fa-solid fa-align-left mr-1"></i> {art.word_count || 0} words ({art.content_length || 0} chars)</span>
                        </div>
                      </div>

                      {/* Header Actions */}
                      <div className="d-flex align-items-center gap-1 mt-2 mt-sm-0">
                        <button
                          type="button"
                          className="btn btn-sm btn-outline-info"
                          onClick={() => handleCopyText(art.content || art.description, idx)}
                          title="Copy article text"
                        >
                          <i className={`fa-solid ${copiedIndex === idx ? 'fa-check text-success' : 'fa-copy'}`}></i>
                          <span className="ml-1 d-none d-md-inline">{copiedIndex === idx ? 'Copied' : 'Copy'}</span>
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm btn-outline-secondary"
                          onClick={() => toggleExpand(idx)}
                          title={isExpanded ? "Collapse Details" : "Expand Details"}
                        >
                          <i className={`fa-solid fa-chevron-${isExpanded ? 'up' : 'down'}`}></i>
                          <span className="ml-1">{isExpanded ? 'Collapse' : 'Expand'}</span>
                        </button>
                      </div>
                    </div>

                    {/* Article Card Body */}
                    <div className="card-body py-2">
                      {/* Full Available Description */}
                      {art.description && (
                        <div className="ma-article-desc mb-2">
                          <strong className="text-muted small d-block">Description / Summary:</strong>
                          <p className="mb-1 text-secondary">{art.description}</p>
                        </div>
                      )}

                      {/* Content Limitation Warning if only description */}
                      {art.content_limitation_reason && (
                        <div className="alert alert-warning py-1 px-2 small mb-2">
                          <i className="fa-solid fa-circle-exclamation mr-1"></i>
                          <strong>Content Limitation:</strong> {art.content_limitation_reason}
                        </div>
                      )}

                      {/* Expandable Full Article Content */}
                      {isExpanded && (
                        <div className="ma-full-content-box mt-3 p-3 border rounded bg-dark-subtle">
                          <div className="d-flex justify-content-between align-items-center mb-2 pb-2 border-bottom">
                            <strong className="text-primary">
                              <i className="fa-solid fa-newspaper mr-1"></i> Full Extracted Article Content
                            </strong>
                            <span className="small text-muted">
                              {art.word_count || 0} words | Extraction method: {art.extraction_method || 'generic'}
                            </span>
                          </div>

                          <div className="ma-article-full-text" style={{ whiteSpace: 'pre-wrap', maxHeight: '400px', overflowY: 'auto' }}>
                            {art.content || art.description || "No content extracted."}
                          </div>

                          {/* Technical Provenance Details */}
                          <div className="mt-3 pt-2 border-top small text-muted">
                            <div className="row">
                              <div className="col-md-6 mb-1">
                                <strong>Original URL:</strong>{' '}
                                <a href={art.url} target="_blank" rel="noopener noreferrer" className="text-break">
                                  {art.url}
                                </a>
                              </div>
                              <div className="col-md-6 mb-1">
                                <strong>Canonical URL:</strong>{' '}
                                <span className="text-break">{art.canonical_url || art.url}</span>
                              </div>
                              <div className="col-md-6 mb-1">
                                <strong>Publication (UTC):</strong> {art.published_date || 'N/A'}
                              </div>
                              <div className="col-md-6 mb-1">
                                <strong>Collected At:</strong> {art.collection_timestamp || 'N/A'}
                              </div>
                              {art.crawled_url_id && (
                                <div className="col-md-6 mb-1">
                                  <strong>DB Record ID:</strong> CrawledURL #{art.crawled_url_id}
                                </div>
                              )}
                              {art.category && (
                                <div className="col-md-6 mb-1">
                                  <strong>Category:</strong> {art.category}
                                </div>
                              )}
                            </div>
                          </div>
                        </div>
                      )}
                    </div>
                  </div>
                )
              })
            )}
          </div>
        </div>
      )}
    </div>
  )
}
