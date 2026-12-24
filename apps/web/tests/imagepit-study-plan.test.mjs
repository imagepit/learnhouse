import { describe, expect, test } from 'bun:test'
import { readFileSync } from 'node:fs'
import { resolveReaderLocation, splitLessonSections } from '../components/Objects/Activities/DynamicCanva/lessonSections.ts'
import {
  addDays, addMonths, formatDay, initialDay, initialPlan, lessonPath, monthWeeks, planRanges, weekBands, weekdayOf,
} from '../lib/imagepitStudy.ts'

const readJson = (path) => JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'))
const cases = readJson('../../api/src/tests/fixtures/imagepit_lesson_sections.json')

const day = (date, ...courses) => [date, {
  date,
  state: 'planned',
  entries: courses.map((name) => ({ course_uuid: name ? `course_${name}` : null, course_name: name || '削除済み' })),
}]
const bands = (monday, ...days) => weekBands(Array.from({ length: 7 }, (_, index) => addDays(monday, index)), new Map(days))
  .map(({ name, column, days: length, lane }) => [name, column, length, lane])

describe('study calendar', () => {
  test('a month shows whole Monday to Sunday weeks', () => {
    const may = monthWeeks('2027-05')
    expect([may.length, may[0][0], may.at(-1)[6]]).toEqual([6, '2027-04-26', '2027-06-06'])
    expect(may.every((week) => week.length === 7 && weekdayOf(week[0]) === 0)).toBe(true)
    // February 2027 starts on a Monday and fills four weeks exactly.
    expect(monthWeeks('2027-02')).toHaveLength(4)
    expect([addMonths('2027-12', 1), addMonths('2027-01', -1)]).toEqual(['2028-01', '2026-12'])
    expect(addDays('2028-02-28', 2)).toBe('2028-03-01')
  })

  test('the device time zone does not move a day', () => {
    const original = process.env.TZ
    try {
      for (const zone of ['America/Los_Angeles', 'Pacific/Kiritimati', 'UTC']) {
        process.env.TZ = zone
        expect(weekdayOf('2027-05-12')).toBe(2)
        expect(formatDay('2027-05-12', 'ja', { month: 'long', day: 'numeric', weekday: 'short' })).toBe('5月12日(水)')
        expect(monthWeeks('2027-05')[0][0]).toBe('2027-04-26')
      }
    } finally {
      if (original === undefined) delete process.env.TZ
      else process.env.TZ = original
    }
  })

  test('neighboring days of a course form one bar, cut by days off', () => {
    expect(bands('2027-04-26',
      day('2027-04-26', '仕様'), day('2027-04-27', '仕様'), day('2027-04-28', '仕様'), day('2027-04-30', '仕様'),
    )).toEqual([['仕様', 0, 3, 0], ['仕様', 4, 1, 0]])
    expect(bands('2027-05-24',
      day('2027-05-24', '演習'), day('2027-05-25', '演習'), day('2027-05-26', '試験'), day('2027-05-27', '試験'),
    )).toEqual([['演習', 0, 2, 0], ['試験', 2, 2, 0]])
  })

  test('a course that goes on after the weekend starts a new bar', () => {
    const run = Array.from({ length: 14 }, (_, index) => day(addDays('2027-05-10', index), '演習'))
    expect(bands('2027-05-10', ...run)).toEqual([['演習', 0, 7, 0]])
    expect(bands('2027-05-17', ...run)).toEqual([['演習', 0, 7, 0]])
  })

  test('courses on the same day are stacked and keep their row', () => {
    expect(bands('2027-05-10',
      day('2027-05-10', 'A'), day('2027-05-11', 'A', 'B', 'B'), day('2027-05-12', 'B'), day('2027-05-13', 'C', 'B'),
    )).toEqual([['A', 0, 2, 0], ['B', 1, 3, 1], ['C', 3, 1, 0]])
    // A deleted course keeps its saved name.
    expect(bands('2027-05-10', day('2027-05-10', ''), day('2027-05-11', ''))).toEqual([['削除済み', 0, 2, 0]])
    expect(bands('2027-05-10')).toEqual([])
  })

  test('the first plan shown runs today, then starts next, then ended last', () => {
    const plan = (first_date, last_date) => ({ first_date, last_date, today: '2027-05-12' })
    const ended = plan('2027-01-05', '2027-02-01')
    const endedLater = plan('2026-12-01', '2027-03-31')
    const running = plan('2027-04-02', '2027-06-02')
    const next = plan('2027-06-07', '2027-06-30')
    const later = plan('2027-07-01', '2027-07-30')
    expect(initialPlan([ended, later, next, running, endedLater])).toBe(running)
    expect(initialPlan([ended, later, next, endedLater])).toBe(next)
    expect(initialPlan([ended, endedLater])).toBe(endedLater)
    expect(initialPlan([])).toBeUndefined()
    expect([running, next, ended].map(initialDay)).toEqual(['2027-05-12', '2027-06-07', '2027-02-01'])
  })

  test('a long plan is read in ranges of six weeks', () => {
    expect(planRanges('2027-04-02', '2027-06-02')).toEqual([
      { start: '2027-04-02', end: '2027-05-13' }, { start: '2027-05-14', end: '2027-06-02' },
    ])
    expect(planRanges('2027-04-02', '2027-04-02')).toEqual([{ start: '2027-04-02', end: '2027-04-02' }])
  })
})

describe('links into lessons', () => {
  test.each(cases)('section ids match the API: $name', ({ document, sections }) => {
    const reader = splitLessonSections(document)
    expect(reader.map(({ id, title }) => ({ id, title }))).toEqual(sections)
    for (const { id } of sections) {
      const url = new URL(lessonPath('course_c1', 'activity_a1', id), 'http://test')
      expect(url.pathname).toBe('/course/c1/activity/a1')
      expect(resolveReaderLocation(reader, url.hash).sectionId).toBe(id)
    }
  })

  test('a lesson without sections, or read in translation, opens at its start', () => {
    expect(lessonPath('course_c1', 'activity_a1')).toBe('/course/c1/activity/a1')
    const translated = splitLessonSections({ type: 'doc', content: [
      { type: 'heading', attrs: { level: 2 }, content: [{ type: 'text', text: 'Steps' }] },
      { type: 'heading', attrs: { level: 2 }, content: [{ type: 'text', text: 'Checks' }] },
    ] })
    const { hash } = new URL(lessonPath('course_c1', 'activity_a1', 'section-確認'), 'http://test')
    expect(resolveReaderLocation(translated, hash).sectionId).toBe('section-steps')
  })
})

test('every study plan text exists in Japanese and English', () => {
  const keys = (value, prefix = '') => Object.entries(value).flatMap(([key, item]) =>
    typeof item === 'string' ? [`${prefix}${key}`.replace(/_(one|other)$/, '')] : keys(item, `${prefix}${key}.`))
  const [ja, en] = ['ja', 'en'].map((lang) => [...new Set(keys(readJson(`../locales/imagepit/${lang}.json`).imagepit.study))].sort())
  expect(ja).toEqual(en)
  const source = [
    '../components/Dashboard/Pages/Users/OrgUserGroups/tabs/ImagepitStudyPlanTab.tsx',
    ...['StudyTabs', 'StudyPlan', 'StudyCalendar', 'StudyDay'].map((name) => `../components/Pages/Trail/ImagepitStudy/${name}.tsx`),
  ].map((path) => readFileSync(new URL(path, import.meta.url), 'utf8')).join('\n')
  const used = [...source.matchAll(/'imagepit\.study\.([\w.]+)'/g)].map((match) => match[1])
  expect(used.filter((key) => !ja.includes(key))).toEqual([])
})
