import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

/**
 * Renders a chat answer as markdown, which is what makes citations clickable.
 *
 * Both backends rewrite their inline citation markers into markdown links before
 * responding — social `[1]` via backend/social_media_service/modules/social/application/citation_check.py::linkify_markers,
 * news `[C1]` via backend/news_backend/routers/chat.py::_linkify_citations — each
 * carrying the source URL and a title attribute used as the hover tooltip. So this
 * component needs no citation-index logic of its own: rendering the markdown is the
 * whole job, and a marker the backend could not resolve simply stays plain text.
 *
 * remarkGfm is enabled so GitHub-flavored Markdown tables (and other GFM extensions)
 * from backend answers render as real tables instead of a flattened paragraph.
 *
 * Shared presentation overrides keep markdown answers consistent across the
 * chat interfaces that use this component.
 */

const linkStyle = {
  color: 'var(--cyan)',
  fontWeight: 700,
  textDecoration: 'underline',
  cursor: 'pointer',
  // Citation markers sit inline mid-sentence; a long URL must never widen the bubble.
  wordBreak: 'break-word',
}

const components = {
  h1: ({ node, ...props }) => <h1 style={{ margin: '8px 0 4px', fontSize: '1.2em', color: 'var(--cyan)' }} {...props} />,
  h2: ({ node, ...props }) => <h2 style={{ margin: '8px 0 4px', fontSize: '1.1em', color: 'var(--cyan)' }} {...props} />,
  h3: ({ node, ...props }) => <h3 style={{ margin: '8px 0 4px', fontSize: '1.05em', color: 'var(--cyan)' }} {...props} />,
  p: ({ node, ...props }) => <p style={{ margin: '0 0 8px 0' }} {...props} />,
  ul: ({ node, ...props }) => <ul style={{ margin: '0 0 8px 0', paddingLeft: '20px' }} {...props} />,
  ol: ({ node, ...props }) => <ol style={{ margin: '0 0 8px 0', paddingLeft: '20px' }} {...props} />,
  li: ({ node, ...props }) => <li style={{ marginBottom: '4px' }} {...props} />,
  strong: ({ node, ...props }) => <strong style={{ color: 'var(--amber)' }} {...props} />,
  code: ({ node, ...props }) => <code style={{ fontFamily: 'var(--font-mono)', fontSize: '0.9em' }} {...props} />,
  // target="_blank" so following a citation never loses the conversation;
  // rel guards against the opened tab reaching back through window.opener.
  a: ({ node, ...props }) => <a target="_blank" rel="noopener noreferrer" style={linkStyle} {...props} />,
  // Wrapped in a scroll container so a wide table (many columns) never widens
  // or overflows a narrow chat bubble — it scrolls internally instead.
  table: ({ node, ...props }) => (
    <div style={{ overflowX: 'auto', maxWidth: '100%', margin: '0 0 8px 0' }}>
      <table
        style={{
          borderCollapse: 'collapse',
          border: '1px solid var(--border-dim)',
          width: '100%',
          fontSize: '0.95em',
        }}
        {...props}
      />
    </div>
  ),
  thead: ({ node, ...props }) => <thead {...props} />,
  tbody: ({ node, ...props }) => <tbody {...props} />,
  tr: ({ node, ...props }) => <tr {...props} />,
  th: ({ node, ...props }) => (
    <th
      style={{
        fontWeight: 700,
        textAlign: 'left',
        padding: '6px 10px',
        border: '1px solid var(--border-dim)',
        color: 'var(--cyan)',
        whiteSpace: 'nowrap',
      }}
      {...props}
    />
  ),
  td: ({ node, ...props }) => (
    <td
      style={{
        padding: '6px 10px',
        verticalAlign: 'top',
        border: '1px solid var(--border-dim)',
      }}
      {...props}
    />
  ),
}

export default function MarkdownMessage({ children }) {
  return (
    <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>
      {String(children ?? '')}
    </ReactMarkdown>
  )
}
