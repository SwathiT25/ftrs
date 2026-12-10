import { authFetch } from '../../auth/api'

const ROOT = '/api/translator'

export function translate({ text, sourceLang }) {
  return authFetch(`${ROOT}/translate`, {
    method: 'POST',
    body: JSON.stringify({ text, source_lang: sourceLang, target_lang: 'en' }),
  })
}

export function translatorHealth() {
  return authFetch(`${ROOT}/health`)
}

export function listPlatforms() {
  return authFetch(`${ROOT}/platforms`)
}

export function searchPosts(params) {
  const query = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') query.set(key, String(value))
  })
  return authFetch(`${ROOT}/posts?${query.toString()}`)
}

export function suggestHandles(platform, q, limit = 20) {
  return authFetch(`${ROOT}/handles?platform=${encodeURIComponent(platform)}&q=${encodeURIComponent(q)}&limit=${limit}`)
}

export function suggestKeywords(platform, q, limit = 20) {
  return authFetch(`${ROOT}/keywords?platform=${encodeURIComponent(platform)}&q=${encodeURIComponent(q)}&limit=${limit}`)
}

export function suggestChannels(platform, q, limit = 20) {
  return authFetch(`${ROOT}/channels?platform=${encodeURIComponent(platform)}&q=${encodeURIComponent(q)}&limit=${limit}`)
}

export function listLanguages(platform) {
  return authFetch(`${ROOT}/languages?platform=${encodeURIComponent(platform)}`)
}

export function listNewsSources() {
  return authFetch(`${ROOT}/news/sources`)
}

export function searchNewsPosts(params) {
  const query = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') query.set(key, String(value))
  })
  return authFetch(`${ROOT}/news/posts?${query.toString()}`)
}

export function suggestNewsChannels(platform, q, limit = 500) {
  return authFetch(`${ROOT}/news/channels?platform=${encodeURIComponent(platform)}&q=${encodeURIComponent(q)}&limit=${limit}`)
}

export function listNewsLanguages(platform) {
  return authFetch(`${ROOT}/news/languages?platform=${encodeURIComponent(platform)}`)
}

export function saveCustomTarget(type, value) {
  return authFetch(`${ROOT}/custom-targets`, {
    method: 'POST',
    body: JSON.stringify({ type, value }),
  }).catch(() => {
    // Best-effort, same as the reference implementation -- a filter
    // suggestion failing to persist upstream must not block the UI.
  })
}
