// Runs a single-flight loop only while the tab is visible. A hidden tab stops
// requesting; returning to the tab runs the next request at once (#590/#591).
// delayMs receives the request start time and returns the wait before the next one.
export function pollWhileVisible(run: () => Promise<void>, delayMs: (started: number) => number): () => void {
  let cancelled = false
  let inFlight = false
  let timer: number | undefined
  const tick = async () => {
    timer = undefined
    inFlight = true
    const started = performance.now()
    try {
      await run()
    } catch { /* callers keep their slower full-status fallback */ }
    finally {
      inFlight = false
      if (!cancelled && !document.hidden) timer = window.setTimeout(() => void tick(), Math.max(0, delayMs(started)))
    }
  }
  const resume = () => {
    if (!cancelled && !document.hidden && !inFlight && timer === undefined) void tick()
  }
  document.addEventListener('visibilitychange', resume)
  void tick()
  return () => {
    cancelled = true
    if (timer !== undefined) window.clearTimeout(timer)
    document.removeEventListener('visibilitychange', resume)
  }
}

// Each caller owns a separate single-flight loop and independent cancellation.
export function startFastCardPoll<T>(fetchCards: () => Promise<T>, cardsRef: { current: T }, onChange: () => void, pollMs: number): () => void {
  let cancelled = false
  let previous = ''
  let requestSequence = 0
  let appliedSequence = 0
  const stop = pollWhileVisible(async () => {
    const sequence = ++requestSequence
    try {
      const cards = await fetchCards()
      if (cancelled || sequence < appliedSequence) return
      appliedSequence = sequence
      const fingerprint = JSON.stringify(cards)
      cardsRef.current = cards
      if (fingerprint === previous) return
      previous = fingerprint
      onChange()
    } catch { /* full bridge and connection status remain the fallback */ }
  }, (started) => pollMs - (performance.now() - started))
  return () => {
    cancelled = true
    stop()
  }
}
