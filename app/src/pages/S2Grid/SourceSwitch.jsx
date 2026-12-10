import styles from './SourceSwitch.module.css'

const SOURCES = [
  ['gdelt', 'Classic GDELT', 'The GDELT map: GDELT events only, with the Goldstein and algorithm severity modes'],
  ['evg', 'All sources', 'Events from GDELT, Trusted and SATP articles: severity, places, storylines, tracking and actors'],
]

/** Chooses which data the dashboard shows. Lives at the top of the left rail in both sources. */
export default function SourceSwitch({ source, onChange }) {
  return (
    <div className={styles.wrap} data-testid="source-switch">
      <span className={styles.label}>Data</span>
      <div className={styles.seg} role="tablist" aria-label="Data shown on the dashboard">
        {SOURCES.map(([key, label, title]) => (
          <button key={key} type="button" role="tab" aria-selected={source === key} title={title}
            className={`${styles.btn} ${source === key ? styles.on : ''}`} onClick={() => source !== key && onChange(key)}>{label}</button>
        ))}
      </div>
    </div>
  )
}
