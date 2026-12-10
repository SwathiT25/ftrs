import { useEffect, useRef, useState } from 'react'
import FilterBar from './FilterBar'
import PostList from './PostList'
import { listLanguages, listNewsLanguages, listNewsSources, listPlatforms, searchNewsPosts, searchPosts } from '../api'
import styles from './PostsFeed.module.css'

const LIMIT = 20

export default function PostsFeed({ onSendToTranslator }) {
  const [dataMode, setDataMode] = useState('social')
  const [platforms, setPlatforms] = useState([])
  const [currentPlatform, setCurrentPlatform] = useState('')
  const [dynamicLanguages, setDynamicLanguages] = useState([])
  const [lang, setLang] = useState('all')
  const [handles, setHandles] = useState([])
  const [keywords, setKeywords] = useState([])
  const [channels, setChannels] = useState([])
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [offset, setOffset] = useState(0)

  const [posts, setPosts] = useState([])
  const [total, setTotal] = useState(0)
  const [totalCapped, setTotalCapped] = useState(false)   // the News feed counts up to a cap (an exact count over millions of rows never finishes): shown as "5,000+"
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  const filtersRef = useRef({})
  filtersRef.current = { dataMode, currentPlatform, lang, handles, keywords, channels, dateFrom, dateTo }
  const genRef = useRef(0)

  const runSearch = async (off = 0) => {
    const { dataMode, currentPlatform, lang, handles, keywords, channels, dateFrom, dateTo } = filtersRef.current
    if (!currentPlatform) return

    const gen = ++genRef.current
    setLoading(true)
    setOffset(off)
    setError('')

    try {
      const search = dataMode === 'news' ? searchNewsPosts : searchPosts
      const data = await search({
        platform: currentPlatform,
        lang,
        limit: LIMIT,
        offset: off,
        handles: handles.length ? handles.join(',') : undefined,
        keywords: keywords.length ? keywords.join(',') : undefined,
        channels: channels.length ? channels.join(',') : undefined,
        date_from: dateFrom,
        date_to: dateTo,
      })
      if (gen !== genRef.current) return
      setPosts(data.posts || [])
      setTotal(data.total || 0)
      setTotalCapped(!!data.total_capped)
    } catch (err) {
      if (gen !== genRef.current) return
      setError(err.message || 'Could not reach the server.')
      setPosts([])
      setTotal(0)
      setTotalCapped(false)
    } finally {
      if (gen === genRef.current) setLoading(false)
    }
  }

  useEffect(() => {
    const list = dataMode === 'news' ? listNewsSources : listPlatforms
    let cancelled = false
    list()
      .then((data) => {
        if (cancelled) return
        setPlatforms(data)
        setCurrentPlatform(data.length > 0 ? data[0].key : '')
      })
      .catch(() => {
        if (cancelled) return
        setError('Could not load platforms.')
        setPlatforms([])
        setCurrentPlatform('')
      })
    return () => { cancelled = true }
  }, [dataMode])

  // Real per-language options (Tamil, Chinese, ...) from the actual data --
  // see get_news_languages (News) / get_social_languages (Social Media) in
  // translator_backend/. Both modes get these alongside their static
  // english/all buckets (DEFAULT_LANGUAGE_OPTIONS in FilterBar.jsx /
  // news_sources.py).
  useEffect(() => {
    if (!currentPlatform) {
      setDynamicLanguages([])
      return
    }
    let cancelled = false
    const list = dataMode === 'news' ? listNewsLanguages : listLanguages
    list(currentPlatform)
      .then((data) => { if (!cancelled) setDynamicLanguages(data) })
      .catch(() => { if (!cancelled) setDynamicLanguages([]) })
    return () => { cancelled = true }
  }, [dataMode, currentPlatform])

  useEffect(() => {
    if (currentPlatform) runSearch(0)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentPlatform, lang])

  const handlePlatformChange = (key) => {
    setCurrentPlatform(key)
    const selected = platforms.find((p) => p.key === key)
    const options = selected?.language_options
    if (options && !options.some((o) => o.value === lang)) setLang(options[0]?.value || 'all')
    setHandles([])
    setKeywords([])
    setChannels([])
  }

  const handleDataModeChange = (mode) => {
    if (mode === dataMode) return
    setDataMode(mode)
    setCurrentPlatform('')
    setPlatforms([])
    setHandles([])
    setKeywords([])
    setChannels([])
    setDateFrom('')
    setDateTo('')
    // Neither mode has a "Non-English" bucket option anymore (see
    // news_sources.py / FilterBar.jsx's DEFAULT_LANGUAGE_OPTIONS) -- default
    // to "All" for both.
    setLang('all')
    setPosts([])
    setTotal(0); setTotalCapped(false)
    setError('')
    setOffset(0)
  }

  const handleReset = () => {
    setHandles([])
    setKeywords([])
    setChannels([])
    setDateFrom('')
    setDateTo('')
    setLang('all')
    setTimeout(() => runSearch(0), 0)
  }

  return (
    <div className={styles.layout}>
      <FilterBar
        dataMode={dataMode}
        onDataModeChange={handleDataModeChange}
        platforms={platforms}
        currentPlatform={currentPlatform}
        onPlatformChange={handlePlatformChange}
        dynamicLanguages={dynamicLanguages}
        lang={lang}
        onLangChange={(v) => { setLang(v); setOffset(0) }}
        handles={handles}
        onHandlesChange={setHandles}
        keywords={keywords}
        onKeywordsChange={setKeywords}
        channels={channels}
        onChannelsChange={setChannels}
        dateFrom={dateFrom}
        onDateFromChange={setDateFrom}
        dateTo={dateTo}
        onDateToChange={setDateTo}
        onSearch={() => runSearch(0)}
        onReset={handleReset}
      />

      <div>
        <div className={styles.resultsHead}>
          {!loading && <><strong>{total.toLocaleString()}{totalCapped ? '+' : ''}</strong> posts found</>}
          {loading && <span>Loading…</span>}
        </div>

        <PostList
          posts={posts}
          loading={loading}
          error={error}
          total={total}
          totalCapped={totalCapped}
          limit={LIMIT}
          offset={offset}
          onPrev={() => runSearch(Math.max(0, offset - LIMIT))}
          onNext={() => runSearch(offset + LIMIT)}
          onSendToTranslator={onSendToTranslator}
        />
      </div>
    </div>
  )
}
