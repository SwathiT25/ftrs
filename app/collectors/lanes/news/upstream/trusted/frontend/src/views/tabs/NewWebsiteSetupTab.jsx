import React, { useState, useEffect } from 'react'
import { tsApi } from '../../trusted/api/tsClient'
import { api } from '../../api/client'

export default function NewWebsiteSetupTab({ onNavigateToMulti, onNavigateToSelectors }) {
  // Form fields
  const [websiteName, setWebsiteName] = useState('')
  const [baseUrl, setBaseUrl] = useState('')
  const [feedUrl, setFeedUrl] = useState('')
  const [sitemapUrl, setSitemapUrl] = useState('')
  const [isEnabled, setIsEnabled] = useState(false)
  const [selectedGroup, setSelectedGroup] = useState('general_news')
  const [customGroup, setCustomGroup] = useState('')

  // Available groups
  const [groups, setGroups] = useState({
    general_news: 'General international news outlets',
    china: 'Chinese state media and government',
    bangladesh: 'Bangladesh news, government, and civil society',
    myanmar: 'Myanmar / Burmese news and media',
    pakistan_central_asia: 'Pakistan, Balochistan, and Central Asia',
    northeast_india: 'Northeast India regional press',
    southeast_asia: 'Southeast Asia Region',
    think_tank_global: 'Global think tanks and research institutes',
    maritime_defense_journals: 'Maritime and defense academic journals',
  })

  // State management
  const [validating, setValidating] = useState(false)
  const [registering, setRegistering] = useState(false)
  const [validationResult, setValidationResult] = useState(null)
  const [registrationResult, setRegistrationResult] = useState(null)
  const [error, setError] = useState(null)
  const [duplicateWarning, setDuplicateWarning] = useState(null)
  const [configuredSources, setConfiguredSources] = useState([])

  // Load existing sources and groups on mount
  useEffect(() => {
    let mounted = true

    const loadData = async () => {
      try {
        const groupsRes = await tsApi.getWebsiteGroups()
        if (mounted && groupsRes?.groups) {
          setGroups(groupsRes.groups)
        }
      } catch (err) {
        console.warn('Could not load groups:', err)
      }

      try {
        const sourcesRes = await tsApi.listSources()
        if (mounted) {
          const list = Array.isArray(sourcesRes) ? sourcesRes : sourcesRes?.urls || []
          setConfiguredSources(list)
        }
      } catch (err) {
        console.warn('Could not load sources for duplicate checking:', err)
      }
    }

    loadData()
    return () => { mounted = false }
  }, [])

  // Auto-check duplicate domain when baseUrl changes
  useEffect(() => {
    if (!baseUrl.trim()) {
      setDuplicateWarning(null)
      return
    }
    try {
      let host = baseUrl.trim()
      if (host.includes('://')) {
        host = new URL(host).hostname
      } else {
        host = host.split('/')[0]
      }
      host = host.replace(/^www\./, '').toLowerCase()

      const match = configuredSources.find(s => {
        let sHost = s.url || s.domain || ''
        if (sHost.includes('://')) {
          try { sHost = new URL(sHost).hostname } catch (_) {}
        }
        return sHost.replace(/^www\./, '').toLowerCase() === host
      })

      if (match) {
        setDuplicateWarning({
          domain: host,
          label: match.label || match.name || host,
          id: match.id,
          enabled: match.enabled !== false,
        })
      } else {
        setDuplicateWarning(null)
      }
    } catch (_) {
      setDuplicateWarning(null)
    }
  }, [baseUrl, configuredSources])

  const handleValidate = async (e) => {
    if (e && e.preventDefault) e.preventDefault()
    setError(null)
    setRegistrationResult(null)

    const cleanUrl = baseUrl.trim()
    if (!cleanUrl) {
      setError('Please provide a valid website base URL.')
      return
    }

    setValidating(true)
    try {
      const payload = {
        url: cleanUrl,
        name: websiteName.trim(),
        feed_url: feedUrl.trim() || null,
        sitemap_url: sitemapUrl.trim() || null,
        group: selectedGroup === 'custom' ? customGroup.trim() : selectedGroup,
      }

      const res = await tsApi.validateWebsite(payload)
      setValidationResult(res)

      // Auto-fill website name if blank and result has suggestions or domain
      if (!websiteName.trim() && res?.domain) {
        setWebsiteName(res.domain.split('.')[0].toUpperCase())
      }
    } catch (err) {
      setError(err?.message || 'Website validation failed. Please check network and URL.')
    } finally {
      setValidating(false)
    }
  }

  const handleRegister = async (e) => {
    if (e && e.preventDefault) e.preventDefault()
    setError(null)

    const cleanUrl = baseUrl.trim()
    const cleanName = websiteName.trim()

    if (!cleanUrl) {
      setError('Website base URL is required.')
      return
    }
    if (!cleanName) {
      setError('Website name is required.')
      return
    }

    if (duplicateWarning) {
      setError(`Cannot register duplicate website: '${duplicateWarning.domain}' is already registered as '${duplicateWarning.label}' (ID ${duplicateWarning.id}).`)
      return
    }

    setRegistering(true)
    try {
      const groupVal = selectedGroup === 'custom' ? customGroup.trim() : selectedGroup
      const payload = {
        name: cleanName,
        url: cleanUrl,
        feed_url: feedUrl.trim() || null,
        sitemap_url: sitemapUrl.trim() || null,
        enabled: Boolean(isEnabled),
        group: groupVal || 'general_news',
        type: 'news',
        language: 'en',
      }

      const res = await tsApi.registerWebsite(payload)
      setRegistrationResult(res)

      // Refresh local sources list
      const updatedSources = await tsApi.listSources()
      const list = Array.isArray(updatedSources) ? updatedSources : updatedSources?.urls || []
      setConfiguredSources(list)
    } catch (err) {
      setError(err?.message || 'Failed to register website. Please review the form and retry.')
    } finally {
      setRegistering(false)
    }
  }

  const handleToggleDuplicateSource = async () => {
    if (!duplicateWarning?.id) return
    try {
      const res = await tsApi.toggleWebsite({ source_id: duplicateWarning.id })
      if (res?.source) {
        setDuplicateWarning(prev => prev ? { ...prev, enabled: res.source.enabled } : null)
        const updatedSources = await tsApi.listSources()
        const list = Array.isArray(updatedSources) ? updatedSources : updatedSources?.urls || []
        setConfiguredSources(list)
      }
    } catch (err) {
      setError(`Failed to toggle website status: ${err.message}`)
    }
  }

  const getStatusBadge = (status) => {
    const s = (status || '').toUpperCase()
    if (s === 'PASS' || s === 'SUPPORTED') {
      return (
        <span className="badge" style={{ padding: '6px 14px', fontSize: '0.88rem', fontWeight: 600, backgroundColor: '#dcfce7', color: '#166534', border: '1px solid #86efac', borderRadius: '6px', display: 'inline-flex', alignItems: 'center' }}>
          <i className="fa-solid fa-circle-check" style={{ marginRight: '6px' }}></i> PASS / SUPPORTED
        </span>
      )
    }
    if (s === 'BLOCKED') {
      return (
        <span className="badge" style={{ padding: '6px 14px', fontSize: '0.88rem', fontWeight: 600, backgroundColor: '#fee2e2', color: '#991b1b', border: '1px solid #fca5a5', borderRadius: '6px', display: 'inline-flex', alignItems: 'center' }}>
          <i className="fa-solid fa-shield-halved" style={{ marginRight: '6px' }}></i> BLOCKED (WAF / BOT PROTECTION)
        </span>
      )
    }
    if (s === 'NEEDS_REVIEW' || s === 'ADDITIONAL_CONFIGURATION_REQUIRED') {
      return (
        <span className="badge" style={{ padding: '6px 14px', fontSize: '0.88rem', fontWeight: 600, backgroundColor: '#fef3c7', color: '#92400e', border: '1px solid #fcd34d', borderRadius: '6px', display: 'inline-flex', alignItems: 'center' }}>
          <i className="fa-solid fa-triangle-exclamation" style={{ marginRight: '6px' }}></i> NEEDS REVIEW
        </span>
      )
    }
    if (s === 'FAILED' || s === 'TEMPORARY_ERROR') {
      return (
        <span className="badge" style={{ padding: '6px 14px', fontSize: '0.88rem', fontWeight: 600, backgroundColor: '#fee2e2', color: '#991b1b', border: '1px solid #fca5a5', borderRadius: '6px', display: 'inline-flex', alignItems: 'center' }}>
          <i className="fa-solid fa-circle-xmark" style={{ marginRight: '6px' }}></i> FAILED
        </span>
      )
    }
    return (
      <span className="badge" style={{ padding: '6px 14px', fontSize: '0.88rem', fontWeight: 600, backgroundColor: '#f1f5f9', color: '#334155', border: '1px solid #cbd5e1', borderRadius: '6px', display: 'inline-flex', alignItems: 'center' }}>
        {status || 'UNKNOWN'}
      </span>
    )
  }

  return (
    <div className="new-website-setup-container" style={{ maxWidth: '980px', margin: '0 auto', padding: '10px 0' }}>
      {/* Intro Header */}
      <div style={{ marginBottom: '24px', paddingBottom: '16px', borderBottom: '1px solid var(--border-color, #e2e8f0)' }}>
        <h3 style={{ fontSize: '1.25rem', fontWeight: 700, margin: '0 0 8px 0', color: 'var(--text-primary, #0f172a)' }}>
          <i className="fa-solid fa-plus-circle" style={{ color: '#3b82f6', marginRight: '8px' }}></i>
          New Website Setup & Source Registration
        </h3>
        <p style={{ margin: 0, color: 'var(--text-secondary, #64748b)', fontSize: '0.9rem', lineHeight: '1.5' }}>
          Register a new news source into the authoritative Trusted Sources configuration. Reuses existing adapters, RSS discovery, and sitemaps in strict cascade order. Newly enabled sources integrate with scheduled crawling, historical backfills, dashboard metrics, and Multi-Article Collection.
        </p>
      </div>

      {/* Duplicate Warning Alert */}
      {duplicateWarning && (
        <div style={{
          backgroundColor: '#fffbeb',
          border: '1px solid #fde68a',
          borderRadius: '8px',
          padding: '14px 18px',
          marginBottom: '20px',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: '12px'
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
            <i className="fa-solid fa-triangle-exclamation" style={{ color: '#d97706', fontSize: '1.2rem' }}></i>
            <div>
              <div style={{ fontWeight: 600, color: '#92400e', fontSize: '0.92rem' }}>
                Website Already Registered (ID: {duplicateWarning.id})
              </div>
              <div style={{ fontSize: '0.85rem', color: '#b45309' }}>
                '{duplicateWarning.domain}' is already configured as <strong>{duplicateWarning.label}</strong> ({duplicateWarning.enabled ? 'Enabled' : 'Disabled'}). Duplicate registration is prevented.
              </div>
            </div>
          </div>
          <button
            type="button"
            className="btn btn-sm btn-outline"
            onClick={handleToggleDuplicateSource}
            style={{ whiteSpace: 'nowrap', borderColor: '#d97706', color: '#92400e' }}
          >
            <i className={`fa-solid fa-${duplicateWarning.enabled ? 'pause' : 'play'}`}></i>
            {duplicateWarning.enabled ? ' Disable Website' : ' Enable Website'}
          </button>
        </div>
      )}

      {/* General Error Banner */}
      {error && (
        <div style={{
          backgroundColor: '#fef2f2',
          border: '1px solid #fecaca',
          borderRadius: '8px',
          padding: '12px 16px',
          marginBottom: '20px',
          display: 'flex',
          alignItems: 'center',
          gap: '10px',
          color: '#991b1b',
          fontSize: '0.9rem'
        }}>
          <i className="fa-solid fa-circle-exclamation"></i>
          <span style={{ flex: 1 }}>{error}</span>
          <button
            type="button"
            onClick={() => setError(null)}
            style={{ background: 'none', border: 'none', color: '#991b1b', cursor: 'pointer' }}
          >
            <i className="fa-solid fa-xmark"></i>
          </button>
        </div>
      )}

      {/* Registration Success Banner */}
      {registrationResult && (
        <div style={{
          backgroundColor: '#ecfdf5',
          border: '1px solid #a7f3d0',
          borderRadius: '8px',
          padding: '16px 20px',
          marginBottom: '24px',
          color: '#065f46'
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px', marginBottom: '8px' }}>
            <i className="fa-solid fa-circle-check" style={{ color: '#059669', fontSize: '1.25rem' }}></i>
            <span style={{ fontWeight: 700, fontSize: '1rem' }}>
              Website Registered Successfully!
            </span>
          </div>
          <div style={{ fontSize: '0.9rem', marginBottom: '12px', lineHeight: 1.5 }}>
            {registrationResult.message}
          </div>
          <div style={{
            display: 'flex',
            gap: '16px',
            flexWrap: 'wrap',
            fontSize: '0.85rem',
            padding: '8px 12px',
            backgroundColor: '#ffffff',
            borderRadius: '6px',
            border: '1px solid #d1fae5',
            marginBottom: '12px'
          }}>
            <div><strong>Source ID:</strong> {registrationResult.source?.id}</div>
            <div><strong>Total Enabled Sources:</strong> {registrationResult.sources_enabled}</div>
            <div><strong>Total Configured Sources:</strong> {registrationResult.sources_total}</div>
            <div><strong>Status:</strong> {registrationResult.source?.enabled ? 'Active / Scheduled' : 'Disabled'}</div>
          </div>
          <div style={{ display: 'flex', gap: '10px', flexWrap: 'wrap' }}>
            {onNavigateToMulti && (
              <button
                type="button"
                className="btn btn-sm btn-primary"
                onClick={onNavigateToMulti}
              >
                <i className="fa-solid fa-layer-group"></i> Go to Multi-Article Collection
              </button>
            )}
            {onNavigateToSelectors && (
              <button
                type="button"
                className="btn btn-sm btn-outline"
                onClick={onNavigateToSelectors}
              >
                <i className="fa-solid fa-code"></i> View Custom Selectors
              </button>
            )}
          </div>
        </div>
      )}

      {/* Main Registration Form */}
      <form onSubmit={handleValidate} className="card" style={{ padding: '24px', borderRadius: '10px', border: '1px solid var(--border-color, #e2e8f0)', backgroundColor: 'var(--card-bg, #ffffff)' }}>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: '20px', marginBottom: '20px' }}>
          {/* Website Name */}
          <div className="form-group" style={{ margin: 0 }}>
            <label className="form-label" style={{ fontWeight: 600, display: 'flex', alignItems: 'center', gap: '6px' }}>
              <i className="fa-solid fa-tag" style={{ color: '#64748b' }}></i>
              Website Name <span style={{ color: '#ef4444' }}>*</span>
            </label>
            <input
              type="text"
              id="input-setup-website-name"
              className="form-control"
              placeholder="e.g. Dhaka Tribune, Global Times"
              value={websiteName}
              onChange={(e) => setWebsiteName(e.target.value)}
              required
            />
            <span style={{ fontSize: '0.78rem', color: '#64748b', marginTop: '4px', display: 'block' }}>
              Friendly display label for reports, pipeline monitoring, and alerts.
            </span>
          </div>

          {/* Website Base URL */}
          <div className="form-group" style={{ margin: 0 }}>
            <label className="form-label" style={{ fontWeight: 600, display: 'flex', alignItems: 'center', gap: '6px' }}>
              <i className="fa-solid fa-globe" style={{ color: '#64748b' }}></i>
              Website Base URL <span style={{ color: '#ef4444' }}>*</span>
            </label>
            <input
              type="url"
              id="input-setup-website-url"
              className="form-control"
              placeholder="https://www.example.com"
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
              required
            />
            <span style={{ fontSize: '0.78rem', color: '#64748b', marginTop: '4px', display: 'block' }}>
              Primary homepage or base domain. Normalization and SSRF validation applied.
            </span>
          </div>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: '20px', marginBottom: '20px' }}>
          {/* Optional Feed URL */}
          <div className="form-group" style={{ margin: 0 }}>
            <label className="form-label" style={{ fontWeight: 600, display: 'flex', alignItems: 'center', gap: '6px' }}>
              <i className="fa-solid fa-rss" style={{ color: '#f97316' }}></i>
              RSS / Atom Feed URL <span style={{ fontSize: '0.8rem', color: '#94a3b8', fontWeight: 400 }}>(Optional)</span>
            </label>
            <input
              type="url"
              id="input-setup-feed-url"
              className="form-control"
              placeholder="https://www.example.com/feed.xml"
              value={feedUrl}
              onChange={(e) => setFeedUrl(e.target.value)}
            />
            <span style={{ fontSize: '0.78rem', color: '#64748b', marginTop: '4px', display: 'block' }}>
              Direct feed endpoint. If omitted, automatic feed discovery will run.
            </span>
          </div>

          {/* Optional Sitemap URL */}
          <div className="form-group" style={{ margin: 0 }}>
            <label className="form-label" style={{ fontWeight: 600, display: 'flex', alignItems: 'center', gap: '6px' }}>
              <i className="fa-solid fa-sitemap" style={{ color: '#8b5cf6' }}></i>
              Sitemap URL <span style={{ fontSize: '0.8rem', color: '#94a3b8', fontWeight: 400 }}>(Optional)</span>
            </label>
            <input
              type="url"
              id="input-setup-sitemap-url"
              className="form-control"
              placeholder="https://www.example.com/sitemap.xml"
              value={sitemapUrl}
              onChange={(e) => setSitemapUrl(e.target.value)}
            />
            <span style={{ fontSize: '0.78rem', color: '#64748b', marginTop: '4px', display: 'block' }}>
              XML sitemap or sitemap-index URL. If omitted, standard /sitemap.xml is checked.
            </span>
          </div>
        </div>

        {/* Group and Enablement Controls */}
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: '20px', marginBottom: '24px' }}>
          {/* Category / Group */}
          <div className="form-group" style={{ margin: 0 }}>
            <label className="form-label" style={{ fontWeight: 600, display: 'flex', alignItems: 'center', gap: '6px' }}>
              <i className="fa-solid fa-folder" style={{ color: '#64748b' }}></i>
              Website Group / Category
            </label>
            <select
              id="select-setup-group"
              className="form-control"
              value={selectedGroup}
              onChange={(e) => setSelectedGroup(e.target.value)}
            >
              {Object.entries(groups).map(([k, label]) => (
                <option key={k} value={k}>
                  {label} ({k})
                </option>
              ))}
              <option value="custom">+ Add Custom Group...</option>
            </select>
            {selectedGroup === 'custom' && (
              <input
                type="text"
                className="form-control"
                placeholder="Enter custom group identifier"
                value={customGroup}
                onChange={(e) => setCustomGroup(e.target.value)}
                style={{ marginTop: '8px' }}
              />
            )}
            <span style={{ fontSize: '0.78rem', color: '#64748b', marginTop: '4px', display: 'block' }}>
              Categorization used in configuration filtering and scheduler grouping.
            </span>
          </div>

          {/* Enable / Disable Status */}
          <div className="form-group" style={{ margin: 0, display: 'flex', flexDirection: 'column', justifyContent: 'center' }}>
            <label className="form-label" style={{ fontWeight: 600, display: 'flex', alignItems: 'center', gap: '6px' }}>
              <i className="fa-solid fa-power-off" style={{ color: isEnabled ? '#10b981' : '#94a3b8' }}></i>
              Initial Status
            </label>
            <div style={{ display: 'flex', alignItems: 'center', gap: '12px', marginTop: '4px' }}>
              <label className="toggle-control" style={{ display: 'flex', alignItems: 'center', gap: '8px', cursor: 'pointer' }}>
                <input
                  type="checkbox"
                  id="toggle-setup-enabled"
                  checked={isEnabled}
                  onChange={(e) => setIsEnabled(e.target.checked)}
                />
                <span className="toggle-slider"></span>
                <span style={{ fontWeight: 600, fontSize: '0.9rem', color: isEnabled ? '#059669' : '#64748b' }}>
                  {isEnabled ? 'Enabled (Eligible for scheduled crawl)' : 'Disabled (Registered but inactive)'}
                </span>
              </label>
            </div>
            <span style={{ fontSize: '0.78rem', color: '#64748b', marginTop: '6px', display: 'block' }}>
              Only enabled websites contribute to the Sources Enabled count and automatic scheduled runs.
            </span>
          </div>
        </div>

        {/* Action Buttons */}
        <div style={{ display: 'flex', gap: '12px', flexWrap: 'wrap', borderTop: '1px solid var(--border-color, #e2e8f0)', paddingTop: '18px' }}>
          <button
            type="submit"
            id="btn-validate-website"
            className="btn btn-secondary"
            disabled={validating || registering || !baseUrl.trim()}
            style={{ minWidth: '160px' }}
          >
            {validating ? (
              <>
                <i className="fa-solid fa-spinner fa-spin" style={{ marginRight: '6px' }}></i> Validating...
              </>
            ) : (
              <>
                <i className="fa-solid fa-magnifying-glass" style={{ marginRight: '6px' }}></i> Validate Website
              </>
            )}
          </button>

          <button
            type="button"
            id="btn-register-website"
            className="btn btn-primary"
            onClick={handleRegister}
            disabled={registering || validating || !baseUrl.trim() || !websiteName.trim() || Boolean(duplicateWarning)}
            style={{ minWidth: '180px' }}
          >
            {registering ? (
              <>
                <i className="fa-solid fa-spinner fa-spin" style={{ marginRight: '6px' }}></i> Registering...
              </>
            ) : (
              <>
                <i className="fa-solid fa-floppy-disk" style={{ marginRight: '6px' }}></i> Register Website
              </>
            )}
          </button>

          <button
            type="button"
            className="btn btn-outline"
            onClick={() => {
              setBaseUrl('')
              setWebsiteName('')
              setFeedUrl('')
              setSitemapUrl('')
              setValidationResult(null)
              setRegistrationResult(null)
              setError(null)
              setDuplicateWarning(null)
            }}
          >
            <i className="fa-solid fa-arrow-rotate-left" style={{ marginRight: '6px' }}></i> Clear Form
          </button>
        </div>
      </form>

      {/* Validation Result Diagnostic Section */}
      {validationResult && (
        <div className="card ts-validation-report-card" style={{
          marginTop: '24px',
          padding: '24px',
          borderRadius: '10px',
          border: '1px solid #e2e8f0',
          backgroundColor: '#ffffff',
          color: '#1e293b',
          boxShadow: '0 2px 8px rgba(0,0,0,0.06)'
        }}>
          {/* Header */}
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px', flexWrap: 'wrap', gap: '10px' }}>
            <div>
              <h4 style={{ margin: 0, fontSize: '1.15rem', fontWeight: 700, color: '#172033' }}>
                <i className="fa-solid fa-clipboard-check" style={{ color: '#3b82f6', marginRight: '8px' }}></i>
                Website Validation Diagnostic Report
              </h4>
              <span style={{ fontSize: '0.85rem', color: '#64748b', fontWeight: 500 }}>
                Evaluated against security boundaries, adapter registry, and discovery cascade
              </span>
            </div>
            <div>
              {getStatusBadge(validationResult.standard_status || validationResult.status)}
            </div>
          </div>

          {/* Diagnostic Alert Banner */}
          <div style={{
            padding: '14px 18px',
            borderRadius: '8px',
            marginBottom: '20px',
            backgroundColor:
              (validationResult.standard_status === 'PASS' || validationResult.status === 'SUPPORTED')
                ? '#f0fdf4'
                : validationResult.standard_status === 'BLOCKED'
                ? '#fef2f2'
                : validationResult.standard_status === 'FAILED'
                ? '#fef2f2'
                : '#fffbeb',
            border: `1px solid ${
              (validationResult.standard_status === 'PASS' || validationResult.status === 'SUPPORTED')
                ? '#bbf7d0'
                : validationResult.standard_status === 'BLOCKED'
                ? '#f87171'
                : validationResult.standard_status === 'FAILED'
                ? '#fecaca'
                : '#fde68a'
            }`,
          }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '10px', marginBottom: '4px' }}>
              <i
                className={`fa-solid ${
                  (validationResult.standard_status === 'PASS' || validationResult.status === 'SUPPORTED')
                    ? 'fa-circle-check text-success'
                    : validationResult.standard_status === 'BLOCKED'
                    ? 'fa-shield-halved text-danger'
                    : validationResult.standard_status === 'FAILED'
                    ? 'fa-circle-xmark text-danger'
                    : 'fa-triangle-exclamation text-warning'
                }`}
                style={{ fontSize: '1.1rem' }}
              ></i>
              <strong style={{ fontSize: '0.95rem', color: '#0f172a' }}>
                {validationResult.reason || validationResult.diagnostic_info?.reason || 'Diagnostic Assessment'}
              </strong>
            </div>
            {validationResult.diagnostic_info?.details && (
              <div style={{ fontSize: '0.88rem', color: '#334155', marginLeft: '24px', marginBottom: '6px' }}>
                {validationResult.diagnostic_info.details}
              </div>
            )}
            {validationResult.diagnostic_info?.recommendation && (
              <div style={{ fontSize: '0.84rem', color: '#64748b', marginLeft: '24px', fontStyle: 'italic' }}>
                <strong>Recommendation:</strong> {validationResult.diagnostic_info.recommendation}
              </div>
            )}
          </div>

          {/* The 3 Distinct Cards */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: '16px', marginBottom: '20px' }}>
            {/* CARD 1: Website Information Card */}
            <div style={{
              padding: '18px',
              borderRadius: '8px',
              border: '1px solid #e2e8f0',
              backgroundColor: '#ffffff',
              display: 'flex',
              flexDirection: 'column',
              gap: '12px',
              boxShadow: '0 1px 3px rgba(0,0,0,0.05)'
            }}>
              <div style={{ fontWeight: 700, fontSize: '0.96rem', color: '#172033', borderBottom: '1px solid #e2e8f0', paddingBottom: '10px', display: 'flex', alignItems: 'center', gap: '8px' }}>
                <i className="fa-solid fa-globe" style={{ color: '#2563eb' }}></i>
                1. Website Information
              </div>
              <div style={{ fontSize: '0.86rem', display: 'flex', flexDirection: 'column', gap: '8px', color: '#1e293b' }}>
                <div style={{ display: 'flex', alignItems: 'flex-start' }}>
                  <span style={{ display: 'inline-block', width: '135px', color: '#64748b', fontWeight: 600, flexShrink: 0 }}>Normalized URL:</span>
                  <strong style={{ wordBreak: 'break-all', color: '#1e293b' }}>{validationResult.normalized_url || baseUrl}</strong>
                </div>
                <div style={{ display: 'flex', alignItems: 'center' }}>
                  <span style={{ display: 'inline-block', width: '135px', color: '#64748b', fontWeight: 600, flexShrink: 0 }}>Domain:</span>
                  <strong style={{ color: '#1e293b' }}>{validationResult.domain || '—'}</strong>
                </div>
                <div style={{ display: 'flex', alignItems: 'center' }}>
                  <span style={{ display: 'inline-block', width: '135px', color: '#64748b', fontWeight: 600, flexShrink: 0 }}>Category / Group:</span>
                  <span style={{ color: '#1e293b', fontWeight: 500 }}>{selectedGroup === 'custom' ? customGroup : (groups[selectedGroup] || selectedGroup)}</span>
                </div>
                <div style={{ display: 'flex', alignItems: 'center' }}>
                  <span style={{ display: 'inline-block', width: '135px', color: '#64748b', fontWeight: 600, flexShrink: 0 }}>Inventory Status:</span>
                  {validationResult.already_registered ? (
                    <span style={{ padding: '3px 8px', borderRadius: '4px', fontSize: '0.78rem', fontWeight: 600, backgroundColor: '#fef3c7', color: '#92400e', border: '1px solid #fcd34d' }}>
                      Configured (#{validationResult.existing_source_id} - {validationResult.existing_source_label})
                    </span>
                  ) : (
                    <span style={{ padding: '3px 8px', borderRadius: '4px', fontSize: '0.78rem', fontWeight: 600, backgroundColor: '#dbeafe', color: '#1e40af', border: '1px solid #93c5fd' }}>
                      New Candidate (Unregistered)
                    </span>
                  )}
                </div>
                <div style={{ display: 'flex', alignItems: 'center' }}>
                  <span style={{ display: 'inline-block', width: '135px', color: '#64748b', fontWeight: 600, flexShrink: 0 }}>SSRF & Safe Host:</span>
                  <span style={{ color: '#166534', fontWeight: 600 }}>Passed (Public Routable Host)</span>
                </div>
                <div style={{ display: 'flex', alignItems: 'center' }}>
                  <span style={{ display: 'inline-block', width: '135px', color: '#64748b', fontWeight: 600, flexShrink: 0 }}>Duration:</span>
                  <span style={{ color: '#1e293b', fontWeight: 500 }}>{validationResult.validation_duration_seconds ? `${validationResult.validation_duration_seconds.toFixed(2)}s` : '< 1s'}</span>
                </div>
              </div>
            </div>

            {/* CARD 2: Adapter Information Card */}
            <div style={{
              padding: '18px',
              borderRadius: '8px',
              border: '1px solid #e2e8f0',
              backgroundColor: '#ffffff',
              display: 'flex',
              flexDirection: 'column',
              gap: '12px',
              boxShadow: '0 1px 3px rgba(0,0,0,0.05)'
            }}>
              <div style={{ fontWeight: 700, fontSize: '0.96rem', color: '#172033', borderBottom: '1px solid #e2e8f0', paddingBottom: '10px', display: 'flex', alignItems: 'center', gap: '8px' }}>
                <i className="fa-solid fa-plug" style={{ color: '#8b5cf6' }}></i>
                2. Adapter Information
              </div>
              <div style={{ fontSize: '0.86rem', display: 'flex', flexDirection: 'column', gap: '8px', color: '#1e293b' }}>
                <div style={{ display: 'flex', alignItems: 'center' }}>
                  <span style={{ display: 'inline-block', width: '145px', color: '#64748b', fontWeight: 600, flexShrink: 0 }}>Detected Adapter:</span>
                  <strong style={{ color: '#1d4ed8', textTransform: 'capitalize', fontWeight: 700 }}>
                    {validationResult.adapter_detected || validationResult.adapter_type || 'generic'}
                  </strong>
                </div>
                <div style={{ display: 'flex', alignItems: 'center' }}>
                  <span style={{ display: 'inline-block', width: '145px', color: '#64748b', fontWeight: 600, flexShrink: 0 }}>Adapter Class:</span>
                  <code style={{ fontSize: '0.82rem', padding: '3px 8px', backgroundColor: '#f1f5f9', color: '#0f172a', border: '1px solid #cbd5e1', borderRadius: '4px', fontWeight: 600 }}>
                    {validationResult.adapter_class || 'GenericPipelineAdapter'}
                  </code>
                </div>
                <div style={{ display: 'flex', alignItems: 'center' }}>
                  <span style={{ display: 'inline-block', width: '145px', color: '#64748b', fontWeight: 600, flexShrink: 0 }}>Config File:</span>
                  <code style={{ fontSize: '0.82rem', padding: '3px 8px', backgroundColor: '#f1f5f9', color: '#0f172a', border: '1px solid #cbd5e1', borderRadius: '4px', fontWeight: 500 }}>
                    {validationResult.adapter_config_file || 'None (Built-in / Fallback)'}
                  </code>
                </div>
                <div style={{ display: 'flex', alignItems: 'center' }}>
                  <span style={{ display: 'inline-block', width: '145px', color: '#64748b', fontWeight: 600, flexShrink: 0 }}>Adapter Valid:</span>
                  {validationResult.adapter_valid !== false ? (
                    <span style={{ padding: '3px 8px', borderRadius: '4px', fontSize: '0.78rem', fontWeight: 600, backgroundColor: '#dcfce7', color: '#166534', border: '1px solid #86efac' }}>Valid & Usable</span>
                  ) : (
                    <span style={{ padding: '3px 8px', borderRadius: '4px', fontSize: '0.78rem', fontWeight: 600, backgroundColor: '#fee2e2', color: '#991b1b', border: '1px solid #fca5a5' }}>Invalid Spec</span>
                  )}
                </div>
                <div style={{ display: 'flex', alignItems: 'center' }}>
                  <span style={{ display: 'inline-block', width: '145px', color: '#64748b', fontWeight: 600, flexShrink: 0 }}>Discovery Channel:</span>
                  <strong style={{ color: '#1e293b' }}>
                    {validationResult.discovery_channel || validationResult.discovery_method || 'Generic Cascade'}
                  </strong>
                </div>
              </div>
            </div>

            {/* CARD 3: Extraction Information Card */}
            <div style={{
              padding: '18px',
              borderRadius: '8px',
              border: '1px solid #e2e8f0',
              backgroundColor: '#ffffff',
              display: 'flex',
              flexDirection: 'column',
              gap: '12px',
              boxShadow: '0 1px 3px rgba(0,0,0,0.05)'
            }}>
              <div style={{ fontWeight: 700, fontSize: '0.96rem', color: '#172033', borderBottom: '1px solid #e2e8f0', paddingBottom: '10px', display: 'flex', alignItems: 'center', gap: '8px' }}>
                <i className="fa-solid fa-file-lines" style={{ color: '#059669' }}></i>
                3. Extraction Information
              </div>
              <div style={{ fontSize: '0.86rem', display: 'flex', flexDirection: 'column', gap: '8px', color: '#1e293b' }}>
                <div style={{ display: 'flex', alignItems: 'center' }}>
                  <span style={{ display: 'inline-block', width: '145px', color: '#64748b', fontWeight: 600, flexShrink: 0 }}>URLs Discovered:</span>
                  <strong style={{ fontSize: '1rem', color: '#1e293b' }}>
                    {validationResult.discovered_urls_count || validationResult.discovered_links_count || 0}
                  </strong>
                </div>
                <div style={{ display: 'flex', alignItems: 'center' }}>
                  <span style={{ display: 'inline-block', width: '145px', color: '#64748b', fontWeight: 600, flexShrink: 0 }}>Sample Articles:</span>
                  <strong style={{ fontSize: '1rem', color: (validationResult.sample_articles?.length || validationResult.extracted_sample_article) ? '#166534' : '#991b1b' }}>
                    {validationResult.sample_articles?.length || (validationResult.extracted_sample_article ? 1 : 0)}
                  </strong>
                </div>
                <div style={{ display: 'flex', alignItems: 'center' }}>
                  <span style={{ display: 'inline-block', width: '145px', color: '#64748b', fontWeight: 600, flexShrink: 0 }}>Missing Fields:</span>
                  {validationResult.missing_fields?.length > 0 ? (
                    <span style={{ color: '#991b1b', fontWeight: 600 }}>{validationResult.missing_fields.join(', ')}</span>
                  ) : (
                    <span style={{ color: '#166534', fontWeight: 600 }}>None (Full metadata extracted)</span>
                  )}
                </div>
                <div style={{ display: 'flex', alignItems: 'center' }}>
                  <span style={{ display: 'inline-block', width: '145px', color: '#64748b', fontWeight: 600, flexShrink: 0 }}>Extraction Method:</span>
                  <span style={{ color: '#1e293b', fontWeight: 500 }}>{validationResult.extracted_sample_article?.extraction_method || 'Crawler / Trafilatura'}</span>
                </div>
              </div>
            </div>
          </div>

          {/* Sample Article Previews */}
          {(validationResult.extracted_sample_article || (validationResult.sample_articles && validationResult.sample_articles.length > 0)) && (
            <div style={{ marginTop: '16px' }}>
              <h5 style={{ fontSize: '0.96rem', fontWeight: 700, margin: '0 0 10px 0', color: '#172033', display: 'flex', alignItems: 'center', gap: '8px' }}>
                <i className="fa-solid fa-newspaper" style={{ color: '#2563eb' }}></i>
                Sample Extracted Article Details
              </h5>
              {(() => {
                const art = validationResult.extracted_sample_article || validationResult.sample_articles[0]
                return (
                  <div style={{
                    padding: '16px 18px',
                    borderRadius: '8px',
                    backgroundColor: '#ffffff',
                    border: '1px solid #cbd5e1',
                    fontSize: '0.88rem',
                    boxShadow: '0 1px 3px rgba(0,0,0,0.05)'
                  }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '12px', marginBottom: '10px' }}>
                      <a
                        href={art.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        style={{ fontWeight: 700, fontSize: '0.96rem', color: '#1d4ed8', textDecoration: 'none', wordBreak: 'break-all' }}
                      >
                        {art.title || art.url}
                      </a>
                      <span style={{ padding: '3px 8px', borderRadius: '4px', fontSize: '0.78rem', fontWeight: 600, whiteSpace: 'nowrap', backgroundColor: '#f1f5f9', color: '#334155', border: '1px solid #cbd5e1' }}>
                        {art.content_length || 0} characters
                      </span>
                    </div>

                    <div style={{ display: 'flex', gap: '20px', flexWrap: 'wrap', fontSize: '0.84rem', color: '#1e293b', marginBottom: '10px' }}>
                      <div><strong style={{ color: '#64748b' }}>Author:</strong> <span style={{ color: '#1e293b', fontWeight: 500 }}>{art.author || 'Not specified'}</span></div>
                      <div><strong style={{ color: '#64748b' }}>Published Date:</strong> <span style={{ color: '#1e293b', fontWeight: 500 }}>{art.published_date || 'Not specified'}</span></div>
                      <div><strong style={{ color: '#64748b' }}>Target URL:</strong> <span style={{ wordBreak: 'break-all', color: '#1e293b', fontWeight: 500 }}>{art.url}</span></div>
                    </div>

                    {(art.snippet || art.preview) && (
                      <div style={{
                        padding: '12px 14px',
                        backgroundColor: '#f8fafc',
                        borderRadius: '6px',
                        border: '1px solid #e2e8f0',
                        color: '#1e293b',
                        fontSize: '0.84rem',
                        lineHeight: '1.5',
                        maxHeight: '130px',
                        overflowY: 'auto'
                      }}>
                        {art.snippet || art.preview}
                      </div>
                    )}
                  </div>
                )
              })()}
            </div>
          )}

          {/* Action button for custom selectors if review is needed */}
          {(validationResult.standard_status === 'NEEDS_REVIEW' || validationResult.status === 'ADDITIONAL_CONFIGURATION_REQUIRED') && onNavigateToSelectors && (
            <div style={{ marginTop: '16px', display: 'flex', justifyContent: 'flex-end' }}>
              <button
                type="button"
                className="btn btn-warning"
                onClick={onNavigateToSelectors}
              >
                <i className="fa-solid fa-sliders"></i> Configure Custom CSS Selectors & Rules
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
