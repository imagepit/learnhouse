import { getCourseCompletion } from './imagepitCompletion'

const clean = (uuid: unknown) => String(uuid ?? '').replace(/^course_/, '')
const pendingActivityChanges = new WeakMap<object, Set<string>>()

/** Desktop, mobile and session controls share the same mutation guard per cache. */
export function beginActivityCompletionChange(cache: object, activityUuid: string): (() => void) | null {
  let pending = pendingActivityChanges.get(cache)
  if (!pending) {
    pending = new Set()
    pendingActivityChanges.set(cache, pending)
  }
  if (pending.has(activityUuid)) return null
  pending.add(activityUuid)
  return () => { pending.delete(activityUuid) }
}

export function findCompletionRun(trail: any, courseUuid: string): any | null {
  const key = clean(courseUuid)
  if (!key) return null
  const runs = Array.isArray(trail?.runs) ? trail.runs : []
  return runs.find((run: any) => clean(run?.course?.course_uuid ?? run?.course_uuid) === key) ?? null
}

function courseActivityIds(course: any): number[] {
  const ids: number[] = []
  for (const chapter of course?.chapters ?? []) {
    for (const activity of chapter?.activities ?? []) {
      if (typeof activity?.id === 'number') ids.push(activity.id)
    }
  }
  return ids
}

function completedIds(run: any): Set<number> {
  const done = new Set<number>()
  for (const step of run?.steps ?? []) {
    if (step?.complete === true && typeof step.activity_id === 'number') done.add(step.activity_id)
  }
  return done
}

function lessonsComplete(run: any, course: any): boolean {
  const ids = courseActivityIds(course)
  const done = completedIds(run)
  return ids.length > 0 && ids.every((id) => done.has(id))
}

/** A configured course uses the server result, including when all lessons are done. */
export function getTrailCourseCompletion(trail: any, course: any, trailUnavailable = false) {
  const run = findCompletionRun(trail, course?.course_uuid)
  return getCourseCompletion(run, lessonsComplete(run, course), trailUnavailable)
}

export function isCourseComplete(trail: any, course: any): boolean {
  return getTrailCourseCompletion(trail, course).completed
}

/** Only a newly completed lesson in an unconfigured course emits the legacy browser event. */
export function didCompleteLegacyCourse(previous: any, updated: any, course: any, activityId: number): boolean {
  if (!Array.isArray(previous?.runs) || !Array.isArray(updated?.runs)) return false
  const before = findCompletionRun(previous, course?.course_uuid)
  const after = findCompletionRun(updated, course?.course_uuid)
  const beforeIds = completedIds(before)
  const afterCompletion = getCourseCompletion(after, lessonsComplete(after, course))
  return courseActivityIds(course).includes(activityId)
    && !beforeIds.has(activityId)
    && !lessonsComplete(before, course)
    && getCourseCompletion(before, false).source === 'legacy'
    && afterCompletion.source === 'legacy'
    && afterCompletion.completed
}

/**
 * Predicts whether marking `activityId` finishes the lessons, for navigation
 * to the results page. The server can still report a course as in progress.
 */
export function willCompleteCourse(trail: any, course: any, activityId: number): boolean {
  const ids = courseActivityIds(course)
  if (!ids.includes(activityId)) return false
  const done = completedIds(findCompletionRun(trail, course?.course_uuid))
  return ids.every((id) => id === activityId || done.has(id))
}
