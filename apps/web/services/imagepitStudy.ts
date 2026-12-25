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

/** A plan as listed next to what was studied. `closed`: only the records are left. */
export type StudyPlanItem = Pick<StudyPlanSummary, 'id' | 'name' | 'first_date' | 'last_date' | 'today'> & {
  closed: boolean
  /** The group to change the schedule in, for viewers who may. */
  edit_group_id: number | null
}

export type StudyResult = {
  kind: 'section' | 'lesson' | 'quiz' | 'exercise' | 'assignment'
  state: 'learned' | 'read' | 'reread' | 'completed' | 'submitted' | 'passed' | 'failed'
  off_plan: 'review' | 'extra' | null
  course_name: string
  course_uuid: string | null
  chapter_name: string
  activity_uuid: string | null
  activity_name: string
  section_id: string
  title: string
}

export type StudyNotes = { plan: string; learned: string; noticed: string; tomorrow: string; consult: boolean }

export type StudyComment = { id: number; author_name: string; mine: boolean; body: string; created_at: string }

/** A day as shared with those who follow the learner. */
export type SharedJournal = { shared: StudyNotes; shared_on: string; comments: StudyComment[] }

/** A day as its author sees it, the draft included. */
export type OwnJournal = {
  version: number
  draft: StudyNotes
  updated_on: string
  shared: StudyNotes | null
  shared_on: string | null
  comments: StudyComment[]
}

export type StudyLogDay<Journal = OwnJournal | SharedJournal> = {
  date: string
  results: StudyResult[]
  /** The aim written on the study day before. */
  carried: { date: string; text: string } | null
  journal: Journal | null
}

/** What was studied and written between two days. Days with nothing are left out. */
export type StudyLog = { start: string; end: string; days: StudyLogDay[] }

export type StudyReportItem = { path_uuid: string; name: string }

export type StudyCount = { done: number; total: number }

/** Lesson sections read, and quizzes and exercises passed. */
export type StudyCounts = { sections: StudyCount; quizzes: StudyCount; exercises: StudyCount }

/** Totals up to and including a day. */
export type StudyTrendDay = { date: string; sections: number; quizzes: number; exercises: number }

export type StudyReportLesson = {
  activity_uuid: string
  name: string
  /** The learner cannot open it yet; `sections` is then empty. */
  locked: boolean
  read: StudyCount
  /** One without an id or a title for a lesson that is not split. `read_on` is null when the day is unknown. */
  sections: { section_id: string; title: string; read: boolean; read_on: string | null }[]
}

export type StudyReportWork = {
  activity_uuid: string
  name: string
  kind: 'quiz' | 'exercise'
  /** Where the latest attempt stands; `passed` stays true through later ones. */
  state: 'not_submitted' | 'pending' | 'retrying' | 'failed' | 'passed'
  passed: boolean
  passed_on: string | null
  locked: boolean
}

export type StudyReportChapter = {
  name: string
  counts: StudyCounts
  lessons: StudyReportLesson[]
  work: StudyReportWork[]
}

export type StudyReportCourse = {
  course_uuid: string
  /** Empty, like `chapters`, when `hidden`: the learner may not see the course. */
  name: string
  hidden: boolean
  required: boolean
  state: 'not_started' | 'in_progress' | 'paused' | 'completed'
  counts: StudyCounts
  chapters: StudyReportChapter[]
}

/** What a learner has read and passed on a learning path. */
export type StudyReport = StudyReportItem & {
  today: string
  percent: number
  courses_done: number
  courses_needed: number
  /** Assignments passed before whose latest attempt is not. */
  retaking: number
  counts: StudyCounts
  /** Four weeks up to today, and the day before them. */
  days: StudyTrendDay[]
  /** A plan of this path with something to study today. */
  plan_id: number | null
  courses: StudyReportCourse[]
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
  learner: (learnerId: number, orgId: number) => ['imagepit-study', 'learner', learnerId, orgId] as const,
  /** `learnerId` is 0 for one's own days. */
  logs: (learnerId: number, planId: number) => ['imagepit-study', 'log', learnerId, planId] as const,
  log: (learnerId: number, planId: number, start: string) =>
    ['imagepit-study', 'log', learnerId, planId, start] as const,
  /** `learnerId` is 0 for one's own reports. */
  reports: (learnerId: number, orgId: number) => ['imagepit-study', 'reports', learnerId, orgId] as const,
  report: (learnerId: number, pathUuid: string) => ['imagepit-study', 'report', learnerId, pathUuid] as const,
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
  request<StudyPlanItem[]>('GET', `plans?org_id=${orgId}`, token)

export const listLearnerStudyPlans = (learnerId: number, orgId: number, token?: string) =>
  request<StudyPlanItem[]>('GET', `learners/${learnerId}/plans?org_id=${orgId}`, token)

const planPath = (planId: number, learnerId?: number) => `${learnerId ? `learners/${learnerId}/` : ''}plans/${planId}`

/** One's own days, or with `learnerId` those of someone the caller follows. */
export async function readStudyLog(
  planId: number,
  start: string,
  end: string,
  learnerId?: number,
  token?: string
): Promise<StudyLog> {
  const days = await request<StudyLogDay[]>('GET', `${planPath(planId, learnerId)}/days?${query({ start, end })}`, token)
  return { start, end, days }
}

const reportPath = (learnerId?: number) => `${learnerId ? `learners/${learnerId}/` : ''}reports`

/** Learning paths with a report: one's own, or with `learnerId` those the caller may follow. */
export const listStudyReports = (orgId: number, learnerId?: number, token?: string) =>
  request<StudyReportItem[]>('GET', `${reportPath(learnerId)}?org_id=${orgId}`, token)

export const readStudyReport = (pathUuid: string, learnerId?: number, token?: string) =>
  request<StudyReport>('GET', `${reportPath(learnerId)}/${pathUuid}`, token)

export const recordStudySection = (
  data: { activity_uuid: string; section_id: string; finished: boolean },
  token?: string
) => request<void>('POST', 'sections', token, data)

export const saveStudyJournal = (
  planId: number,
  day: string,
  data: Partial<StudyNotes> & { version: number; share: boolean },
  token?: string
) => request<OwnJournal>('PUT', `plans/${planId}/days/${day}/journal`, token, data)

export const unshareStudyJournal = (planId: number, day: string, token?: string) =>
  request<OwnJournal>('DELETE', `plans/${planId}/days/${day}/share`, token)

export const addStudyComment = (planId: number, day: string, learnerId: number, body: string, token?: string) =>
  request<StudyComment[]>('POST', `${planPath(planId, learnerId)}/days/${day}/comments`, token, { body })

export const deleteStudyComment = (commentId: number, token?: string) =>
  request<void>('DELETE', `comments/${commentId}`, token)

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
