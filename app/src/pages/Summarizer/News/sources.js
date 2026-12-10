// The News "Source" filter -- shared by the Report Generator and Alert Sessions. Pure helpers; the picker is SourcePicker.jsx.
//
// A selection is ['all'] (the default: every source) or a subset of gdelt / satp / trusted. The server normalises the same
// way (backend/summarizer_backend/services/sources.py), so a selection round-trips unchanged.

export const SOURCE_IDS = ['gdelt', 'satp', 'trusted']
export const ALL_SOURCES = ['all']
export const SOURCE_LABELS = { all: 'All sources', gdelt: 'GDELT news', satp: 'SATP', trusted: 'Trusted sources' }
const KIND_LABELS = { gdelt: 'GDELT', satp: 'SATP', trusted: 'Trusted' }

/** The countries SATP covers (GDELT/FIPS codes). SATP is the South Asia Terrorism Portal. */
export const SATP_COUNTRY_CODES = ['AF', 'BG', 'BT', 'CE', 'IN', 'MV', 'NP', 'PK']
const SATP_COUNTRY_NAMES = 'Afghanistan, Bangladesh, Bhutan, India, Maldives, Nepal, Pakistan, Sri Lanka'

/** A well-formed selection: ['all'], or the picked sources in a fixed order. Empty / unknown / all three -> ['all']. */
export function normalizeSelection(selection) {
  const picked = new Set((Array.isArray(selection) ? selection : []).filter(s => SOURCE_IDS.includes(s) || s === 'all'))
  if (!picked.size || picked.has('all') || SOURCE_IDS.every(s => picked.has(s))) return [...ALL_SOURCES]
  return SOURCE_IDS.filter(s => picked.has(s))
}

export const isAll = selection => normalizeSelection(selection)[0] === 'all'

/** The selection after the user clicks `id`: All clears the rest; an individual source turns All off and can be
 * combined with others; un-ticking the last one, or ticking all three, returns to All (never an empty selection). */
export function toggleSource(selection, id) {
  if (id === 'all') return [...ALL_SOURCES]
  if (!SOURCE_IDS.includes(id)) return normalizeSelection(selection)
  const current = normalizeSelection(selection)
  const base = current[0] === 'all' ? [] : current
  return normalizeSelection(base.includes(id) ? base.filter(s => s !== id) : [...base, id])
}

/** Is the source family `id` part of the selection? (All counts every family.) */
export const includesSource = (selection, id) => isAll(selection) || normalizeSelection(selection).includes(id)

/** "All sources", or the picked ones joined: "SATP + Trusted sources". */
export function describeSources(selection) {
  const norm = normalizeSelection(selection)
  return norm[0] === 'all' ? SOURCE_LABELS.all : norm.map(s => SOURCE_LABELS[s]).join(' + ')
}

/** Short badge text for a result's `source_kind` ('GDELT' / 'SATP' / 'Trusted'), '' when unknown. */
export const kindLabel = kind => KIND_LABELS[kind] || ''

/** A note when SATP is part of the search but the chosen countries are outside its South Asia coverage. */
export function satpCountryNote(selection, countryCodes) {
  const codes = Array.isArray(countryCodes) ? countryCodes : []
  if (!codes.length || !includesSource(selection, 'satp')) return null
  const covered = codes.filter(c => SATP_COUNTRY_CODES.includes(c))
  if (covered.length === codes.length) return null
  return covered.length
    ? `SATP covers South Asia only (${SATP_COUNTRY_NAMES}): it will match the South Asian countries you picked, not the others.`
    : `SATP covers South Asia only (${SATP_COUNTRY_NAMES}): none of the countries you picked are covered, so no SATP records will match.`
}
