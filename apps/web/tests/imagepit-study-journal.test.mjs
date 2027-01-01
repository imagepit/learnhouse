import { afterEach, beforeEach, describe, expect, jest, test } from 'bun:test'
import { STUDIED_AFTER, afterVisibleFor } from '../lib/imagepitStudy.ts'

describe('time on screen', () => {
  let page
  let times
  const show = (state) => {
    page.visibilityState = state
    page.dispatchEvent(new Event('visibilitychange'))
  }
  const watch = () => afterVisibleFor(STUDIED_AFTER, () => { times += 1 }, page)

  beforeEach(() => {
    jest.useFakeTimers()
    page = Object.assign(new EventTarget(), { visibilityState: 'visible' })
    times = 0
  })
  afterEach(() => {
    jest.useRealTimers()
  })

  test('a section counts once, after ten seconds', () => {
    watch()
    jest.advanceTimersByTime(9_999)
    expect(times).toBe(0)
    jest.advanceTimersByTime(1)
    expect(times).toBe(1)
    show('hidden')
    show('visible')
    jest.advanceTimersByTime(60_000)
    expect(times).toBe(1)
  })

  test('time in a hidden tab does not count', () => {
    watch()
    jest.advanceTimersByTime(6_000)
    show('hidden')
    jest.advanceTimersByTime(60_000)
    expect(times).toBe(0)
    show('visible')
    jest.advanceTimersByTime(3_999)
    expect(times).toBe(0)
    jest.advanceTimersByTime(1)
    expect(times).toBe(1)
  })

  test('a tab opened in the background starts when it is looked at', () => {
    page.visibilityState = 'hidden'
    watch()
    jest.advanceTimersByTime(60_000)
    show('visible')
    jest.advanceTimersByTime(9_999)
    expect(times).toBe(0)
    jest.advanceTimersByTime(1)
    expect(times).toBe(1)
  })

  test('leaving the section stops the clock', () => {
    const stop = watch()
    jest.advanceTimersByTime(9_000)
    stop()
    show('hidden')
    show('visible')
    jest.advanceTimersByTime(60_000)
    expect(times).toBe(0)
  })
})
