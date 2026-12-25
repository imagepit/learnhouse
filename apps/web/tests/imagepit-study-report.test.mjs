import { describe, expect, test } from 'bun:test'
import { readFileSync } from 'node:fs'
import {
  addDays, needsWork, orderCourses, percentOf, REPORT_KINDS, reportTrend, todayResults, trendTicks,
} from '../lib/imagepitStudy.ts'

const readJson = (path) => JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'))
const TODAY = '2027-05-11'

/** 29 days up to today; `rises` maps how many days ago something was added to how much. */
function days(kind, before, rises = {}) {
  let total = before
  return Array.from({ length: 29 }, (_, index) => {
    total += rises[28 - index] ?? 0
    return { date: addDays(TODAY, index - 28), sections: 0, quizzes: 0, exercises: 0, [kind]: total }
  })
}

describe('growth', () => {
  test('a week and four weeks include today and start from the day before', () => {
    const log = days('sections', 10, { 27: 4, 7: 2, 6: 1, 0: 3 })
    const week = reportTrend(log, 'sections', 7)
    expect(week.points.map(({ date, total, added }) => [date.slice(5), total, added])).toEqual([
      ['05-05', 17, 1], ['05-06', 17, 0], ['05-07', 17, 0], ['05-08', 17, 0], ['05-09', 17, 0], ['05-10', 17, 0],
      ['05-11', 20, 3],
    ])
    expect(week.added).toBe(4)
    const month = reportTrend(log, 'sections', 28)
    expect([month.points.length, month.points[0], month.added]).toEqual([
      28, { date: '2027-04-14', total: 14, added: 4 }, 10,
    ])
  })

  test('nothing yet, and nothing new, are flat lines', () => {
    expect(reportTrend(days('quizzes', 0), 'quizzes', 28).added).toBe(0)
    const flat = reportTrend(days('quizzes', 5), 'quizzes', 7)
    expect([flat.added, new Set(flat.points.map((point) => point.total))]).toEqual([0, new Set([5])])
  })

  test('the axis has whole, round numbers around the line', () => {
    expect(trendTicks([0, 0])).toEqual([0, 1])
    expect(trendTicks([5, 5])).toEqual([5, 6])
    expect(trendTicks([0, 4])).toEqual([0, 1, 2, 3, 4])
    expect(trendTicks([3, 12])).toEqual([0, 5, 10, 15])
    expect(trendTicks([96, 131])).toEqual([80, 100, 120, 140])
    for (const [low, high] of [[0, 1], [7, 8], [0, 300], [287, 300], [19, 21], [0, 2500]]) {
      const ticks = trendTicks([low, high])
      expect(ticks.length).toBeGreaterThanOrEqual(2)
      expect(ticks.length).toBeLessThanOrEqual(5)
      expect(ticks[0]).toBeLessThanOrEqual(low)
      expect(ticks.at(-1)).toBeGreaterThanOrEqual(high)
      expect(ticks.every(Number.isInteger)).toBe(true)
    }
  })

  test('a count out of nothing is no percentage', () => {
    expect([percentOf({ done: 0, total: 0 }), percentOf({ done: 1, total: 3 }), percentOf({ done: 3, total: 3 })]).toEqual([0, 33, 100])
  })
})

describe('what to do next', () => {
  test('courses under way come first on request, the rest stay in path order', () => {
    const courses = ['completed', 'in_progress', 'not_started', 'in_progress', 'paused'].map((state, id) => ({ id, state }))
    expect(orderCourses(courses, false).map(({ id }) => id)).toEqual([0, 1, 2, 3, 4])
    expect(orderCourses(courses, true).map(({ id }) => id)).toEqual([1, 3, 0, 2, 4])
  })

  test('work left to do is offered unless it is being graded, passed or not open yet', () => {
    const offered = ['not_submitted', 'pending', 'retrying', 'failed', 'passed'].filter((state) => needsWork({ state, locked: false }))
    expect(offered).toEqual(['not_submitted', 'retrying', 'failed'])
    expect(needsWork({ state: 'not_submitted', locked: true })).toBe(false)
  })

  test('today lists what was read or passed for the first time today', () => {
    const section = (title, read_on) => ({ section_id: title, title, read: !!read_on, read_on })
    const lesson = (name, ...sections) => ({ activity_uuid: name, name, sections })
    const work = (name, kind, passed_on) => ({ activity_uuid: name, name, kind, passed_on })
    const courses = [
      {
        name: '仕様の読み方',
        chapters: [{
          lessons: [
            lesson('入力条件', section('手順', TODAY), section('確認', '2027-05-10'), section('例', TODAY)),
            lesson('動画', section('', TODAY)),
            lesson('未読', section('前提', null)),
          ],
          work: [work('クイズ', 'quiz', TODAY), work('演習', 'exercise', '2027-05-10'), work('未合格', 'exercise', null)],
        }],
      },
      { name: '', chapters: [] },
    ]
    expect(todayResults({ today: TODAY, courses }).map(({ kind, name, titles, course }) => [kind, name, titles, course])).toEqual([
      ['text', '入力条件', ['手順', '例'], '仕様の読み方'], ['text', '動画', [], '仕様の読み方'], ['quiz', 'クイズ', [], '仕様の読み方'],
    ])
    expect(todayResults({ today: '2027-05-12', courses })).toEqual([])
  })
})

test('every state and count has a Japanese and an English name', () => {
  const [ja, en] = ['ja', 'en'].map((lang) => readJson(`../locales/imagepit/${lang}.json`).imagepit.study.report)
  const keys = (value, prefix = '') =>
    Object.entries(value).flatMap(([key, item]) => (typeof item === 'string' ? [prefix + key] : keys(item, `${prefix}${key}.`)))
  expect(keys(en).sort()).toEqual(keys(ja).sort())
  for (const text of [ja, en]) {
    expect(Object.keys(text.kinds)).toEqual([...REPORT_KINDS])
    expect(Object.keys(text.short)).toEqual([...REPORT_KINDS])
    expect(Object.keys(text.state).sort()).toEqual(['failed', 'not_submitted', 'passed', 'pending', 'retrying'])
    expect(Object.keys(text.courseState).sort()).toEqual(['completed', 'in_progress', 'not_started', 'paused'])
  }
})
