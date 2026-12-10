import React, { useState, useEffect } from 'react'
import { tsApi } from '../../trusted/api/tsClient'

export default function CustomSelectorsTab({ defaultDomain = '' }) {
  const [domain, setDomain] = useState(defaultDomain)
  const [testUrl, setTestUrl] = useState('')

  // Selectors
  const [titleSelector, setTitleSelector] = useState('')
  const [contentSelector, setContentSelector] = useState('')
  const [dateSelector, setDateSelector] = useState('')
  const [authorSelector, setAuthorSelector] = useState('')
  const [articleLinkSelector, setArticleLinkSelector] = useState('')

  // State
  const [testing, setTesting] = useState(false)
  const [saving, setSaving] = useState(false)
  const [testResult, setTestResult] = useState(null)
  const [saveResult, setSaveResult] = useState(null)
  const [error, setError] = useState(null)
  const [configuredSources, setConfiguredSources] = useState([])
  const [domainSuggestions, setDomainSuggestions] = useState([])

  // Load configured sources for autocomplete
  useEffect(() => {
    let mounted = true
    const loadSources = async () => {
      try {
        const res = await tsApi.listSources()
        const list = Array.isArray(res) ? res : res?.urls || []
        if (mounted) {
          setConfiguredSources(list)
          const doms = list.map(s => {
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
        console.warn('Could not load sources for selector autocomplete:', err)
      }
    }
    loadSources()
    return () => { mounted = false }
  }, [])

  // Auto-load existing selectors when domain changes
  useEffect(() => {
    if (!domain.trim()) return
    let mounted = true
    const clean = domain.trim().toLowerCase().replace(/^https?:\/\//, '').split('/')[0].replace(/^www\./, '')

    const fetchExisting = async () => {
      try {
        const res = await tsApi.getCustomSelectors(clean)
        if (mounted && res?.selectors) {
          const s = res.selectors
          if (s.title_selector) setTitleSelector(s.title_selector)
          if (s.content_selector) setContentSelector(s.content_selector)
          if (s.date_selector) setDateSelector(s.date_selector)
          if (s.author_selector) setAuthorSelector(s.author_selector)
          if (s.article_link_selector) setArticleLinkSelector(s.article_link_selector)
        }
      } catch (_) {}
    }

    fetchExisting()
    return () => { mounted = false }
  }, [domain])

  const handleTest = async (e) => {
    if (e && e.preventDefault) e.preventDefault()
    setError(null)
    setSaveResult(null)

    const target = (testUrl || domain).trim()
    if (!target) {
      setError('Please provide a target article URL or domain to test against.')
      return
    }

    setTesting(true)
    try {
      const selectors = {
        title_selector: titleSelector.trim() || undefined,
        content_selector: contentSelector.trim() || undefined,
        date_selector: dateSelector.trim() || undefined,
        author_selector: authorSelector.trim() || undefined,
        article_link_selector: articleLinkSelector.trim() || undefined,
      }

      const res = await tsApi.testCustomSelectors({
        url: target,
        selectors,
      })
      setTestResult(res)
    } catch (err) {
      setError(err?.message || 'Testing selectors failed.')
    } finally {
      setTesting(false)
    }
  }

  const handleSave = async (e) => {
    if (e && e.preventDefault) e.preventDefault()
    setError(null)

    const cleanDomain = domain.trim().toLowerCase().replace(/^https?:\/\//, '').split('/')[0].replace(/^www\./, '')
    if (!cleanDomain) {
      setError('Please provide a valid website domain to associate these selectors with.')
      return
    }

    setSaving(true)
    try {
      const selectors = {
        title_selector: titleSelector.trim() || undefined,
        content_selector: contentSelector.trim() || undefined,
        date_selector: dateSelector.trim() || undefined,
        author_selector: authorSelector.trim() || undefined,
        article_link_selector: articleLinkSelector.trim() || undefined,
      }

      const res = await tsApi.saveCustomSelectors({
        domain: cleanDomain,
        selectors,
      })
      setSaveResult(res)
    } catch (err) {
      setError(err?.message || 'Saving custom selectors failed.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="custom-selectors-tab-container" style={{ maxWidth: '980px', margin: '0 auto', padding: '10px 0' }}>
      {/* Intro Header */}
      <div style={{ marginBottom: '24px', paddingBottom: '16px', borderBottom: '1px solid var(--border-color, #e2e8f0)' }}>
        <h3 style={{ fontSize: '1.25rem', fontWeight: 700, margin: '0 0 8px 0', color: 'var(--text-primary, #0f172a)' }}>
          <i className="fa-solid fa-code" style={{ color: '#8b5cf6', marginRight: '8px' }}></i>
          Custom CSS Selectors & Declarative Rules
        </h3>
        <p style={{ margin: 0, color: 'var(--text-secondary, #64748b)', fontSize: '0.9rem', lineHeight: '1.5' }}>
          Configure custom CSS selectors for websites requiring specific extraction rules. Saved declarative rules are persisted to <code>config/site_adapters/custom_selectors.json</code> and automatically loaded by the scraping engine for both scheduled crawls and on-demand collections.
        </p>
      </div>

      {/* Error Banner */}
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

      {/* Save Success Banner */}
      {saveResult && (
        <div style={{
          backgroundColor: '#ecfdf5',
          border: '1px solid #a7f3d0',
          borderRadius: '8px',
          padding: '14px 18px',
          marginBottom: '20px',
          color: '#065f46',
          display: 'flex',
          alignItems: 'center',
          gap: '10px'
        }}>
          <i className="fa-solid fa-circle-check" style={{ color: '#059669', fontSize: '1.2rem' }}></i>
          <div>
            <strong>Custom Selectors Saved Successfully!</strong> Declarative rules for <code>{saveResult.domain}</code> are now active across all scraping components.
          </div>
        </div>
      )}

      {/* Form Card */}
      <form onSubmit={handleTest} className="card" style={{ padding: '24px', borderRadius: '10px', border: '1px solid var(--border-color, #e2e8f0)', backgroundColor: 'var(--card-bg, #ffffff)' }}>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: '20px', marginBottom: '20px' }}>
          {/* Target Domain */}
          <div className="form-group" style={{ margin: 0 }}>
            <label className="form-label" style={{ fontWeight: 600, display: 'flex', alignItems: 'center', gap: '6px' }}>
              <i className="fa-solid fa-globe" style={{ color: '#64748b' }}></i>
              Target Website Domain <span style={{ color: '#ef4444' }}>*</span>
            </label>
            <input
              type="text"
              id="input-selectors-domain"
              className="form-control"
              placeholder="e.g. example.com"
              value={domain}
              onChange={(e) => setDomain(e.target.value)}
              list="selector-domain-suggestions"
              required
            />
            <datalist id="selector-domain-suggestions">
              {domainSuggestions.map(d => (
                <option key={d} value={d} />
              ))}
            </datalist>
            <span style={{ fontSize: '0.78rem', color: '#64748b', marginTop: '4px', display: 'block' }}>
              Domain this rule set will be bound to in the configuration.
            </span>
          </div>

          {/* Test Article URL */}
          <div className="form-group" style={{ margin: 0 }}>
            <label className="form-label" style={{ fontWeight: 600, display: 'flex', alignItems: 'center', gap: '6px' }}>
              <i className="fa-solid fa-vial" style={{ color: '#64748b' }}></i>
              Sample Article URL for Live Test <span style={{ fontSize: '0.8rem', color: '#94a3b8', fontWeight: 400 }}>(Optional)</span>
            </label>
            <input
              type="url"
              id="input-selectors-test-url"
              className="form-control"
              placeholder="https://www.example.com/2026/10/sample-article.html"
              value={testUrl}
              onChange={(e) => setTestUrl(e.target.value)}
            />
            <span style={{ fontSize: '0.78rem', color: '#64748b', marginTop: '4px', display: 'block' }}>
              Specific article page to verify title and body content extraction before saving.
            </span>
          </div>
        </div>

        {/* Selectors Grid */}
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: '20px', marginBottom: '20px' }}>
          {/* Title Selector */}
          <div className="form-group" style={{ margin: 0 }}>
            <label className="form-label" style={{ fontWeight: 600 }}>
              Title CSS Selector
            </label>
            <input
              type="text"
              id="input-selector-title"
              className="form-control"
              placeholder="e.g. h1.entry-title, h1.article-title"
              value={titleSelector}
              onChange={(e) => setTitleSelector(e.target.value)}
            />
          </div>

          {/* Content Selector */}
          <div className="form-group" style={{ margin: 0 }}>
            <label className="form-label" style={{ fontWeight: 600 }}>
              Article Body / Content CSS Selector
            </label>
            <input
              type="text"
              id="input-selector-content"
              className="form-control"
              placeholder="e.g. .entry-content, article .body, .post-content"
              value={contentSelector}
              onChange={(e) => setContentSelector(e.target.value)}
            />
          </div>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: '20px', marginBottom: '24px' }}>
          {/* Date Selector */}
          <div className="form-group" style={{ margin: 0 }}>
            <label className="form-label" style={{ fontWeight: 600 }}>
              Published Date Selector
            </label>
            <input
              type="text"
              id="input-selector-date"
              className="form-control"
              placeholder="e.g. time, .published-date, meta[property='article:published_time']"
              value={dateSelector}
              onChange={(e) => setDateSelector(e.target.value)}
            />
          </div>

          {/* Author Selector */}
          <div className="form-group" style={{ margin: 0 }}>
            <label className="form-label" style={{ fontWeight: 600 }}>
              Author Selector <span style={{ fontSize: '0.8rem', color: '#94a3b8', fontWeight: 400 }}>(Optional)</span>
            </label>
            <input
              type="text"
              id="input-selector-author"
              className="form-control"
              placeholder="e.g. .byline, .author-name"
              value={authorSelector}
              onChange={(e) => setAuthorSelector(e.target.value)}
            />
          </div>
        </div>

        {/* Action Buttons */}
        <div style={{ display: 'flex', gap: '12px', flexWrap: 'wrap', borderTop: '1px solid var(--border-color, #e2e8f0)', paddingTop: '18px' }}>
          <button
            type="submit"
            id="btn-test-selectors"
            className="btn btn-secondary"
            disabled={testing || saving || (!testUrl.trim() && !domain.trim())}
            style={{ minWidth: '160px' }}
          >
            {testing ? (
              <>
                <i className="fa-solid fa-spinner fa-spin" style={{ marginRight: '6px' }}></i> Testing...
              </>
            ) : (
              <>
                <i className="fa-solid fa-flask" style={{ marginRight: '6px' }}></i> Test Selectors
              </>
            )}
          </button>

          <button
            type="button"
            id="btn-save-selectors"
            className="btn btn-primary"
            onClick={handleSave}
            disabled={saving || testing || !domain.trim()}
            style={{ minWidth: '160px' }}
          >
            {saving ? (
              <>
                <i className="fa-solid fa-spinner fa-spin" style={{ marginRight: '6px' }}></i> Saving...
              </>
            ) : (
              <>
                <i className="fa-solid fa-floppy-disk" style={{ marginRight: '6px' }}></i> Save Rules
              </>
            )}
          </button>
        </div>
      </form>

      {/* Test Results Display */}
      {testResult && (
        <div className="card" style={{
          marginTop: '24px',
          padding: '24px',
          borderRadius: '10px',
          border: '1px solid var(--border-color, #e2e8f0)',
          backgroundColor: 'var(--card-bg, #ffffff)'
        }}>
          <h4 style={{ margin: '0 0 16px 0', fontSize: '1.05rem', fontWeight: 700, color: '#0f172a' }}>
            <i className="fa-solid fa-square-poll-horizontal" style={{ marginRight: '8px', color: '#8b5cf6' }}></i>
            Test Extraction Results
          </h4>

          {testResult.sample_article ? (
            <div style={{ padding: '16px', backgroundColor: '#f8fafc', borderRadius: '8px', border: '1px solid #e2e8f0' }}>
              <div style={{ fontWeight: 700, fontSize: '1rem', color: '#0f172a', marginBottom: '8px' }}>
                {testResult.sample_article.title}
              </div>
              <div style={{ fontSize: '0.82rem', color: '#64748b', marginBottom: '10px' }}>
                URL: <a href={testResult.sample_article.url} target="_blank" rel="noopener noreferrer">{testResult.sample_article.url}</a>
                <span style={{ margin: '0 8px' }}>•</span>
                Length: {testResult.sample_article.content_length} characters
              </div>
              <div style={{ fontSize: '0.88rem', color: '#334155', lineHeight: 1.5 }}>
                {testResult.sample_article.preview}
              </div>
            </div>
          ) : (
            <div style={{ color: '#64748b', fontSize: '0.9rem' }}>
              {testResult.message || 'No sample article extracted during test.'}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
