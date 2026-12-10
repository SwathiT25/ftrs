import styles from './SourceSwitch.module.css'

/*
 * Two-way "News Media / Social Media" segmented toggle, pinned to the right edge of the
 * Summarizer page's tab bar. Switches which backend (and which set of tabs) the page talks to --
 * News (summarizer_backend, GDELT) or Social (social_summarizer_backend, scraped social posts).
 * Same segmented-control visual language as the Depth / Date-mode toggles inside the Report
 * Generator (ReportGenerator.module.css's .modeBtn), not a new pattern.
 */
const OPTIONS = [
  { key: 'news', label: 'News Media' },
  { key: 'social', label: 'Social Media' },
]

export default function SourceSwitch({ value, onChange }) {
  return (
    <div className={styles.switch} role="group" aria-label="Summarizer data source">
      {OPTIONS.map(opt => (
        <button
          key={opt.key}
          type="button"
          className={`${styles.btn} ${value === opt.key ? styles.btnActive : ''}`}
          aria-pressed={value === opt.key}
          onClick={() => onChange(opt.key)}
        >
          {opt.label}
        </button>
      ))}
    </div>
  )
}
