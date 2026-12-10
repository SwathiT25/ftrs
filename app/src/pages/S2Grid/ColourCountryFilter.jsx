import { useMemo } from 'react'
import S2CountryFilter from './S2CountryFilter'
import { colourCountryItems } from './lib/alertsV41'

/**
 * Narrow the fired colour-change alerts of a list by country. `entries` are the list's stored alerts (log rows), `names`
 * {code: name}, `value` the ticked codes. Countries that appear in a colour-change alert come first, each with how
 * many alerts mention it; the other countries follow with 0, so the filter is there before the first colour-change alert.
 */
export default function ColourCountryFilter({ entries, names, value, onChange, inputId }) {
  const items = useMemo(() => colourCountryItems(entries, names, { all: true }), [entries, names])
  return (
    <div data-testid="colour-country-filter">
      <S2CountryFilter
        items={items}
        value={value}
        onChange={onChange}
        inputId={inputId}
        label="Colour change · country"
        placeholder="filter colour-change alerts by country…"
        listLabel="Countries in colour-change alerts"
      />
    </div>
  )
}
