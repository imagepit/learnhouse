import { getAPIUrl } from '@services/config/config'

export type CompletionPolicy = {
  chapters: { id: number; name: string }[]
  assignments: { assignment_uuid: string; title: string; chapter_id: number | null }[]
  required_assignment_uuids: string[]
  eligible_assignment_uuids: string[]
  locked: boolean
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every(item => typeof item === 'string')
}

function isCompletionPolicy(value: unknown): value is CompletionPolicy {
  return isRecord(value)
    && isStringArray(value.required_assignment_uuids)
    && isStringArray(value.eligible_assignment_uuids)
    && typeof value.locked === 'boolean'
    && Array.isArray(value.chapters)
    && value.chapters.every((chapter: unknown) =>
      isRecord(chapter)
      && typeof chapter.id === 'number'
      && typeof chapter.name === 'string',
    )
    && Array.isArray(value.assignments)
    && value.assignments.every((assignment: unknown) =>
      isRecord(assignment)
      && typeof assignment.assignment_uuid === 'string'
      && typeof assignment.title === 'string'
      && (typeof assignment.chapter_id === 'number' || assignment.chapter_id === null)
    )
}

export async function getCompletionPolicy(courseUuid: string, token: string) {
  const response = await fetch(
    `${getAPIUrl()}courses/${encodeURIComponent(courseUuid)}/gradebook/completion`,
    {
      headers: { Authorization: `Bearer ${token}` },
      cache: 'no-store',
    },
  )
  if (!response.ok) throw new Error('Could not load course completion settings')

  const data: unknown = await response.json()
  if (!isCompletionPolicy(data)) throw new Error('Invalid course completion settings')
  return data
}

export async function updateCompletionPolicy(courseUuid: string, token: string, requiredAssignmentUuids: string[]) {
  const response = await fetch(
    `${getAPIUrl()}courses/${encodeURIComponent(courseUuid)}/gradebook/completion`,
    {
      method: 'PUT',
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ required_assignment_uuids: requiredAssignmentUuids }),
      cache: 'no-store',
    },
  )
  if (response.status === 409) return { status: 'locked' } as const
  if (!response.ok) throw new Error('Could not update course completion settings')

  const data: unknown = await response.json()
  if (!isCompletionPolicy(data)) throw new Error('Invalid course completion settings')
  return { status: 'saved', policy: data } as const
}
