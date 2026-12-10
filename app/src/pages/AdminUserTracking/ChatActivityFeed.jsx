import { formatDateTime } from '../../lib/dateFormat'
function formatTime(iso) {
  if (!iso) return '--'
  return formatDateTime(iso, undefined, { seconds: true })
}

/**
 * Recent questions asked through any module's embedded chatbot -- the actual
 * question text, not just "someone visited News Media". Admin-only, same as
 * every other feed on this page; fed by ChatbotPanel.jsx's best-effort ping
 * on every successful send.
 */
export default function ChatActivityFeed({ events }) {
  return (
    <section className="um-panel">
      <h2 className="um-panel-title">RECENT CHATBOT QUESTIONS</h2>
      <ul className="aut-history-feed">
        {events.map(e => (
          <li key={e.id} className="aut-history-item">
            <span className="badge badge-blue">{e.chatbot}</span>
            <div className="aut-history-body">
              <strong className="um-cell-mono">
                {e.username}
                <span className="badge badge-cyan aut-inline-tag">Session #{e.session_seq}</span>
              </strong>
              <span className="aut-history-meta">{e.question}</span>
              <span className="aut-history-meta">{formatTime(e.asked_at)}</span>
            </div>
          </li>
        ))}
        {events.length === 0 && <li className="um-empty">No questions asked yet.</li>}
      </ul>
    </section>
  )
}
