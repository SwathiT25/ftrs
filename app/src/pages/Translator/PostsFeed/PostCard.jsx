import styles from './PostsFeed.module.css'
import { formatDateTime } from '../../../lib/dateFormat'

function formatDate(val) {
  if (!val) return ''
  return formatDateTime(val)
}

function renderTranslated(post, pair) {
  if (pair.translated) return pair.translated
  if (post.is_english && pair.raw) return pair.raw
  if (post.language_display === 'N/A') return <em>N/A</em>
  return <em>Translation in progress</em>
}

export default function PostCard({ post, onSendToTranslator }) {
  const texts = post.texts || []

  return (
    <div className={styles.postCard}>
      <div className={styles.postMeta}>
        {post.platform_label && <span className={styles.tag}>{post.platform_label}</span>}

        {post.handle && (
          <span>
            {post.handle_label ? (
              <>
                <span className={styles.handleLabel}>{post.handle_label}</span>
                <span className={styles.handleSub}>@{post.handle}</span>
              </>
            ) : (
              <span className={styles.handleLabel}>{post.handle}</span>
            )}
          </span>
        )}

        {post.channel && <span className={styles.tag}>{post.channel}</span>}

        {post.language_display && (
          <span className={`${styles.tag} ${styles.tagLang} ${post.is_english ? styles.english : ''}`}>
            {post.language_display}
          </span>
        )}

        {post.url && (
          <a href={post.url} target="_blank" rel="noopener noreferrer" className={styles.sourceLink}>
            ↗ Source
          </a>
        )}

        {onSendToTranslator && texts.some((t) => t.raw) && (
          <button
            type="button"
            className={styles.translateBtn}
            onClick={() => {
              const fullRaw = texts.map((t) => t.raw).filter(Boolean).join('\n\n')
              onSendToTranslator(fullRaw, post.language_display)
            }}
            title="Open and translate this post in the Live Translator"
          >
            Translate
          </button>
        )}

        {post.posted_at && <span className={styles.postDate}>{formatDate(post.posted_at)}</span>}
      </div>

      {texts.map((pair, i) => (
        <div key={i} style={{ marginTop: i > 0 ? 12 : 0 }}>
          {pair.label && texts.length > 1 && <div className={styles.pairLabel}>{pair.label}</div>}
          <div className={styles.textColumns}>
            <div className={`${styles.textBlock} ${!pair.raw ? styles.empty : ''}`}>
              <div className={styles.textBlockLabel}>{pair.label && texts.length === 1 ? pair.label : 'Original'}</div>
              {pair.raw || <em>No content</em>}
            </div>
            <div className={`${styles.textBlock} ${!pair.translated && !post.is_english ? styles.empty : ''}`}>
              <div className={styles.textBlockLabel}>Translated</div>
              {renderTranslated(post, pair)}
            </div>
          </div>
        </div>
      ))}

      {texts.length === 0 && (
        <div className={styles.textColumns}>
          <div className={`${styles.textBlock} ${styles.empty}`}><em>No content</em></div>
          <div className={`${styles.textBlock} ${styles.empty}`}>{renderTranslated(post, {})}</div>
        </div>
      )}
    </div>
  )
}
