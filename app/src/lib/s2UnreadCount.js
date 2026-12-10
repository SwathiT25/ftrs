export async function requestUnreadCount(fetcher, url) {
  try {
    const payload = await fetcher(url)
    return {
      count: Math.max(0, Number(payload?.count) || 0),
      maxId: Math.max(0, Number(payload?.max_id) || 0),
      today: Number.isFinite(Number(payload?.today)) && payload?.today != null ? Math.max(0, Number(payload.today)) : null,
    }
  } catch {
    // Keep the last successful UI value on transient failure.
    return null
  }
}
