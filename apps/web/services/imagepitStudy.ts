// IMAGEPIT: study plans of user groups (/api/v1/imagepit/study).
// Dates are calendar days, "YYYY-MM-DD", in the training's time zone. The API
// decides which day is today; nothing here reads the device clock.
import { getAPIUrl } from '@services/config/config'
import { RequestBodyWithAuthHeader, detailMessage } from '@services/utils/ts/requests'

export type StudyState = 'done' | 'current' | 'planned'
export type StudyHoliday = { date: string; name: string }

export type StudySection = {
  activity_uuid: string
  section_id: string
  activity_name: string
  title: string
  missing: boolean
}

export type StudyEntry = {
  course_uuid: string | null
  course_name: string
  chapter_uuid: string | null
  chapter_name: string
  chapter_number: number | null
  theme: string
  whole_chapter: boolean
  sections: StudySection[]
}

export type StudyDay = { date: string; state: StudyState; entries: StudyEntry[] }

export type StudyPlanSummary = {
  id: number
  name: string
  path_uuid: string
  path_name: string
  version: number
  first_date: string
  last_date: string
  today: string
}

export type StudyPlan = StudyPlanSummary & {
  start: string
  end: string
  course_uuids: string[]
  holidays: StudyHoliday[]
  days: StudyDay[]
}

export type StudyCourseOption = {
  course_uuid: string
  name: string
  required: boolean
  chapters: { chapter_uuid: string; name: string }[]
}

export type StudyDraftRequest = {
  path_uuid: string
  start_date: string
  weekdays: number[]
  holidays: StudyHoliday[]
  days_per_chapter: number
  elective_uuids: string[]
}

export type StudyDraftEntry = {
  date: string
  course_uuid: string
  course_name: string
  chapter_uuid: string
  chapter_name: string
}

export type StudySchedule = {
  entries: {
    date: string
    course_uuid: string
    chapter_uuid: string
    theme: string
    sections: { activity_uuid: string; section_id: string }[]
  }[]
  holidays: StudyHoliday[]
}

export class StudyApiError extends Error {
  status: number
  /** STUDY_... for refusals the screens explain, with the day it is about. */
  code?: string
  date?: string
  constructor(message: string, status: number, code?: string, date?: string) {
    super(message)
    this.status = status
    this.code = code
    this.date = date
  }
}

export const studyKeys = {
  all: ['imagepit-study'] as const,
  mine: (orgId: number) => ['imagepit-study', 'mine', orgId] as const,
  month: (planId: number, start: string) => ['imagepit-study', 'plan', planId, start] as const,
  group: (groupId: number) => ['imagepit-study', 'group', groupId] as const,
  whole: (planId: number, version: number) => ['imagepit-study', 'whole', planId, version] as const,
  courses: (groupId: number, pathUuid: string) => ['imagepit-study', 'courses', groupId, pathUuid] as const,
  sections: (groupId: number, chapterUuid: string) => ['imagepit-study', 'sections', groupId, chapterUuid] as const,
}

async function request<T>(method: string, path: string, token: string | undefined, body?: unknown): Promise<T> {
  const res = await fetch(`${getAPIUrl()}imagepit/study/${path}`, RequestBodyWithAuthHeader(method, body, null, token))
  if (res.status === 204) return undefined as T
  const data = await res.json().catch(() => null)
  if (!res.ok) {
    const detail = data?.detail
    throw new StudyApiError(detailMessage(detail, res.statusText), res.status, detail?.code, detail?.date)
  }
  return data as T
}

const query = (params: Record<string, string>) => new URLSearchParams(params).toString()

export const listMyStudyPlans = (orgId: number, token?: string) =>
  request<StudyPlanSummary[]>('GET', `plans?org_id=${orgId}`, token)

export const readStudyPlan = (planId: number, start: string, end: string, token?: string) =>
  request<StudyPlan>('GET', `plans/${planId}?${query({ start, end })}`, token)

export const listGroupStudyPlans = (groupId: number, token?: string) =>
  request<StudyPlanSummary[]>('GET', `groups/${groupId}/plans`, token)

export const listStudyCourses = (groupId: number, pathUuid: string, token?: string) =>
  request<StudyCourseOption[]>('GET', `groups/${groupId}/courses?${query({ path_uuid: pathUuid })}`, token)

export const listStudySections = (groupId: number, pathUuid: string, chapterUuid: string, token?: string) =>
  request<StudySection[]>(
    'GET',
    `groups/${groupId}/sections?${query({ path_uuid: pathUuid, chapter_uuid: chapterUuid })}`,
    token
  )

export const draftStudyPlan = (groupId: number, data: StudyDraftRequest, token?: string) =>
  request<StudyDraftEntry[]>('POST', `groups/${groupId}/draft`, token, data)

export const createStudyPlan = (
  groupId: number,
  data: { path_uuid: string; name: string; schedule: StudySchedule },
  token?: string
) => request<StudyPlanSummary>('POST', `groups/${groupId}/plans`, token, data)

export const updateStudyPlan = (
  planId: number,
  data: { version: number; name: string; today: string; schedule?: StudySchedule },
  token?: string
) => request<StudyPlanSummary>('PUT', `plans/${planId}`, token, data)

export const deleteStudyPlan = (planId: number, version: number, token?: string) =>
  request<void>('DELETE', `plans/${planId}?version=${version}`, token)
