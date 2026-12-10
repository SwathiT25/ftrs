// Pure helpers for the validation drawer's article reader: paragraphs for reading, and the place name marked in them.

const SENTENCE_END = /(?<=[.!?।])\s+/u    // . ! ? and the Devanagari danda
const LONG_PARAGRAPH = 900
const CHUNK_TARGET = 600

/** Scraped text as readable paragraphs: blank-line separated, else line separated; a wall of text with no breaks is cut
 * into groups of sentences so it can be read (and scrolled) comfortably. Never drops text. */
export function splitParagraphs(text) {
  const clean = String(text ?? '').replace(/\r\n?/g, '\n').replace(/ /g, ' ').trim()
  if (!clean) return []
  let parts = clean.split(/\n\s*\n/)
  if (parts.length <= 1) parts = clean.split(/\n/)
  const out = []
  for (const raw of parts) {
    const p = raw.replace(/[ \t]+/g, ' ').trim()
    if (!p) continue
    if (p.length <= LONG_PARAGRAPH) { out.push(p); continue }
    let chunk = ''
    for (const sentence of p.split(SENTENCE_END)) {
      if (chunk && chunk.length + sentence.length + 1 > CHUNK_TARGET) { out.push(chunk); chunk = '' }
      chunk = chunk ? `${chunk} ${sentence}` : sentence
    }
    if (chunk) out.push(chunk)
  }
  return out
}

/** The words worth marking for a place label: the first part of "Mumbai, Maharashtra, India" ("Mumbai"), with any
 * bracketed note dropped. Too-short names are skipped (they would mark half the page). */
export function placeTerms(place) {
  const first = String(place ?? '').split(',')[0].replace(/\(.*?\)/g, '').trim()
  return first.length >= 3 ? [first] : []
}

const escapeRegExp = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

/** `text` cut into [{ text, hit }] where `hit` marks an occurrence of any term (case-insensitive). */
export function markParts(text, terms) {
  const wanted = (terms || []).map(t => String(t || '').trim()).filter(t => t.length >= 3)
  const s = String(text ?? '')
  if (!wanted.length || !s) return [{ text: s, hit: false }]
  const re = new RegExp(wanted.map(escapeRegExp).join('|'), 'giu')
  const out = []
  let last = 0
  for (const m of s.matchAll(re)) {
    if (m.index > last) out.push({ text: s.slice(last, m.index), hit: false })
    out.push({ text: m[0], hit: true })
    last = m.index + m[0].length
  }
  if (last < s.length) out.push({ text: s.slice(last), hit: false })
  return out.length ? out : [{ text: s, hit: false }]
}

/** How many times the terms occur across the paragraphs. */
export function countHits(paragraphs, terms) {
  let n = 0
  for (const p of paragraphs || []) for (const part of markParts(p, terms)) if (part.hit) n += 1
  return n
}

/** A one-line label for where the text came from. */
export function sourceLabel(data) {
  if (!data?.found) return ''
  if (data.source === 'trusted') return `Trusted source${data.outlet ? ` · ${data.outlet}` : ''}`
  return 'GDELT article'
}
