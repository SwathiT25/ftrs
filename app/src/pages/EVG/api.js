// EVG read API (backend/evg_backend/, mounted at /api/evg). Same bearer-token convention as the S2 grid.
import { getToken } from '../../auth/api'
import { buildQuery } from './lib/evg'

const BASE = '/api/evg'

export class EvgError extends Error {}

export function evgUrl(path, params) {
  return `${BASE}/${path}${buildQuery(params)}`
}

export async function evgGet(url, { signal } = {}) {
  const token = getToken()
  const response = await fetch(url, { signal, headers: token ? { Authorization: `Bearer ${token}` } : {} })
  let data
  try {
    data = await response.json()
  } catch {
    throw new EvgError(`Malformed response from ${url} (HTTP ${response.status})`)
  }
  if (!response.ok || (data && data.error)) throw new EvgError(data?.error || data?.detail?.detail || `HTTP ${response.status} from ${url}`)
  return data
}

export const isAbort = (e) => e?.name === 'AbortError'
