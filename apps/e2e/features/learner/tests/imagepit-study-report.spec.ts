/**
 * IMAGEPIT: a learner on a path reads, passes a quiz and takes it again, and
 * follows the results. The manager and the admin see the same numbers.
 *
 * The tests build on each other.
 */
import { join } from 'node:path'
import type { Locator, Page } from '@playwright/test'
import { test, expect } from '../fixtures'
import { expectNoRawI18nKeys, horizontalOverflow } from '../../../core/guard'
import { uiLogin } from '../../../core/auth'
import { ADMIN_EMAIL, ADMIN_PASSWORD, uniqueSuffix } from '../../../core/instance'
import { ADMIN_STATE, AUTH_DIR } from '../../../core/sharedAuth'
import * as work from '../../assignments/api'
import * as api from '../api'

test.describe.configure({ mode: 'serial' })

const LEARNER_STATE = join(AUTH_DIR, 'imagepit-report-learner.json')
const MANAGER_STATE = join(AUTH_DIR, 'imagepit-report-manager.json')
const TODAY = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Tokyo' }).format(new Date())

const suffix = uniqueSuffix()
const PATH = `Training ${suffix}`
const COURSE = `Specifications ${suffix}`
const QUIZ = 'Comprehension quiz'
const EXERCISE = 'Written exercise'

let admin: string
let learnerToken: string
let managerToken: string
let learner: Awaited<ReturnType<typeof api.freshStudent>>
let group: any
let path: any
let quiz: work.SeededAssignment
let exercise: work.SeededAssignment
let lesson: any

const heading = (text: string) => ({ type: 'heading', attrs: { level: 2 }, content: [{ type: 'text', text }] })
const paragraph = (text: string) => ({ type: 'paragraph', content: [{ type: 'text', text }] })

test.beforeAll(async ({ browser }) => {
  admin = await api.login(ADMIN_EMAIL, ADMIN_PASSWORD)
  const org = await api.getOrg()
  quiz = await work.seedAssignment(admin, org, {
    courseName: COURSE, assignmentTitle: QUIZ, allowRetries: true,
    tasks: [{ title: 'Question', assignment_type: 'QUIZ', contents: work.TaskContents.quiz('a') }],
  })
  exercise = await work.seedAssignment(admin, org, {
    courseName: `Practice ${suffix}`, assignmentTitle: EXERCISE,
    tasks: [{ title: 'Question', assignment_type: 'SHORT_ANSWER', contents: work.TaskContents.shortAnswer(['right']) }],
  })
  lesson = await api.createDynamicActivity(admin, org, quiz.chapterId, 'Input conditions', {
    type: 'doc',
    content: [heading('Prepare'), paragraph('Collect the conditions'), heading('Check'), paragraph('Compare the results')],
  })
  await api.req('PUT', `/activities/${lesson.activity_uuid}`, admin, { extra_metadata: { reader_layout: 'sections' } })
  path = await api.createPath(admin, org, PATH, [quiz.courseUuid, exercise.courseUuid])

  group = await api.createUsergroup(admin, org, `Class ${suffix}`)
  learner = await api.freshStudent(admin, org, 'report-learner')
  const manager = await api.freshStudent(admin, org, 'report-manager')
  await api.addUsersToGroup(admin, group.id, [learner.id])
  await api.req('POST', `/usergroups/${group.id}/access`, admin, { resource_uuids: [path.path_uuid] })
  await api.req('POST', `/usergroups/${group.id}/managers`, admin, {
    user_id: manager.id, can_manage_members: false, can_view_progress: true, can_post: false,
  })
  learnerToken = await api.login(learner.email, learner.password)
  managerToken = await api.login(manager.email, manager.password)
  for (const [person, state] of [[learner, LEARNER_STATE], [manager, MANAGER_STATE]] as const) {
    // Pages of this browser would otherwise start with the session of the first test.
    const page = await browser.newPage({ storageState: { cookies: [], origins: [] } })
    await uiLogin(page, person.email, person.password)
    await page.context().storageState({ path: state })
    await page.close()
  }
})

const reportFor = (token: string) =>
  api.req<any>('GET', `/imagepit/study/${token === learnerToken ? '' : `learners/${learner.id}/`}reports/${path.path_uuid}`, token)

/** The report on screen shows these numbers, in the bars, the chart's table and the course. */
async function expectNumbers(view: Page | Locator, percent: number, counts: { sections: string; quizzes: string; exercises: string }) {
  await expect(view.getByRole('img', { name: `Completed ${percent}%` })).toBeVisible()
  for (const [kind, count] of Object.entries(counts)) {
    await expect(view.getByTestId(`study-metric-${kind}`)).toContainText(count)
  }
}

async function submitQuiz(right: boolean) {
  await work.saveTaskSubmission(learnerToken, quiz.assignmentUuid, quiz.taskUuids[0], work.SubmissionData.quiz({ a: right, b: !right }))
  await work.submitAssignment(learnerToken, quiz.assignmentUuid)
}

const workRow = (view: Page | Locator, name: string) => view.getByTestId('study-work').filter({ hasText: name })
const courseRow = (view: Page | Locator, name: string) => view.getByTestId('study-course').getByRole('button', { name })

test.describe('the learner', () => {
  test.use({ storageState: LEARNER_STATE })

  test('sees the dashboard alone until a path is started', { tag: '@imagepit' }, async ({ page, guard }) => {
    await page.goto('/trail?section=report')
    await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible()
    await expect(page.getByRole('tab', { name: 'Learning results' })).toHaveCount(0)

    for (const { courseUuid } of [quiz, exercise]) await api.enroll(learnerToken, courseUuid)
    await api.req('POST', `/paths/${path.path_uuid}/enroll`, learnerToken, {})
    await page.goto('/trail')
    // Without a study plan there is no tab for one.
    await expect(page.getByRole('tab', { name: 'Learning results' })).toBeVisible()
    await expect(page.getByRole('tab', { name: 'Study plan' })).toHaveCount(0)
    await expect(page.getByRole('tab', { name: 'Progress', exact: true })).toHaveAttribute('aria-selected', 'true')
    await expect(page.getByRole('region', { name: 'My paths' }).getByText(PATH)).toBeVisible()
    await guard.check()
  })

  test('starts from nothing', { tag: '@imagepit' }, async ({ page, guard }) => {
    await page.goto('/trail')
    await page.getByRole('tab', { name: 'Learning results' }).click()
    await expectNumbers(page, 0, { sections: '0 / 2', quizzes: '0 / 1', exercises: '0 / 1' })
    await expect(page.getByTestId('study-growth')).toHaveText('No change in 7 days.')
    await expect(page.getByTestId('study-today')).toHaveCount(0)
    await courseRow(page, COURSE).click()
    await expect(workRow(page, QUIZ).getByText('Not submitted')).toBeVisible()
    await expectNoRawI18nKeys(page, 'learning results')

    // Straight from the report to the work that is left.
    await workRow(page, QUIZ).getByRole('link', { name: `Work on "${QUIZ}"` }).click()
    await expect(page).toHaveURL(new RegExp(api.activityPath(quiz.courseUuid, quiz.activityUuid)))
    await guard.check()
  })

  test('sees what was read and passed', { tag: '@imagepit' }, async ({ page, guard }) => {
    await api.completeActivity(learnerToken, lesson.activity_uuid)
    await submitQuiz(true)
    await work.saveTaskSubmission(learnerToken, exercise.assignmentUuid, exercise.taskUuids[0], work.SubmissionData.shortAnswer('wrong'))
    await work.submitAssignment(learnerToken, exercise.assignmentUuid)

    await page.goto('/trail?section=report')
    await expectNumbers(page, 50, { sections: '2 / 2', quizzes: '1 / 1', exercises: '0 / 1' })
    const growth = page.getByTestId('study-growth')
    await expect(growth).toHaveText('2 more in 7 days.')
    await page.getByRole('tab', { name: '28 days' }).click()
    await expect(growth).toHaveText('2 more in 28 days.')
    await page.getByText('Show the numbers as a table').click()
    await expect(page.getByRole('table').getByRole('row')).toHaveCount(29)
    await expect(page.getByRole('table').getByRole('row').last().getByRole('cell')).toHaveText(['2', '2'])

    // Each count has its own line.
    await page.getByTestId('study-metric-exercises').click()
    await expect(growth).toHaveText('No change in 28 days.')
    await page.getByTestId('study-metric-quizzes').click()
    await expect(growth).toHaveText('1 more in 28 days.')

    await expect(page.getByTestId('study-today')).toHaveCount(2)
    await expect(page.getByRole('button', { name: "Open today's study plan" })).toHaveCount(0)
    await courseRow(page, COURSE).click()
    await expect(workRow(page, QUIZ).getByText('Passed', { exact: true })).toBeVisible()
    await expect(workRow(page, QUIZ).getByRole('link')).toHaveCount(0)
    await courseRow(page, `Practice ${suffix}`).click()
    await expect(workRow(page, EXERCISE).getByText('Not passed')).toBeVisible()
    await expect(workRow(page, EXERCISE).getByRole('link')).toBeVisible()
    await expect(page.getByTestId('study-course').first()).toContainText(COURSE)
    await page.getByRole('tab', { name: 'In progress first' }).click()
    await expect(page.getByTestId('study-course').first()).toContainText(`Practice ${suffix}`)
    await guard.check()
  })

  test('keeps the pass while taking the quiz again', { tag: '@imagepit' }, async ({ page, guard }) => {
    await work.retryMe(learnerToken, quiz.assignmentUuid)
    await page.goto('/trail?section=report')
    // The quiz is unfinished again, and with it the course.
    await expectNumbers(page, 0, { sections: '2 / 2', quizzes: '1 / 1', exercises: '0 / 1' })
    await expect(page.getByText('Retaking work that was passed before.')).toBeVisible()
    await courseRow(page, COURSE).click()
    await expect(workRow(page, QUIZ).getByText('Retaking')).toBeVisible()
    await expect(workRow(page, QUIZ).getByText('Passed before')).toBeVisible()
    await expect(workRow(page, QUIZ).getByRole('link')).toBeVisible()

    await submitQuiz(true)
    await page.reload()
    await expectNumbers(page, 50, { sections: '2 / 2', quizzes: '1 / 1', exercises: '0 / 1' })
    await expect(page.getByText('Retaking work that was passed before.')).toHaveCount(0)
    await guard.check()
  })

  test("goes from today's results to today's plan", { tag: '@imagepit' }, async ({ page, guard }) => {
    const [chapter] = (await api.req<any>('GET', `/courses/${quiz.courseUuid}/meta`, admin)).chapters
    await api.req('POST', `/imagepit/study/groups/${group.id}/plans`, admin, {
      path_uuid: path.path_uuid, name: `Schedule ${suffix}`,
      schedule: {
        holidays: [],
        entries: [{ date: TODAY, course_uuid: quiz.courseUuid, chapter_uuid: chapter.chapter_uuid, theme: '', sections: [] }],
      },
    })
    await page.goto('/trail?section=report')
    await page.getByRole('button', { name: "Open today's study plan" }).click()
    await expect(page.getByRole('tab', { name: 'Study plan' })).toHaveAttribute('aria-selected', 'true')
    await expect(page.locator(`[data-day="${TODAY}"]`)).toHaveAttribute('aria-selected', 'true')
    await guard.check()
  })

  test('reads the report on a phone', { tag: '@imagepit' }, async ({ page, guard }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    await page.goto('/trail?section=report')
    await expectNumbers(page, 50, { sections: '2 / 2', quizzes: '1 / 1', exercises: '0 / 1' })
    await courseRow(page, COURSE).click()
    await expect(workRow(page, QUIZ)).toBeVisible()
    expect(await horizontalOverflow(page)).toBeLessThanOrEqual(0)
    await guard.check()
  })
})

for (const [who, state, url] of [
  ['the manager of the group', MANAGER_STATE, () => `/groups?group=${group.id}&section=progress`],
  ['the administrator', ADMIN_STATE, () => `/dash/users/settings/users?user=${learner.id}&utab=learning`],
] as const) {
  test.describe(who, () => {
    test.use({ storageState: state })

    test('sees the numbers of the learner', { tag: '@imagepit' }, async ({ page, guard }) => {
      expect(await reportFor(who === 'the administrator' ? admin : managerToken)).toEqual(await reportFor(learnerToken))
      await page.goto(url())
      await page.getByRole('button', { name: /^Open the learning record of/ }).click()
      const view = page.getByRole('dialog', { name: /^Learning record of/ })
      await view.getByRole('tab', { name: 'Learning results' }).click()
      await expectNumbers(view, 50, { sections: '2 / 2', quizzes: '1 / 1', exercises: '0 / 1' })
      await courseRow(view, `Practice ${suffix}`).click()
      await expect(workRow(view, EXERCISE).getByText('Not passed')).toBeVisible()
      // The work is the learner's to do.
      await expect(workRow(view, EXERCISE).getByRole('link')).toHaveCount(0)
      await expectNoRawI18nKeys(page, 'learning results of a learner')
      await view.getByRole('button', { name: "Open today's study plan" }).click()
      await expect(view.locator(`[data-day="${TODAY}"]`)).toHaveAttribute('aria-selected', 'true')
      await guard.check()
    })
  })
}
