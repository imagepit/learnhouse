// IMAGEPIT: date and layout rules of the study plan calendar. Days are
// "YYYY-MM-DD" strings handled in UTC, so the device's time zone never moves them.
import type { StudyDay, StudyEntry, StudyPlanSummary } from '../services/imagepitStudy'

const DAY = 86_400_000
const RANGE_DAYS = 42

const toTime = (day: string) => Date.parse(`${day}T00:00:00Z`)
const toDay = (time: number) => new Date(time).toISOString().slice(0, 10)

export const addDays = (day: string, count: number) => toDay(toTime(day) + count * DAY)

export const monthOf = (day: string) => day.slice(0, 7)

export function addMonths(month: string, count: number): string {
  const date = new Date(`${month}-01T00:00:00Z`)
  date.setUTCMonth(date.getUTCMonth() + count)
  return date.toISOString().slice(0, 7)
}

/** Monday is 0, Sunday is 6. */
export const weekdayOf = (day: string) => (new Date(toTime(day)).getUTCDay() + 6) % 7

export function formatDay(day: string, locale: string, options: Intl.DateTimeFormatOptions): string {
  return new Intl.DateTimeFormat(locale, { ...options, timeZone: 'UTC' }).format(toTime(day))
}

/** The Monday-to-Sunday weeks a month view shows: four to six of them. */
export function monthWeeks(month: string): string[][] {
  const first = `${month}-01`
  const last = addDays(`${addMonths(month, 1)}-01`, -1)
  const weeks: string[][] = []
  for (let monday = addDays(first, -weekdayOf(first)); monday <= last; monday = addDays(monday, 7)) {
    weeks.push(Array.from({ length: 7 }, (_, index) => addDays(monday, index)))
  }
  return weeks
}

/** Ranges the API accepts (six weeks at most) that cover a whole plan. */
export function planRanges(first: string, last: string): { start: string; end: string }[] {
  const ranges: { start: string; end: string }[] = []
  for (let start = first; start <= last; start = addDays(start, RANGE_DAYS)) {
    const end = addDays(start, RANGE_DAYS - 1)
    ranges.push({ start, end: end < last ? end : last })
  }
  return ranges
}

/** The plan running today, else the next one to start, else the last one that ended. */
export function initialPlan<T extends Pick<StudyPlanSummary, 'first_date' | 'last_date' | 'today'>>(
  plans: readonly T[]
): T | undefined {
  const byStart = [...plans].sort((a, b) => a.first_date.localeCompare(b.first_date))
  return (
    byStart.find((plan) => plan.first_date <= plan.today && plan.today <= plan.last_date) ??
    byStart.find((plan) => plan.first_date > plan.today) ??
    byStart.sort((a, b) => b.last_date.localeCompare(a.last_date))[0]
  )
}

/** Today while the plan runs, otherwise its nearest day. */
export function initialDay(plan: Pick<StudyPlanSummary, 'first_date' | 'last_date' | 'today'>): string {
  if (plan.today < plan.first_date) return plan.first_date
  return plan.today > plan.last_date ? plan.last_date : plan.today
}

export type CourseBand = {
  key: string
  courseUuid: string | null
  name: string
  /** Column of the first day in the week, 0 to 6. */
  column: number
  days: number
  /** Row under the dates; courses that share a day are stacked. */
  lane: number
}

const courseKey = (entry: StudyEntry) => entry.course_uuid ?? `name:${entry.course_name}`

/**
 * One bar per run of neighboring days with the same course. A day without the
 * course (a day off, a weekend) and the end of the week cut the bar.
 */
export function weekBands(week: readonly string[], days: ReadonlyMap<string, StudyDay>): CourseBand[] {
  const bands: CourseBand[] = []
  let open: CourseBand[] = []
  week.forEach((day, column) => {
    const courses = new Map(days.get(day)?.entries.map((entry) => [courseKey(entry), entry]))
    open = open.filter((band) => courses.has(band.key))
    for (const [key, entry] of courses) {
      const running = open.find((band) => band.key === key)
      if (running) {
        running.days += 1
        continue
      }
      let lane = 0
      while (open.some((band) => band.lane === lane)) lane += 1
      const band = { key, courseUuid: entry.course_uuid, name: entry.course_name, column, days: 1, lane }
      open.push(band)
      bands.push(band)
    }
  })
  return bands
}

/** Where a lesson opens, at the section when the lesson has sections. */
export function lessonPath(courseUuid: string, activityUuid: string, sectionId = ''): string {
  const hash = sectionId ? `#${new URLSearchParams({ section: sectionId })}` : ''
  return `/course/${courseUuid.replace('course_', '')}/activity/${activityUuid.replace('activity_', '')}${hash}`
}
