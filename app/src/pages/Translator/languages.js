// Reused verbatim from the standalone Social_Monitoring project's own
// Translator (frontend/src/components/Translator.jsx) -- the already-curated
// language list for the engine this page proxies to, not a new invention.

export const ALL_LANGUAGES = [
  ["en", "English"],
  ["hi", "Hindi"], ["bn", "Bengali"], ["te", "Telugu"], ["mr", "Marathi"],
  ["ta", "Tamil"], ["ur", "Urdu"], ["gu", "Gujarati"], ["kn", "Kannada"],
  ["ml", "Malayalam"], ["or", "Odia"], ["pa", "Punjabi"], ["as", "Assamese"],
  ["ne", "Nepali"], ["mni", "Manipuri"], ["sa", "Sanskrit"], ["sd", "Sindhi"],
  ["kok", "Konkani"], ["doi", "Dogri"], ["mai", "Maithili"], ["sat", "Santali"],
  ["ks", "Kashmiri"], ["brx", "Bodo"], ["lus", "Mizo"],
  ["zh", "Chinese"], ["ar", "Arabic"], ["ps", "Pashto"], ["bal", "Balochi"], ["dv", "Divehi"],
  ["es", "Spanish"], ["fr", "French"], ["de", "German"], ["pt", "Portuguese"],
  ["ru", "Russian"], ["ja", "Japanese"], ["ko", "Korean"], ["it", "Italian"],
  ["tr", "Turkish"], ["vi", "Vietnamese"], ["id", "Indonesian"], ["ms", "Malay"],
  ["th", "Thai"], ["my", "Burmese"], ["km", "Khmer"], ["si", "Sinhala"],
  ["tl", "Filipino"], ["fa", "Persian"], ["nl", "Dutch"], ["pl", "Polish"],
  ["uk", "Ukrainian"], ["el", "Greek"], ["he", "Hebrew"], ["ro", "Romanian"],
  ["hu", "Hungarian"], ["cs", "Czech"], ["sv", "Swedish"], ["fi", "Finnish"],
  ["da", "Danish"], ["no", "Norwegian"], ["sw", "Swahili"],
].sort((a, b) => a[1].localeCompare(b[1]))

export const SOURCE_LANGUAGES = [["auto", "Auto Detect"], ...ALL_LANGUAGES]

const LANG_CODES = new Set(ALL_LANGUAGES.map(([code]) => code))

/**
 * The backend's detected_language can be a bare code ("hi"), a code with a
 * region tag (googletrans' "zh-CN"), or a full language name. Normalizes to
 * one of this list's codes, or null if it can't be matched -- used only to
 * reflect auto-detect's result back onto the "From" select, never sent back
 * to the API (the request already carried "auto").
 */
export function normalizeDetectedLangCode(detected) {
  if (!detected) return null
  const lowered = detected.trim().toLowerCase()
  if (LANG_CODES.has(lowered)) return lowered
  const base = lowered.split('-')[0]
  if (LANG_CODES.has(base)) return base
  return null
}

// Posts Feed labels a post's language with the raw DB value run through the
// standalone server's describe_language() -- a display NAME, not one of the
// codes above, and sometimes spelled differently than this list (e.g.
// "Dhivehi" vs this list's "Divehi") or joined as "X + Y" for mixed-language
// posts. Reused verbatim from the reference Translator.jsx.
const LANG_NAME_ALIASES = {
  dhivehi: 'dv',
  tagalog: 'tl',
  cantonese: 'zh',
  'persian (dari)': 'fa',
  'konkani (goan)': 'kok',
}

const LANG_NAME_TO_CODE = ALL_LANGUAGES.reduce((map, [code, name]) => {
  map[name.toLowerCase()] = code
  return map
}, { ...LANG_NAME_ALIASES })

/**
 * Matches a post's language_display (a name, not a code) back to one of this
 * list's codes, so sending a post to the Live Translator can preselect its
 * known source language instead of always resetting to Auto Detect.
 */
export function matchLangCodeFromDisplay(languageDisplay) {
  if (!languageDisplay) return null
  const first = languageDisplay.split(' + ')[0].trim().toLowerCase()
  return LANG_NAME_TO_CODE[first] || null
}
