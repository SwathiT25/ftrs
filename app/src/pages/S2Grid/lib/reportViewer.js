// Pure helpers for the Report Generator alert viewer (the side panel with a run's summary and references).
// Tested in reportViewer.test.js.

/** The summaries cite sources as "#3" (1-based position in the reference list); some write "[3]". Turn both into links
 * to the reference they name, so a click jumps to it. */
export function linkCitations(markdown) {
  return String(markdown || '')
    .replace(/(^|[^\w&[(])#(\d{1,3})\b/g, (m, pre, n) => `${pre}[#${n}](#ref-${n})`)
    .replace(/\[(\d{1,3})\](?!\()/g, (m, n) => `[${n}](#ref-${n})`)
}

/** 'News report alert' / 'Social media alert': what kind of Report Generator alert it is. */
export function sourceLabel(source) {
  return source === 'social' ? 'Social media' : 'News'
}

/** The counted thing: "12 articles" (news) or "9 posts" (social). */
export function countLabel(source, n) {
  const k = Number(n) || 0
  const noun = source === 'social' ? 'post' : 'article'
  return `${k} ${noun}${k === 1 ? '' : 's'}`
}

/** One reference line's plain parts: where it is from and when. */
export function refMeta(ref) {
  return [String(ref?.source || '').replace(/^www\./, ''), ref?.topic ? `topic ${ref.topic}` : ''].filter(Boolean).join(' · ')
}

/** What the alert was set up to watch, as readable rows ("Keywords: …"); empty rows are left out. */
export function configRows(config) {
  const list = v => (Array.isArray(v) ? v.join(', ') : String(v))
  const labels = [['keywords', 'Keywords'], ['keyword', 'Keyword'], ['mode', 'Mode'], ['domain_codes', 'Domains'], ['category_codes', 'Categories'],
    ['topic_codes', 'Topics'], ['handles', 'Handles'], ['channels', 'Channels'], ['timezone', 'Time zone']]
  return labels.filter(([k]) => config?.[k] !== undefined && config[k] !== '' && !(Array.isArray(config[k]) && !config[k].length))
    .map(([k, label]) => ({ label, value: list(config[k]) }))
}
