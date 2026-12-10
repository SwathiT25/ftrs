import { authFetch } from '../../auth/api'

// Saved fact-check cards live with the conversation, in the platform's own database (one store for every chat mode):
//   PUT  /api/unified-chat/factchecks         save a finished card for an answer of a conversation
//   POST /api/unified-chat/factchecks/lookup  the cards already saved for some answers of a conversation
// Both are best effort: if the store is unavailable the card still works, it just is not remembered.

const PATH = '/api/unified-chat/factchecks'

export async function saveFactCheck({ sessionId, question, text, card }) {
  if (!sessionId || !card) return false
  try {
    await authFetch(PATH, { method: 'PUT', body: JSON.stringify({ session_id: sessionId, question, text, card }) })
    return true
  } catch { return false }
}

/**
 * The cards saved for the answers of a reopened conversation.
 * `messages` is the replayed message list; returns { [messageId]: card } for the answers that have one. Never throws.
 */
export async function restoreFactChecks(messages, sessionId, signal) {
  if (!sessionId) return {}
  const items = []
  const ids = []
  messages.forEach((m, i) => {
    const q = messages[i - 1]
    if (m.role === 'assistant' && m.content && q?.role === 'user' && q.content) {
      ids.push(m.id)
      items.push({ question: q.content, text: m.content })
    }
  })
  if (!items.length) return {}
  try {
    const found = {}
    for (let from = 0; from < items.length; from += 40) {
      const { results } = await authFetch(`${PATH}/lookup`, { method: 'POST', body: JSON.stringify({ session_id: sessionId, items: items.slice(from, from + 40) }), signal })
      results.forEach((card, j) => { if (card) found[ids[from + j]] = card })
    }
    return found
  } catch { return {} }
}
