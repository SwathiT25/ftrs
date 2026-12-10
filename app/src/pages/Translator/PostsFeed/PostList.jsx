import PostCard from './PostCard'
import styles from './PostsFeed.module.css'

function SkeletonCard() {
  return (
    <div className={styles.skeletonCard}>
      <div className={styles.skeleton} style={{ height: 14, width: '60%' }} />
      <div className={styles.skeleton} style={{ height: 12, width: '30%' }} />
      <div className={styles.textColumns} style={{ marginTop: 8 }}>
        <div className={styles.skeleton} style={{ height: 80, marginBottom: 0 }} />
        <div className={styles.skeleton} style={{ height: 80, marginBottom: 0 }} />
      </div>
    </div>
  )
}

export default function PostList({ posts, loading, error, total, totalCapped = false, limit, offset, onPrev, onNext, onSendToTranslator }) {
  const page = Math.floor(offset / limit) + 1
  const totalPages = Math.ceil(total / limit)

  if (loading) {
    return (
      <div className={styles.posts}>
        {Array.from({ length: 5 }).map((_, i) => <SkeletonCard key={i} />)}
      </div>
    )
  }

  if (error) {
    return <div className={styles.emptyState}>{error}</div>
  }

  if (posts.length === 0) {
    return <div className={styles.emptyState}>No posts found. Try adjusting your filters.</div>
  }

  return (
    <>
      <div className={styles.posts}>
        {posts.map((post) => (
          <PostCard key={`${post.platform}-${post.id}`} post={post} onSendToTranslator={onSendToTranslator} />
        ))}
      </div>

      <div className={styles.pager}>
        <button type="button" className={styles.pagerBtn} onClick={onPrev} disabled={offset === 0}>
          ← Previous
        </button>
        <span>Page {page} of {totalPages || 1}{totalCapped ? '+' : ''} · {total.toLocaleString()}{totalCapped ? '+' : ''} posts</span>
        <button type="button" className={styles.pagerBtn} onClick={onNext} disabled={offset + limit >= total}>
          Next →
        </button>
      </div>
    </>
  )
}
