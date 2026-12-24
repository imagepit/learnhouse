import { afterEach, beforeEach, describe, expect, jest, test } from 'bun:test'
import {
  EMPTY_NOTES, STUDIED_AFTER, afterVisibleFor, changedNotes, dayMarks, initialPlan, journalHint, journalState, withJournal,
} from '../lib/imagepitStudy.ts'

const notes = (fields = {}) => ({ ...EMPTY_NOTES, ...fields })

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

describe('notes of a day', () => {
  test('only what changed is sent, cleared texts included', () => {
    const saved = notes({ plan: '計画', learned: '学び' })
    expect(changedNotes(saved, { ...saved })).toEqual({})
    expect(changedNotes(saved, notes({ plan: '計画', noticed: '気づき', consult: true })))
      .toEqual({ learned: '', noticed: '気づき', consult: true })
  })

  test('a day is empty, a draft, shared, or changed since it was shared', () => {
    const draft = notes({ plan: '計画' })
    expect(journalState(null)).toBe('empty')
    expect(journalState({ draft: notes({ plan: ' \n' }), shared: null })).toBe('empty')
    expect(journalState({ draft: notes({ consult: true }), shared: null })).toBe('draft')
    expect(journalState({ draft, shared: null })).toBe('draft')
    expect(journalState({ draft, shared: { ...draft } })).toBe('shared')
    expect(journalState({ draft: notes(), shared: draft })).toBe('changed')
  })
})

describe('the calendar', () => {
  const day = (fields) => ({ date: '2027-05-11', results: [], carried: null, journal: null, ...fields })

  test('marks show what was studied and reflected on, not plans', () => {
    expect(dayMarks(day({ results: [{}] }))).toEqual({ studied: true, reflected: false })
    expect(dayMarks(day({ carried: { date: '2027-05-10', text: '抱負' } }))).toEqual({ studied: false, reflected: false })
    expect(dayMarks(day({ journal: { draft: notes({ plan: '計画', consult: true }) } })).reflected).toBe(false)
    expect(dayMarks(day({ journal: { draft: notes({ tomorrow: '抱負' }) } })).reflected).toBe(true)
    // Others are marked by what was shared.
    expect(dayMarks(day({ journal: { shared: notes({ learned: '学び' }) } })).reflected).toBe(true)
    expect(dayMarks(day({ journal: { shared: notes({ plan: '計画' }) } })).reflected).toBe(false)
  })

  test('a save replaces the notes of its day and nothing else', () => {
    const results = [{ title: '手順' }]
    const log = { start: '2027-04-26', end: '2027-06-06', days: [day({ results }), day({ date: '2027-05-10' })] }
    const journal = { version: 1 }
    expect(withJournal(log, '2027-05-11', journal).days).toEqual([day({ date: '2027-05-10' }), day({ results, journal })])
    expect(withJournal(log, '2027-05-12', journal).days).toHaveLength(3)
    // The same day may also be in the neighboring month's view; days outside a view are left out.
    expect(withJournal(log, '2027-06-07', journal)).toBe(log)
  })

  test('a day that cannot be written does not ask to share it again', () => {
    expect([true, false].map((shared) => journalHint(shared, true, false))).toEqual(['sharedHint', 'shareHint'])
    expect(journalHint(true, false, true)).toBe('closedHint')
    expect(journalHint(true, false, false)).toBe('outsideHint')
    expect([true, false].map((closed) => journalHint(false, false, closed))).toEqual(['privateHint', 'privateHint'])
  })

  test('closed schedules open last', () => {
    const plan = (id, first_date, last_date, closed) => ({ id, first_date, last_date, closed, today: '2027-05-11' })
    const running = plan(1, '2027-05-01', '2027-05-31', true)
    expect(initialPlan([running, plan(2, '2027-04-01', '2027-04-30', false)]).id).toBe(2)
    expect(initialPlan([running, plan(3, '2027-03-01', '2027-03-31', true)]).id).toBe(1)
  })
})
