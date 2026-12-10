import { useMemo } from 'react'
import { timezoneOptions, tzLabel } from '../lib/dateFormat'

/** A zone dropdown (common zones first). onChange receives the zone name. */
export default function TimezoneSelect({ value, onChange, className, style, disabled, id }) {
  const options = useMemo(() => {
    const all = timezoneOptions()
    return value && !all.includes(value) ? [value, ...all] : all
  }, [value])
  return (
    <select id={id} className={className} style={style} disabled={disabled} value={value}
            onChange={e => onChange?.(e.target.value)}>
      {options.map(zone => (
        <option key={zone} value={zone}>
          {zone === 'Asia/Kolkata' ? 'India (Asia/Kolkata)' : zone} · {tzLabel(zone)}
        </option>
      ))}
    </select>
  )
}
