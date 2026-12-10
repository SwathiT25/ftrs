import { formatDate } from './api'
import styles from './customer.module.css'

/** Date filter that always shows dd/mm/yyyy, matching the report tables. */
export default function DateField({ label, value, onChange }) {
  return (
    <label className={styles.dateField}>
      {label}
      <span className={styles.dateControl}>
        <input
          className={`${styles.control} ${styles.dateNative}`}
          type="date"
          value={value}
          onChange={(event) => onChange(event.target.value)}
        />
        <span className={`${styles.dateMask} ${value ? '' : styles.dateMaskEmpty}`}>
          {value ? formatDate(value) : 'dd/mm/yyyy'}
        </span>
      </span>
    </label>
  )
}
