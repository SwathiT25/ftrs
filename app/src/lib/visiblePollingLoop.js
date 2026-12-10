/** Start a completion-paced polling loop that pauses in hidden tabs. */
export function startVisiblePolling(callback, { intervalMs, shouldPause = () => false, onError = () => {} }) {
  let stopped = false
  let running = false
  let timer

  const schedule = () => {
    if (stopped) return
    clearTimeout(timer)
    timer = setTimeout(tick, intervalMs)
  }
  const tick = async () => {
    if (stopped) return
    if (document.visibilityState === 'visible' && !shouldPause() && !running) {
      running = true
      try {
        await callback()
      } catch (error) {
        try { onError(error) } catch { /* reporting must not stop the loop */ }
      } finally {
        running = false
      }
    }
    schedule()
  }
  const onVisibility = () => {
    if (document.visibilityState === 'visible' && !shouldPause()) void tick()
  }

  document.addEventListener('visibilitychange', onVisibility)
  void tick()
  return () => {
    stopped = true
    clearTimeout(timer)
    document.removeEventListener('visibilitychange', onVisibility)
  }
}
