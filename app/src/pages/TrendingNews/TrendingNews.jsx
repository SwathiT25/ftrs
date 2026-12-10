import TopBar from '../../layout/TopBar'
import styles from './TrendingNews.module.css'
import useTrendingNews from './useTrendingNews'
import FilterBar from './FilterBar'
import StoryList from './StoryList'

export default function TrendingNews() {
  const t = useTrendingNews()

  if (t.metaError) {
    return <div className="shell">
      <TopBar pageTitle="Trending News" module={null} />
      <section role="status" style={{ padding: 24 }}>
        <h1>Trending news unavailable</h1>
        <p>{t.metaError}</p>
      </section>
    </div>
  }
  if (!t.meta) {
    return <div className="shell">
      <TopBar pageTitle="Trending News" module={null} />
      <div className="lg-boot">
        <span className="pulse-dot blue" />
        <span>LOADING TRENDING NEWS…</span>
      </div>
    </div>
  }

  return (
    <div className="shell">
    <TopBar pageTitle="Trending News" module={null} />
    <div className={styles.body}>
      <FilterBar
        meta={t.meta}
        countries={t.countries} setCountries={t.setCountries}
        taxCodes={t.taxCodes} setTaxCodes={t.setTaxCodes}
        keywordDraft={t.keywordDraft} setKeywordDraft={t.setKeywordDraft} applyKeyword={t.applyKeyword}
        window={t.window} setWindow={t.setWindow}
        dateFrom={t.dateFrom} setDateFrom={t.setDateFrom}
        dateTo={t.dateTo} setDateTo={t.setDateTo}
        onClear={t.clear}
      />
      <StoryList
        bell={t.bell}
        votes={t.votes}
        onVote={t.vote}
        loading={t.loading}
        slow={t.slow}
        onRetry={t.retry}
        onWiden={t.setWindow}
        error={t.bellError}
        hasSelection={t.hasSelection}
      />
    </div>
    </div>
  )
}
