import type { MyAssignment } from '@services/courses/assignments'

interface Activity {
  activity_uuid: string
  activity_type: string
  name: string
  is_locked?: boolean
}

export interface GradingCourse {
  course_uuid: string
  chapters?: { activities?: Activity[]; is_locked?: boolean; drip_locked?: boolean }[]
}

// Follow the learner's outline for visibility, translated titles and order.
export function courseAssignments(course: GradingCourse): Activity[] {
  const visible = new Map<string, Activity>()
  for (const chapter of course.chapters ?? []) {
    if (chapter.is_locked || chapter.drip_locked) continue
    for (const activity of chapter.activities ?? []) {
      if (activity.activity_type === 'TYPE_ASSIGNMENT' && !activity.is_locked) {
        visible.set(activity.activity_uuid, activity)
      }
    }
  }
  return [...visible.values()]
}

function isAwaitingGrade(row: MyAssignment) {
  return !row.ungraded && (row.status === 'submitted' || row.status === 'late')
}

export function summarizeGrading(courseUuid: string, activities: Activity[], rows: MyAssignment[]) {
  // Legacy submissions can have multiple rows for the same assignment.
  const current = new Map<string, MyAssignment>()
  for (const row of rows) {
    if (row.course.course_uuid !== courseUuid) continue
    const previous = current.get(row.activity_uuid)
    if (!previous || row.attempt > previous.attempt ||
        (row.attempt === previous.attempt && (row.updated_at ?? '') > (previous.updated_at ?? ''))) {
      current.set(row.activity_uuid, row)
    }
  }

  const pending: Activity[] = []
  let graded = 0
  let open = false
  let partial = false
  for (const activity of activities) {
    const row = current.get(activity.activity_uuid)
    // /assignments/me returns all open work but caps graded work across the org.
    // Missing rows cannot establish that grading is complete.
    if (!row) {
      partial = true
    } else if (isAwaitingGrade(row)) {
      pending.push(activity)
    } else if (!row.ungraded) {
      if (row.status === 'graded') graded++
      else open = true
    }
  }

  // A chapter can expire after submission. Keep locked work out of the count
  // and links, but don't claim grading is complete while it is still pending.
  if (graded > 0 && !pending.length && Array.from(current.values()).some(isAwaitingGrade)) {
    partial = true
  }

  const state = pending.length ? 'pending' : open ? 'open' : partial ? 'partial' : graded ? 'graded' : 'none'
  return { state, pending }
}
