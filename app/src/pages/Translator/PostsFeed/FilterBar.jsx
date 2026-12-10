import ComboInput from './ComboInput'
import { suggestChannels, suggestHandles, suggestKeywords, suggestNewsChannels } from '../api'
import styles from './PostsFeed.module.css'
import DateInput from '../../../components/DateInput'

const DEFAULT_LANGUAGE_OPTIONS = [
  { value: 'english', label: 'English' },
  { value: 'all', label: 'All' },
]

export default function FilterBar({
  dataMode, onDataModeChange,
  platforms, currentPlatform, onPlatformChange,
  dynamicLanguages,
  lang, onLangChange,
  handles, onHandlesChange,
  keywords, onKeywordsChange,
  channels, onChannelsChange,
  dateFrom, onDateFromChange,
  dateTo, onDateToChange,
  onSearch, onReset,
}) {
  const cfg = platforms.find((p) => p.key === currentPlatform)
  const hasHandle = !cfg || cfg.has_handle !== false
  const hasKeyword = !cfg || cfg.has_keyword !== false
  const hasChannel = cfg?.has_channel === true
  const hasLanguage = !cfg || cfg.has_language !== false
  const handleLabel = cfg?.handle_field_label || 'Handles'
  const channelLabel = cfg?.channel_field_label || 'Channels'
  // Static buckets (News: English/All only, no Non-English -- see
  // news_sources.py; Social Media: Non-English/English/All) plus every real
  // language actually in the data -- see get_news_languages /
  // get_social_languages in translator_backend/.
  const languageOptions = [
    ...(dataMode === 'news' ? (cfg?.language_options || DEFAULT_LANGUAGE_OPTIONS) : DEFAULT_LANGUAGE_OPTIONS),
    ...(dynamicLanguages || []),
  ]
  const fetchChannelSuggestions = dataMode === 'news'
    ? (q) => suggestNewsChannels(currentPlatform, q, 500)
    : (q) => suggestChannels(currentPlatform, q)

  return (
    <div className={styles.filters}>
      {onDataModeChange && (
        <div className={styles.modeToggle}>
          <button
            type="button"
            className={`${styles.modeTab} ${dataMode === 'social' ? styles.modeTabActive : ''}`}
            onClick={() => onDataModeChange('social')}
          >
            Social Media
          </button>
          <button
            type="button"
            className={`${styles.modeTab} ${dataMode === 'news' ? styles.modeTabActive : ''}`}
            onClick={() => onDataModeChange('news')}
          >
            News Media
          </button>
        </div>
      )}

      <div className={styles.section}>
        <span className={styles.sectionLabel}>Platform</span>
        <select className={styles.control} value={currentPlatform} onChange={(e) => onPlatformChange(e.target.value)}>
          {platforms.map((p) => <option key={p.key} value={p.key}>{p.label}</option>)}
        </select>
      </div>

      {hasLanguage && (
        <div className={styles.section}>
          <span className={styles.sectionLabel}>Source Language</span>
          <select className={styles.control} value={lang} onChange={(e) => onLangChange(e.target.value)}>
            {languageOptions.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
        </div>
      )}

      {hasHandle && (
        <div className={styles.section}>
          <span className={styles.sectionLabel}>{handleLabel}</span>
          <ComboInput
            key={`handles-${currentPlatform}`}
            fetchSuggestions={(q) => suggestHandles(currentPlatform, q)}
            valueKey="handle"
            storeKey="handles"
            placeholder={`Search ${handleLabel.toLowerCase()}…`}
            selected={handles}
            onChange={onHandlesChange}
          />
        </div>
      )}

      {hasKeyword && (
        <div className={styles.section}>
          <span className={styles.sectionLabel}>Keywords</span>
          <ComboInput
            key={`keywords-${currentPlatform}`}
            fetchSuggestions={(q) => suggestKeywords(currentPlatform, q)}
            valueKey="keyword"
            storeKey="keywords"
            placeholder="Search keywords…"
            selected={keywords}
            onChange={onKeywordsChange}
          />
        </div>
      )}

      {hasChannel && (
        <div className={styles.section}>
          <span className={styles.sectionLabel}>{channelLabel}</span>
          <ComboInput
            key={`channels-${currentPlatform}`}
            fetchSuggestions={fetchChannelSuggestions}
            valueKey="channel"
            storeKey="channels"
            placeholder={`Search ${channelLabel.toLowerCase()}…`}
            selected={channels}
            onChange={onChannelsChange}
          />
        </div>
      )}

      <div className={styles.section}>
        <span className={styles.sectionLabel}>Date Range</span>
        <div className={styles.dateRow}>
          <label className={styles.dateField}>
            <span>From</span>
            <DateInput className={styles.control} type="date" value={dateFrom} onChange={(e) => onDateFromChange(e.target.value)} />
          </label>
          <label className={styles.dateField}>
            <span>To</span>
            <DateInput className={styles.control} type="date" value={dateTo} onChange={(e) => onDateToChange(e.target.value)} />
          </label>
        </div>
      </div>

      <div className={styles.btnRow}>
        <button type="button" className={styles.btnPrimary} onClick={onSearch}>Search</button>
        <button type="button" className={styles.btnGhost} onClick={onReset}>Reset</button>
      </div>
    </div>
  )
}
