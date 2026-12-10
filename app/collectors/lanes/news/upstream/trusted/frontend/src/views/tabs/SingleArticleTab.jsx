import React, { useState, useEffect } from 'react'
import { api } from '../../api/client'
import { tsApi } from '../../trusted/api/tsClient'
import { formatISTDateTime, formatISTDate, formatISTTime } from '../../utils/dates'
import ConfiguredWebsiteDropdown from './ConfiguredWebsiteDropdown'

export default function SingleArticleTab() {
  const [subtab, setSubtab] = useState('configured') // 'configured' | 'new'
  const [inputMethod, setInputMethod] = useState('domain') // 'domain' | 'url'
  const [domain, setDomain] = useState('')
  const [articleUrl, setArticleUrl] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)
  const [result, setResult] = useState(null)
  const [copiedText, setCopiedText] = useState(false)
  const [copiedUrl, setCopiedUrl] = useState(false)
  const [showFullContent, setShowFullContent] = useState(false)
  const [configuredDomains, setConfiguredDomains] = useState([])
  const [configuredSourcesCount, setConfiguredSourcesCount] = useState(0)

  // Load configured source domains on mount for autocomplete suggestions
  useEffect(() => {
    let mounted = true
    const loadConfiguredDomains = async () => {
      try {
        let urlsData = []
        try {
          const res = await tsApi.listSources()
          if (Array.isArray(res)) urlsData = res
          else if (res && Array.isArray(res.urls)) urlsData = res.urls
          else if (res && Array.isArray(res.sources)) urlsData = res.sources
        } catch (_) {
          // fallback to standard config urls
          const res = await api.getConfigUrls()
          if (res && Array.isArray(res.urls)) urlsData = res.urls
        }

        if (mounted && urlsData.length > 0) {
          const domainSet = new Set()
          urlsData.forEach((s) => {
            const raw = s.url || s.domain || ''
            if (raw) {
              try {
                const u = raw.includes('://') ? new URL(raw) : new URL(`https://${raw}`)
                let host = u.hostname.toLowerCase()
                if (host.startsWith('www.')) host = host.slice(4)
                if (host) domainSet.add(host)
              } catch (_) {
                const clean = raw.replace(/^https?:\/\//, '').split('/')[0].replace(/^www\./, '')
                if (clean) domainSet.add(clean.toLowerCase())
              }
            }
          })
          setConfiguredDomains(Array.from(domainSet).sort())
        }
      } catch (err) {
        console.warn('Could not load configured sources for autocomplete:', err)
      }
    }
    loadConfiguredDomains()
    return () => { mounted = false }
  }, [])

  const handleFetch = async (e) => {
    if (e && e.preventDefault) e.preventDefault()

    let payload = {}
    if (inputMethod === 'url') {
      const cleanUrl = articleUrl.trim()
      if (!cleanUrl) {
        setError('Please enter an article URL.')
        return
      }
      payload = {
        url: cleanUrl,
        input_mode: 'url',
        source_type: subtab
      }
    } else {
      const cleanDomain = domain.trim()
      if (!cleanDomain) {
        setError('Please enter a website domain.')
        return
      }
      payload = {
        domain: cleanDomain,
        input_mode: 'domain',
        source_type: subtab
      }
    }

    setLoading(true)
    setError(null)
    setCopiedText(false)
    setCopiedUrl(false)

    try {
      const data = await api.fetchSingleArticle(payload)
      if (data && data.success) {
        setResult(data)
      } else {
        throw new Error(data?.error || 'Failed to discover or extract article.')
      }
    } catch (err) {
      console.error('Single article fetch error:', err)
      setError(err.message || 'An error occurred while discovering or extracting the article.')
    } finally {
      setLoading(false)
    }
  }

  const handleClear = () => {
    setDomain('')
    setArticleUrl('')
    setResult(null)
    setError(null)
    setCopiedText(false)
    setCopiedUrl(false)
    setShowFullContent(false)
  }

  const handleCopyText = () => {
    if (!result?.article?.content) return
    navigator.clipboard.writeText(result.article.content).then(() => {
      setCopiedText(true)
      setTimeout(() => setCopiedText(false), 2500)
    }).catch(() => {
      setCopiedText(true)
      setTimeout(() => setCopiedText(false), 2500)
    })
  }

  const handleCopyUrl = (urlToCopy) => {
    if (!urlToCopy) return
    navigator.clipboard.writeText(urlToCopy).then(() => {
      setCopiedUrl(true)
      setTimeout(() => setCopiedUrl(false), 2500)
    }).catch(() => {
      setCopiedUrl(true)
      setTimeout(() => setCopiedUrl(false), 2500)
    })
  }

  const wordCount = result?.article?.content
    ? result.article.content.trim().split(/\s+/).filter(Boolean).length
    : 0

  const charCount = result?.article?.content
    ? result.article.content.length
    : 0

  return (
    <div className="single-article-view">
      {/* 1. Top Informational Banner */}
      <div className="sa-banner" id="sa-info-banner">
        <i className="fa-solid fa-circle-info"></i>
        <div>
          <strong>Single-Article Fetch:</strong> Discover one article from a website domain, or fetch a specific article directly using its exact article URL.
        </div>
      </div>

      {/* 2. Two Equal-Width Subtabs */}
      <div className="sa-subtabs-nav" role="tablist">
        <button
          type="button"
          id="subtab-configured-website"
          className={`sa-subtab-btn ${subtab === 'configured' ? 'active' : ''}`}
          onClick={() => {
            setSubtab('configured')
            setError(null)
          }}
          role="tab"
          aria-selected={subtab === 'configured'}
        >
          <i className="fa-solid fa-shield-halved"></i>
          <span>Configured Website</span>
        </button>

        <button
          type="button"
          id="subtab-new-website"
          className={`sa-subtab-btn ${subtab === 'new' ? 'active' : ''}`}
          onClick={() => {
            setSubtab('new')
            setError(null)
          }}
          role="tab"
          aria-selected={subtab === 'new'}
        >
          <i className="fa-solid fa-globe"></i>
          <span>New Website</span>
        </button>
      </div>

      {/* 3. Form Card for Active Subtab */}
      <div className="sa-form-card">
        {/* Method Selector */}
        <div className="sa-input-method-selector" role="radiogroup" aria-label="Input Method">
          <button
            type="button"
            id={`method-domain-${subtab}`}
            className={`sa-method-btn ${inputMethod === 'domain' ? 'active' : ''}`}
            onClick={() => {
              setInputMethod('domain')
              setError(null)
            }}
            role="radio"
            aria-checked={inputMethod === 'domain'}
          >
            <i className="fa-solid fa-globe"></i>
            <span>Website Domain</span>
          </button>
          <button
            type="button"
            id={`method-url-${subtab}`}
            className={`sa-method-btn ${inputMethod === 'url' ? 'active' : ''}`}
            onClick={() => {
              setInputMethod('url')
              setError(null)
            }}
            role="radio"
            aria-checked={inputMethod === 'url'}
          >
            <i className="fa-solid fa-link"></i>
            <span>Direct Article URL</span>
          </button>
        </div>

        {/* Dynamic Header & Guidance */}
        <div className="sa-form-header">
          {subtab === 'configured' ? (
            inputMethod === 'url' ? (
              <>
                <h3>Fetch Specific Article from Configured Website</h3>
                <p>Paste a complete article URL from a configured Trusted Source to extract its exact content and metadata directly.</p>
              </>
            ) : (
              <>
                <h3>Discover Article from Configured Website</h3>
                <p>Select a website already configured in Trusted Sources to discover and extract one article automatically.</p>
              </>
            )
          ) : (
            inputMethod === 'url' ? (
              <>
                <h3>Fetch Specific Article from New Website</h3>
                <p>Paste an article URL from an unconfigured website. The article will be extracted directly without registering or crawling the site.</p>
              </>
            ) : (
              <>
                <h3>Discover Article from New Website</h3>
                <p>Enter a new website domain to discover and extract one article automatically without configuring or scheduling a crawl.</p>
              </>
            )
          )}
        </div>

        <form onSubmit={handleFetch} className="flex-col gap-3">
          {inputMethod === 'url' ? (
            <div className="sa-input-group">
              <label htmlFor="sa-article-url-input" className="sa-input-label">
                <span>
                  Direct Article URL <span style={{ color: 'var(--accent-red)' }}>*</span>
                </span>
                {articleUrl && (
                  <button
                    type="button"
                    onClick={() => setArticleUrl('')}
                    style={{
                      background: 'transparent',
                      border: 'none',
                      color: 'var(--text-muted)',
                      fontSize: '0.75rem',
                      cursor: 'pointer',
                      padding: 0
                    }}
                  >
                    <i className="fa-solid fa-rotate-left"></i> Clear URL
                  </button>
                )}
              </label>

              <div className="sa-input-wrapper">
                <i className="fa-solid fa-link sa-input-icon"></i>
                <input
                  type="url"
                  id="sa-article-url-input"
                  name="articleUrl"
                  className="sa-domain-input"
                  placeholder={
                    subtab === 'configured'
                      ? 'e.g. https://www.bbc.com/news/articles/c0499112233o'
                      : 'e.g. https://www.theverge.com/2026/10/12/article-slug'
                  }
                  value={articleUrl}
                  onChange={(e) => setArticleUrl(e.target.value)}
                  disabled={loading}
                  autoComplete="off"
                  required
                />
              </div>

              <div className="sa-quick-chips">
                <span className="sa-quick-label">
                  <i className="fa-solid fa-circle-check" style={{ color: 'var(--accent-cyan)', marginRight: '4px' }} />
                  {subtab === 'configured'
                    ? 'Bypasses discovery — extracts the exact article URL from the configured source.'
                    : 'Bypasses discovery — extracts directly without registering the website.'}
                </span>
              </div>
            </div>
          ) : (
            <div className="sa-input-group">
              <label htmlFor="sa-domain-input" className="sa-input-label">
                <span>
                  Website domain <span style={{ color: 'var(--accent-red)' }}>*</span>
                </span>
                {domain && (
                  <button
                    type="button"
                    onClick={handleClear}
                    style={{
                      background: 'transparent',
                      border: 'none',
                      color: 'var(--text-muted)',
                      fontSize: '0.75rem',
                      cursor: 'pointer',
                      padding: 0
                    }}
                  >
                    <i className="fa-solid fa-rotate-left"></i> Reset
                  </button>
                )}
              </label>

              {subtab === 'configured' ? (
                <>
                  <ConfiguredWebsiteDropdown
                    value={domain}
                    onChange={(selectedDomain) => setDomain(selectedDomain)}
                    disabled={loading}
                    id="sa-domain-input"
                    onSourcesLoaded={(count) => setConfiguredSourcesCount(count)}
                  />
                  <div className="sa-configured-info-chips">
                    <span className="sa-quick-label">
                      <i className="fa-solid fa-database" style={{ color: 'var(--accent-cyan)', marginRight: '5px' }} />
                      {configuredSourcesCount > 0
                        ? `${configuredSourcesCount} configured websites loaded from Trusted Sources`
                        : 'Configured Trusted Sources'}
                    </span>
                  </div>
                </>
              ) : (
                <>
                  <div className="sa-input-wrapper">
                    <i className="fa-solid fa-earth-americas sa-input-icon"></i>
                    <input
                      type="text"
                      id="sa-domain-input"
                      name="domain"
                      className="sa-domain-input"
                      placeholder="e.g. bbc.com"
                      value={domain}
                      onChange={(e) => setDomain(e.target.value)}
                      disabled={loading}
                      autoComplete="off"
                      required
                    />
                  </div>

                  {/* Quick chips for user convenience */}
                  <div className="sa-quick-chips">
                    <span className="sa-quick-label">Examples:</span>
                    <button type="button" className="sa-chip-btn" onClick={() => setDomain('bbc.com')}>bbc.com</button>
                    <button type="button" className="sa-chip-btn" onClick={() => setDomain('reuters.com')}>reuters.com</button>
                    <button type="button" className="sa-chip-btn" onClick={() => setDomain('thehindu.com')}>thehindu.com</button>
                    <button type="button" className="sa-chip-btn" onClick={() => setDomain('aljazeera.com')}>aljazeera.com</button>
                  </div>
                </>
              )}
            </div>
          )}

          {/* 4. Prominent Full-Width Action Button */}
          <button
            type="submit"
            id="btn-fetch-one-article"
            className="sa-fetch-btn"
            disabled={loading || (inputMethod === 'url' ? !articleUrl.trim() : !domain.trim())}
          >
            {loading ? (
              <>
                <i className="fa-solid fa-circle-notch fa-spin"></i> {inputMethod === 'url' ? 'Fetching & Extracting Article...' : 'Discovering & Fetching Article...'}
              </>
            ) : (
              <>
                <i className="fa-solid fa-bolt"></i> {inputMethod === 'url' ? 'Fetch Article by URL' : 'Fetch One Article'}
              </>
            )}
          </button>
        </form>
      </div>

      {/* Error Feedback Banner */}
      {error && (
        <div
          className="alert-banner alert-error"
          id="single-fetch-error-banner"
          style={{
            background: 'rgba(239, 68, 68, 0.1)',
            border: '1px solid rgba(239, 68, 68, 0.3)',
            color: '#fca5a5',
            borderRadius: '8px',
            padding: '14px 18px',
            display: 'flex',
            alignItems: 'flex-start',
            gap: '12px',
            fontSize: '0.88rem'
          }}
        >
          <i className="fa-solid fa-triangle-exclamation" style={{ color: '#ef4444', marginTop: '2px', fontSize: '1.1rem' }}></i>
          <div style={{ flex: 1, lineHeight: 1.5 }}>
            <strong>Extraction Error:</strong> {error}
          </div>
          <button
            type="button"
            onClick={() => setError(null)}
            style={{ background: 'transparent', border: 'none', color: '#fca5a5', cursor: 'pointer', fontSize: '1rem' }}
          >
            <i className="fa-solid fa-xmark"></i>
          </button>
        </div>
      )}

      {/* Loading Visual Banner */}
      {loading && (
        <div style={{
          background: 'rgba(0, 240, 255, 0.05)',
          border: '1px solid rgba(0, 240, 255, 0.2)',
          borderRadius: '8px',
          padding: '24px 20px',
          textAlign: 'center',
          color: 'var(--accent-cyan)'
        }}>
          <i className="fa-solid fa-circle-notch fa-spin fa-2x" style={{ marginBottom: '12px' }}></i>
          <div style={{ fontWeight: 600, color: 'var(--text-primary)', marginBottom: '6px', fontSize: '1rem' }}>
            {inputMethod === 'url'
              ? `Fetching and Extracting Article from ${articleUrl}...`
              : `Discovering and Extracting One Article from ${domain}...`}
          </div>
          <div style={{ fontSize: '0.82rem', color: 'var(--text-muted)' }}>
            {inputMethod === 'url'
              ? 'Validating target URL and SSRF, verifying headers, and extracting full article content directly.'
              : 'Checking registered adapters, RSS/Atom feeds, sitemaps, and homepage articles. Validating SSRF and extracting metadata.'}
          </div>
        </div>
      )}

      {/* 5. Article Details — Three Result Cards */}
      {result && result.article && (
        <div className="sa-results-section" id="single-article-details-view">
          <div className="sa-results-header">
            <h3 className="sa-results-title">
              <i className="fa-solid fa-newspaper"></i> Article Details
            </h3>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              {result.article.is_configured_source ? (
                <span className="sa-badge sa-badge-cyan">
                  <i className="fa-solid fa-shield-halved"></i> Configured Trusted Source
                </span>
              ) : (
                <span className="sa-badge sa-badge-purple">
                  <i className="fa-solid fa-globe"></i> New Website
                </span>
              )}
              <button
                type="button"
                className="btn btn-secondary"
                id="btn-fetch-another"
                onClick={handleClear}
                style={{ padding: '6px 12px', fontSize: '0.8rem' }}
              >
                <i className="fa-solid fa-rotate-left"></i> Fetch Another
              </button>
            </div>
          </div>

          {/* CARD 1: ARTICLE INFORMATION */}
          <div className="sa-card" id="card-article-information">
            <div className="sa-card-header">
              <h4>
                <i className="fa-solid fa-circle-info"></i> Card 1: Article Information
              </h4>
              <span style={{ fontSize: '0.78rem', color: 'var(--text-muted)' }}>
                Domain: <strong>{result.article.domain || 'Not available'}</strong>
              </span>
            </div>

            <div className="sa-card-body">
              {/* Title */}
              <div className="sa-field-row">
                <span className="sa-field-label">Title</span>
                <h3 style={{
                  fontSize: '1.25rem',
                  fontWeight: 700,
                  color: 'var(--text-primary)',
                  margin: '2px 0 6px 0',
                  lineHeight: 1.4
                }}>
                  {result.article.title || <span className="not-available">Not available</span>}
                </h3>
              </div>

              {/* Grid of Key Metadata */}
              <div className="sa-field-grid">
                {/* Website name */}
                <div className="sa-field-row">
                  <span className="sa-field-label">Website Name</span>
                  <span className="sa-field-value">
                    {result.article.website_name || <span className="not-available">Not available</span>}
                  </span>
                </div>

                {/* Domain */}
                <div className="sa-field-row">
                  <span className="sa-field-label">Domain</span>
                  <span className="sa-field-value">
                    {result.article.domain || <span className="not-available">Not available</span>}
                  </span>
                </div>

                {/* Author */}
                <div className="sa-field-row">
                  <span className="sa-field-label">Author</span>
                  <span className="sa-field-value">
                    {result.article.author || <span className="not-available">Not available</span>}
                  </span>
                </div>

                {/* Language */}
                <div className="sa-field-row">
                  <span className="sa-field-label">Language</span>
                  <span className="sa-field-value">
                    {result.article.language ? result.article.language.toUpperCase() : <span className="not-available">Not available</span>}
                  </span>
                </div>

                {/* Published Date (IST) */}
                <div className="sa-field-row">
                  <span className="sa-field-label">Published Date (IST)</span>
                  <span className="sa-field-value" style={{ color: result.article.published_date ? 'var(--accent-cyan)' : undefined }}>
                    <i className="fa-regular fa-calendar-check" style={{ marginRight: '6px', opacity: 0.8 }}></i>
                    {formatISTDateTime(result.article.published_date)}
                  </span>
                </div>

                {/* Modified Date (IST) */}
                <div className="sa-field-row">
                  <span className="sa-field-label">Modified Date (IST)</span>
                  <span className="sa-field-value">
                    <i className="fa-solid fa-pen-to-square" style={{ marginRight: '6px', opacity: 0.8 }}></i>
                    {formatISTDateTime(result.article.modified_date)}
                  </span>
                </div>
              </div>

              {/* Discovered Article URL */}
              <div className="sa-field-row" style={{ marginTop: '4px' }}>
                <span className="sa-field-label">Discovered Article URL</span>
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                  <a
                    href={result.article.discovered_url || result.article.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="sa-field-value"
                    style={{ color: 'var(--accent-cyan)', textDecoration: 'underline' }}
                  >
                    {result.article.discovered_url || result.article.url}
                    <i className="fa-solid fa-arrow-up-right-from-square" style={{ marginLeft: '6px', fontSize: '0.75rem' }}></i>
                  </a>
                  <button
                    type="button"
                    onClick={() => handleCopyUrl(result.article.discovered_url || result.article.url)}
                    className="sa-chip-btn"
                  >
                    {copiedUrl ? (
                      <span style={{ color: 'var(--accent-green)' }}><i className="fa-solid fa-check"></i> Copied URL</span>
                    ) : (
                      <span><i className="fa-regular fa-copy"></i> Copy URL</span>
                    )}
                  </button>
                </div>
              </div>

              {/* Canonical URL */}
              <div className="sa-field-row">
                <span className="sa-field-label">Canonical URL</span>
                <span className="sa-field-value" style={{ fontSize: '0.82rem', color: 'var(--text-muted)' }}>
                  {result.article.canonical_url || <span className="not-available">Not available</span>}
                </span>
              </div>

              {/* Summary */}
              <div className="sa-field-row">
                <span className="sa-field-label">Summary / Description</span>
                <div style={{
                  background: 'rgba(255, 255, 255, 0.02)',
                  borderLeft: '3px solid var(--accent-cyan)',
                  padding: '10px 14px',
                  borderRadius: '0 6px 6px 0',
                  fontSize: '0.88rem',
                  lineHeight: 1.5,
                  color: 'var(--text-primary)'
                }}>
                  {result.article.description || <span className="not-available">Not available</span>}
                </div>
              </div>

              {/* Category / Tags */}
              <div className="sa-field-row">
                <span className="sa-field-label">Category / Tags</span>
                <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', alignItems: 'center' }}>
                  {result.article.category && (
                    <span className="sa-badge sa-badge-purple">
                      <i className="fa-solid fa-folder-open"></i> {result.article.category}
                    </span>
                  )}
                  {result.article.tags && result.article.tags.length > 0 ? (
                    result.article.tags.map((t, idx) => (
                      <span key={idx} className="sa-chip-btn">
                        #{t}
                      </span>
                    ))
                  ) : (
                    !result.article.category && <span className="sa-field-value not-available">Not available</span>
                  )}
                </div>
              </div>

              {/* Featured Image */}
              <div className="sa-field-row">
                <span className="sa-field-label">Featured Image</span>
                {result.article.image_url ? (
                  <div style={{ display: 'flex', gap: '14px', alignItems: 'center', marginTop: '4px' }}>
                    <img
                      src={result.article.image_url}
                      alt="Featured Preview"
                      style={{
                        maxWidth: '220px',
                        maxHeight: '130px',
                        objectFit: 'cover',
                        borderRadius: '6px',
                        border: '1px solid var(--border-glass)'
                      }}
                      onError={(e) => {
                        e.target.style.display = 'none'
                      }}
                    />
                    <a
                      href={result.article.image_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="sa-field-value"
                      style={{ color: 'var(--accent-cyan)', fontSize: '0.82rem', wordBreak: 'break-all' }}
                    >
                      {result.article.image_url}
                    </a>
                  </div>
                ) : (
                  <span className="sa-field-value not-available">Not available</span>
                )}
              </div>
            </div>
          </div>

          {/* CARD 2: ARTICLE CONTENT */}
          <div className="sa-card" id="card-article-content">
            <div className="sa-card-header">
              <h4>
                <i className="fa-solid fa-align-left"></i> Card 2: Article Content
              </h4>
              <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                <span className="sa-badge sa-badge-cyan">
                  <i className="fa-solid fa-file-lines"></i> {wordCount.toLocaleString()} words
                </span>
                <span className="sa-badge" style={{ background: 'rgba(255,255,255,0.06)', color: 'var(--text-muted)' }}>
                  {charCount.toLocaleString()} chars
                </span>
                <button
                  type="button"
                  id="btn-copy-full-text"
                  onClick={handleCopyText}
                  className="btn btn-secondary"
                  style={{ padding: '6px 14px', fontSize: '0.8rem', display: 'flex', alignItems: 'center', gap: '6px' }}
                >
                  {copiedText ? (
                    <>
                      <i className="fa-solid fa-check" style={{ color: 'var(--accent-green)' }}></i> Copied Full Text!
                    </>
                  ) : (
                    <>
                      <i className="fa-regular fa-copy"></i> Copy Full Text
                    </>
                  )}
                </button>
              </div>
            </div>

            <div className="sa-card-body">
              {/* Content Preview */}
              <div className="sa-field-row">
                <span className="sa-field-label">Content Preview</span>
                <div style={{
                  fontSize: '0.9rem',
                  lineHeight: 1.6,
                  color: 'var(--text-primary)',
                  background: 'rgba(255, 255, 255, 0.02)',
                  padding: '12px 16px',
                  borderRadius: '6px',
                  border: '1px solid var(--border-glass)'
                }}>
                  {result.article.preview || (result.article.content ? result.article.content.slice(0, 350) + '...' : <span className="not-available">Not available</span>)}
                </div>
              </div>

              {/* Full Extracted Text Toggle & Box */}
              <div className="sa-field-row">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <span className="sa-field-label">Full Extracted Article Text</span>
                  <button
                    type="button"
                    onClick={() => setShowFullContent(!showFullContent)}
                    style={{
                      background: 'none',
                      border: 'none',
                      color: 'var(--accent-cyan)',
                      cursor: 'pointer',
                      fontSize: '0.8rem',
                      fontWeight: 600,
                      padding: 0
                    }}
                  >
                    {showFullContent ? (
                      <>
                        <i className="fa-solid fa-chevron-up"></i> Collapse Full Text
                      </>
                    ) : (
                      <>
                        <i className="fa-solid fa-chevron-down"></i> Expand Full Text ({wordCount} words)
                      </>
                    )}
                  </button>
                </div>

                {showFullContent && (
                  <div className="sa-content-box" id="sa-full-content-box">
                    {result.article.content || <span className="not-available">No article content extracted.</span>}
                  </div>
                )}
              </div>
            </div>
          </div>

          {/* CARD 3: COLLECTION INFORMATION */}
          <div className="sa-card" id="card-collection-information">
            <div className="sa-card-header">
              <h4>
                <i className="fa-solid fa-clock-rotate-left"></i> Card 3: Collection Information
              </h4>
              <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                <span className="sa-badge sa-badge-green">
                  <i className="fa-solid fa-circle-check"></i> Status: {result.collection.status || 'Completed'}
                </span>
                {result.collection.result_source === 'ALREADY_IN_DB' ? (
                  <span className="sa-badge sa-badge-purple">
                    <i className="fa-solid fa-database"></i> Already in Database
                  </span>
                ) : (
                  <span className="sa-badge sa-badge-cyan">
                    <i className="fa-solid fa-bolt"></i> Newly Scraped
                  </span>
                )}
              </div>
            </div>

            <div className="sa-card-body">
              <div className="sa-field-grid">
                {/* Scrape Date (IST) */}
                <div className="sa-field-row">
                  <span className="sa-field-label">Scrape Date (IST)</span>
                  <span className="sa-field-value">
                    <i className="fa-regular fa-calendar" style={{ marginRight: '6px', color: 'var(--accent-cyan)' }}></i>
                    {formatISTDate(result.collection.fetch_started_at)}
                  </span>
                </div>

                {/* Scrape Time (IST) */}
                <div className="sa-field-row">
                  <span className="sa-field-label">Scrape Time (IST)</span>
                  <span className="sa-field-value">
                    <i className="fa-regular fa-clock" style={{ marginRight: '6px', color: 'var(--accent-cyan)' }}></i>
                    {formatISTTime(result.collection.fetch_started_at)}
                  </span>
                </div>

                {/* Fetch Start Time (IST) */}
                <div className="sa-field-row">
                  <span className="sa-field-label">Fetch Start Time (IST)</span>
                  <span className="sa-field-value">
                    {formatISTDateTime(result.collection.fetch_started_at)}
                  </span>
                </div>

                {/* Fetch Completion Time (IST) */}
                <div className="sa-field-row">
                  <span className="sa-field-label">Fetch Completion Time (IST)</span>
                  <span className="sa-field-value">
                    {formatISTDateTime(result.collection.fetch_completed_at)}
                  </span>
                </div>

                {/* Extraction duration */}
                <div className="sa-field-row">
                  <span className="sa-field-label">Extraction Duration</span>
                  <span className="sa-field-value">
                    <strong>{result.collection.duration_seconds}</strong> seconds
                  </span>
                </div>

                {/* Extraction method */}
                <div className="sa-field-row">
                  <span className="sa-field-label">Extraction Method</span>
                  <span className="sa-field-value" style={{ fontFamily: 'monospace', fontSize: '0.85rem', color: 'var(--accent-cyan)' }}>
                    {result.collection.extraction_method || 'generic:trafilatura+bs4'}
                  </span>
                </div>

                {/* Adapter used */}
                <div className="sa-field-row">
                  <span className="sa-field-label">Adapter Used</span>
                  <span className="sa-field-value">
                    {result.collection.adapter_used || 'None (Generic extractor)'}
                  </span>
                </div>

                {/* Fetch status */}
                <div className="sa-field-row">
                  <span className="sa-field-label">Fetch Status</span>
                  <span className="sa-field-value">
                    <span style={{ color: 'var(--accent-green)', fontWeight: 600 }}>{result.collection.status || 'Completed'}</span>
                  </span>
                </div>

                {/* Collection ID */}
                <div className="sa-field-row">
                  <span className="sa-field-label">Collection ID</span>
                  <span className="sa-field-value">
                    {result.collection.collection_id ? (
                      <span className="sa-badge" style={{ background: 'rgba(255,255,255,0.06)' }}>
                        #{result.collection.collection_id}
                      </span>
                    ) : (
                      <span className="not-available">Not available</span>
                    )}
                  </span>
                </div>

                {/* Deduplication & Provenance */}
                <div className="sa-field-row">
                  <span className="sa-field-label">Deduplication</span>
                  <span className="sa-field-value">
                    {result.collection.is_duplicate ? (
                      <span style={{ color: 'var(--accent-amber)' }}>
                        <i className="fa-solid fa-copy"></i> Duplicate content detected
                      </span>
                    ) : (
                      <span style={{ color: 'var(--accent-green)' }}>
                        <i className="fa-solid fa-certificate"></i> Unique article
                      </span>
                    )}
                  </span>
                </div>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
