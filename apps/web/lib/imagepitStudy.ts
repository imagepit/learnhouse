// IMAGEPIT: date and layout rules of the study plan calendar. Days are
// "YYYY-MM-DD" strings handled in UTC, so the device's time zone never moves them.
import type {
  OwnJournal, StudyDay, StudyEntry, StudyLog, StudyLogDay, StudyNotes, StudyPlanSummary,
} from '../services/imagepitStudy'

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

/**
 * The plan running today, else the next one to start, else the last one that
 * ended. Closed plans, of which only the records are left, come after the rest.
 */
export function initialPlan<T extends Pick<StudyPlanSummary, 'first_date' | 'last_date' | 'today'> & { closed?: boolean }>(
  plans: readonly T[]
): T | undefined {
  const open = plans.filter((plan) => !plan.closed)
  const byStart = [...(open.length ? open : plans)].sort((a, b) => a.first_date.localeCompare(b.first_date))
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

// ── what was studied and written ──

/** How long a section stays on screen before it counts as studied. */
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

export const REFLECTION = ['learned', 'noticed', 'tomorrow'] as const

export const EMPTY_NOTES: StudyNotes = { plan: '', learned: '', noticed: '', tomorrow: '', consult: false }

/** The fields that differ, with their new content. */
export function changedNotes(from: StudyNotes, to: StudyNotes): Partial<StudyNotes> {
  const keys = Object.keys(EMPTY_NOTES) as (keyof StudyNotes)[]
  return Object.fromEntries(keys.filter((key) => from[key] !== to[key]).map((key) => [key, to[key]]))
}

const isBlank = (notes: StudyNotes) => !notes.consult && !notes.plan.trim() && REFLECTION.every((key) => !notes[key].trim())

export type JournalState = 'empty' | 'draft' | 'shared' | 'changed'

/** Where a saved day stands: "changed" is shared, but rewritten since. */
export function journalState(journal: Pick<OwnJournal, 'draft' | 'shared'> | null): JournalState {
  if (!journal) return 'empty'
  if (!journal.shared) return isBlank(journal.draft) ? 'empty' : 'draft'
  return Object.keys(changedNotes(journal.shared, journal.draft)).length ? 'changed' : 'shared'
}

/** The note under a day: who reads it, and whether it can still be written. */
export function journalHint(shared: boolean, writable: boolean, closed: boolean) {
  if (writable) return shared ? 'sharedHint' : 'shareHint'
  if (!shared) return 'privateHint'
  return closed ? 'closedHint' : 'outsideHint'
}

/** The marks of a day on the calendar. A plan alone is no reflection. */
export function dayMarks(day: StudyLogDay): { studied: boolean; reflected: boolean } {
  const notes = day.journal && ('draft' in day.journal ? day.journal.draft : day.journal.shared)
  return { studied: day.results.length > 0, reflected: !!notes && REFLECTION.some((key) => notes[key].trim() !== '') }
}

/** The log with one day's journal replaced, as returned by a save. */
export function withJournal(log: StudyLog, date: string, journal: StudyLogDay['journal']): StudyLog {
  if (date < log.start || log.end < date) return log
  const day = log.days.find((item) => item.date === date) ?? { date, results: [], carried: null, journal }
  return { ...log, days: [...log.days.filter((item) => item.date !== date), { ...day, journal }] }
}
