export const STUDIED_AFTER = 10_000

/** Calls `done` after `ms` on screen; time in a hidden tab does not count. Returns the way to stop. */
export function afterVisibleFor(
  ms: number,
  done: () => void,
  page: Pick<Document, 'visibilityState' | 'addEventListener' | 'removeEventListener'> = document
): () => void {
  let left = ms
  let since: number | null = null
  let timer: ReturnType<typeof setTimeout> | undefined
  const stop = () => {
    clearTimeout(timer)
    page.removeEventListener('visibilitychange', update)
  }
  function update() {
    clearTimeout(timer)
    if (since !== null) left -= Date.now() - since
    since = page.visibilityState === 'visible' ? Date.now() : null
    if (since === null) return
    timer = setTimeout(() => {
      stop()
      done()
    }, Math.max(0, left))
  }
  page.addEventListener('visibilitychange', update)
  update()
  return stop
}
