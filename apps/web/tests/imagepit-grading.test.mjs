import { expect, test } from 'bun:test'
import { courseAssignments, summarizeGrading } from '../components/Pages/Courses/imagepitGrading'

const activity = n => ({ activity_uuid: 'activity_' + n, activity_type: 'TYPE_ASSIGNMENT', name: 'Task ' + n })
const course = {
  course_uuid: 'course_a',
  chapters: [{ activities: [
    { activity_type: 'TYPE_DYNAMIC' }, ...Array.from({ length: 8 }, (_, i) => activity(i + 1)),
    { activity_type: 'TYPE_DYNAMIC' },
  ] }],
}
const row = (n, status, extra = {}) => ({
  course, activity_uuid: 'activity_' + n, assignment_uuid: 'assignment_' + n,
  status, attempt: 1, ungraded: false, ...extra,
})
const summarize = (rows, source = course) => summarizeGrading(source.course_uuid, courseAssignments(source), rows)

test('counts submitted and late work in course order without turning completion into a grade', () => {
  const rows = [row(8, 'late'), row(4, 'submitted'), row(7, 'submitted'), row(3, 'submitted'),
    ...[1, 2, 5, 6].map(n => row(n, 'graded'))]
  const result = summarize([...rows, row(1, 'submitted', { course: { course_uuid: 'course_b' } })])
  expect(result.pending.map(a => a.name)).toEqual(['Task 3', 'Task 4', 'Task 7', 'Task 8'])
  expect(result.state).toBe('pending')
  expect(summarize(rows.map(r => ({ ...r, status: 'graded', grade: { passed: false } }))).state).toBe('graded')
})

test('ignores ungraded work, locked content and non-assignment activities', () => {
  const source = { ...course, chapters: [
    { activities: [activity(1), { ...activity(2), is_locked: true }, { activity_type: 'TYPE_DYNAMIC' }] },
    { is_locked: true, activities: [activity(3)] }, { drip_locked: true, activities: [activity(4)] },
  ] }
  expect(courseAssignments(source)).toEqual([activity(1)])
  expect(summarize([row(1, 'submitted', { ungraded: true }), row(2, 'late')], source).state).toBe('none')
  expect(summarize([], { ...course, chapters: [] }).state).toBe('none')
})

test('withholds all graded while a hidden submission still awaits grading', () => {
  const source = { ...course, chapters: [
    { activities: [activity(1)] },
    { drip_locked: true, activities: [activity(2)] },
  ] }
  const graded = row(1, 'graded')
  for (const status of ['submitted', 'late']) {
    expect(summarize([graded, row(2, status)], source)).toEqual({ state: 'partial', pending: [] })
  }
  expect(summarize([graded, row(2, 'submitted', { ungraded: true })], source).state).toBe('graded')
  expect(summarize([graded, row(2, 'submitted'), row(2, 'graded', { attempt: 2 })], source).state).toBe('graded')
  expect(summarize([graded, row(2, 'submitted', { course: { course_uuid: 'course_b' } })], source).state).toBe('graded')
})

test('uses the current attempt and never counts a retry draft as submitted', () => {
  const source = { ...course, chapters: [{ activities: [activity(1)] }] }
  const retry = row(1, 'in_progress', { attempt: 2 })
  expect(summarize([retry, row(1, 'submitted')], source).state).toBe('open')
  expect(summarize([row(1, 'not_started')], source).state).toBe('open')
  const latest = row(1, 'graded', { attempt: 2, updated_at: '2026-12-15' })
  expect(summarize([latest, retry], source).state).toBe('graded')
  expect(summarize([retry, latest], source).state).toBe('graded')
  expect(summarize([row(1, 'submitted'), row(1, 'submitted')], source).pending).toHaveLength(1)
})

test('does not infer all graded from a capped or incomplete list', () => {
  expect(summarize([row(1, 'graded')]).state).toBe('partial')
  expect(summarize([]).state).toBe('partial')
  expect(summarize([row(1, 'submitted')]).pending).toHaveLength(1)
})
