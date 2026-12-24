/**
 * IMAGEPIT: a learner plans the day, studies, reflects and shares. The
 * manager of the group answers, and learner and admin read the same comment.
 *
 * The tests build on each other, in the order of a study day.
 */
import { join } from 'node:path'
import type { Browser, Locator, Page } from '@playwright/test'
import { test, expect } from '../fixtures'
import { expectNoRawI18nKeys, horizontalOverflow } from '../../../core/guard'
import { uiLogin } from '../../../core/auth'
import { ADMIN_EMAIL, ADMIN_PASSWORD, uniqueSuffix } from '../../../core/instance'
import { ADMIN_STATE, AUTH_DIR } from '../../../core/sharedAuth'
import * as work from '../../assignments/api'
import * as api from '../api'

test.describe.configure({ mode: 'serial' })

const LEARNER_STATE = join(AUTH_DIR, 'imagepit-journal-learner.json')
const MANAGER_STATE = join(AUTH_DIR, 'imagepit-journal-manager.json')

// The training day in Japan, whatever the time zone of this machine.
const TODAY = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Tokyo' }).format(new Date())
const day = (offset: number) => new Date(Date.parse(TODAY) + offset * 86_400_000).toISOString().slice(0, 10)

const suffix = uniqueSuffix()
const PLAN = 'Read both sections, then the quiz'
const LEARNED = 'Conditions come before results'
const REWRITTEN = 'Conditions and limits come before results'
const COMMENT = 'Try the limits first tomorrow'

let admin: string
let learnerToken: string
let managerToken: string
let learner: Awaited<ReturnType<typeof api.freshStudent>>
let group: any
let plan: any
let course: work.SeededAssignment
let lesson: any
let exercise: work.SeededAssignment

const heading = (text: string) => ({ type: 'heading', attrs: { level: 2 }, content: [{ type: 'text', text }] })
const paragraph = (text: string) => ({ type: 'paragraph', content: [{ type: 'text', text }] })

test.beforeAll(async ({ browser }) => {
  admin = await api.login(ADMIN_EMAIL, ADMIN_PASSWORD)
  const org = await api.getOrg()
  course = await work.seedAssignment(admin, org, {
    courseName: `Specifications ${suffix}`, assignmentTitle: 'Comprehension quiz',
    tasks: [{ title: 'Question', assignment_type: 'QUIZ', contents: work.TaskContents.quiz('a') }],
  })
  exercise = await work.seedAssignment(admin, org, {
    courseName: `Practice ${suffix}`, assignmentTitle: 'Written exercise',
    tasks: [{ title: 'Question', assignment_type: 'SHORT_ANSWER', contents: work.TaskContents.shortAnswer(['right']) }],
  })
  lesson = await api.createDynamicActivity(admin, org, course.chapterId, 'Input conditions', {
    type: 'doc',
    content: [heading('Prepare'), paragraph('Collect the conditions'), heading('Check'), paragraph('Compare the results')],
  })
  await api.req('PUT', `/activities/${lesson.activity_uuid}`, admin, { extra_metadata: { reader_layout: 'sections' } })

  const path = await api.createPath(admin, org, `Training ${suffix}`, [course.courseUuid, exercise.courseUuid])
  const [chapter] = (await api.req<any>('GET', `/courses/${course.courseUuid}/meta`, admin)).chapters
  group = await api.createUsergroup(admin, org, `Class ${suffix}`)
  learner = await api.freshStudent(admin, org, 'journal-learner')
  const manager = await api.freshStudent(admin, org, 'journal-manager')
  await api.addUsersToGroup(admin, group.id, [learner.id])
  await api.req('POST', `/usergroups/${group.id}/managers`, admin, {
    user_id: manager.id, can_manage_members: true, can_view_progress: true, can_post: false,
  })
  plan = await api.req('POST', `/imagepit/study/groups/${group.id}/plans`, admin, {
    path_uuid: path.path_uuid, name: `Schedule ${suffix}`,
    schedule: {
      holidays: [],
      entries: [-1, 0, 1].map((offset) => ({
        date: day(offset), course_uuid: course.courseUuid, chapter_uuid: chapter.chapter_uuid,
        theme: 'Input conditions', sections: [],
      })),
    },
  })
  learnerToken = await api.login(learner.email, learner.password)
  managerToken = await api.login(manager.email, manager.password)
  for (const { courseUuid } of [course, exercise]) await api.enroll(learnerToken, courseUuid)
  for (const [person, path] of [[learner, LEARNER_STATE], [manager, MANAGER_STATE]] as const) {
    // Pages of this browser would otherwise start with the session of the first test.
    const page = await browser.newPage({ storageState: { cookies: [], origins: [] } })
    await uiLogin(page, person.email, person.password)
    await page.context().storageState({ path })
    await page.close()
  }
})

const range = `start=${day(-1)}&end=${day(1)}`
const asOthers = (token: string) =>
  api.req<any[]>('GET', `/imagepit/study/learners/${learner.id}/plans/${plan.id}/days?${range}`, token)
const journalOf = async (token: string) => (await asOthers(token)).find((item) => item.date === TODAY)?.journal ?? null

const dayPanel = (page: Page) => page.getByRole('region').filter({ has: page.locator('#study-day') })
const reflection = (scope: Page | Locator) => scope.getByRole('tab', { name: 'Reflection' })

async function openToday(page: Page): Promise<Locator> {
  await page.goto('/trail?section=plan')
  await expect(page.locator(`[data-day="${TODAY}"]`)).toHaveAttribute('aria-selected', 'true')
  const panel = dayPanel(page)
  await expect(panel.getByRole('button', { name: 'Save draft' })).toBeVisible()
  return panel
}

const lessonUrl = (hash = '') => api.activityPath(course.courseUuid, lesson.activity_uuid) + hash
const reported = (page: Page, finished: boolean) => page.waitForResponse((response) =>
  response.url().endsWith('/imagepit/study/sections') && response.request().postDataJSON()?.finished === finished)

/** Opens the learner from the group's progress, or from the member panel for admins. */
async function openLearner(page: Page, from: 'group' | 'member'): Promise<Locator> {
  await page.goto(from === 'group'
    ? `/groups?group=${group.id}&section=progress`
    : `/dash/users/settings/users?user=${learner.id}&utab=learning`)
  await page.getByRole('button', { name: /^Open the learning record of/ }).click()
  const view = page.getByRole('dialog', { name: /^Learning record of/ })
  await expect(view.locator(`[data-day="${TODAY}"]`)).toHaveAttribute('aria-selected', 'true')
  return view
}

test.describe('the learner', () => {
  test.use({ storageState: LEARNER_STATE })

  test('writes a plan that stays private as a draft', { tag: '@imagepit' }, async ({ page, guard }) => {
    const before = await Promise.all([admin, managerToken].map(asOthers))
    const panel = await openToday(page)
    await expect(panel.getByText('Input conditions').first()).toBeVisible()
    await panel.getByLabel("Today's plan").fill(PLAN)
    await expect(panel.getByText('Not saved')).toBeVisible()

    // Going to another day saves the draft first.
    await panel.getByRole('button', { name: 'Previous day' }).click()
    await expect(page.locator(`[data-day="${day(-1)}"]`)).toHaveAttribute('aria-selected', 'true')
    await panel.getByRole('button', { name: 'Next day' }).click()
    await expect(panel.getByLabel("Today's plan")).toHaveValue(PLAN)
    await expect(panel.getByText('Draft', { exact: true })).toBeVisible()
    await expectNoRawI18nKeys(page, 'plan of the day')

    expect(await Promise.all([admin, managerToken].map(asOthers))).toEqual(before)
    await guard.check()
  })

  test('studies the lesson, the quiz and an exercise', { tag: '@imagepit' }, async ({ page, guard }) => {
    // Ten seconds on screen count as studied, moving on as read.
    const studied = reported(page, false)
    await page.goto(lessonUrl())
    const body = page.locator('.lesson-section-body')
    await expect(body.getByText('Collect the conditions')).toBeVisible()
    expect((await studied).status()).toBe(204)
    const moved = reported(page, true)
    await body.getByRole('link', { name: 'Check' }).click()
    expect((await moved).status()).toBe(204)
    await expect(body.getByText('Compare the results')).toBeVisible()

    await api.completeActivity(learnerToken, lesson.activity_uuid)
    for (const [item, answer] of [
      [course, work.SubmissionData.quiz({ a: true, b: false })], [exercise, work.SubmissionData.shortAnswer('wrong')],
    ] as const) {
      await work.saveTaskSubmission(learnerToken, item.assignmentUuid, item.taskUuids[0], answer)
      await work.submitAssignment(learnerToken, item.assignmentUuid)
    }

    const panel = await openToday(page)
    await reflection(panel).click()
    const results = panel.getByTestId('study-result')
    await expect(results).toHaveCount(4)
    for (const [name, state] of [
      ['Prepare', 'Read'], ['Check', 'Read'], ['Comprehension quiz', 'Passed'], ['Written exercise', 'Not passed'],
    ]) {
      await expect(results.filter({ hasText: name }).getByText(state, { exact: true })).toBeVisible()
    }
    await expect(results.filter({ hasText: 'Written exercise' }).getByText('Not planned')).toBeVisible()
    await expect(page.locator(`[data-day="${TODAY}"] [data-mark="studied"]`)).toBeVisible()
    await expect(page.locator(`[data-day="${TODAY}"] [data-mark="reflected"]`)).toHaveCount(0)
    await guard.check()
  })

  test('shares the day with a reflection', { tag: '@imagepit' }, async ({ page, guard }) => {
    const panel = await openToday(page)
    await reflection(panel).click()
    await expect(panel.getByText(PLAN)).toBeVisible()
    await panel.getByLabel('What I learned').fill(LEARNED)
    await panel.getByLabel('Aim for tomorrow').fill('Test the limits')
    await panel.getByLabel('I would like to talk to my manager').check()
    expect(await journalOf(managerToken)).toBeNull()

    await panel.getByRole('button', { name: 'Save and share' }).click()
    await expect(panel.getByText('Shared', { exact: true })).toBeVisible()
    await expect(page.locator(`[data-day="${TODAY}"] [data-mark="reflected"]`)).toBeVisible()
    await expectNoRawI18nKeys(page, 'reflection')

    // The next study day starts from the aim.
    await panel.getByRole('button', { name: 'Next day' }).click()
    await expect(panel.getByText('Test the limits')).toBeVisible()
    await reflection(panel).click()
    await expect(panel.getByText('You can write a reflection once this day has come.')).toBeVisible()
    await guard.check()
  })
})

test.describe('the manager of the group', () => {
  test.use({ storageState: MANAGER_STATE })

  test('reads what was shared and comments on it', { tag: '@imagepit' }, async ({ page, guard }) => {
    const view = await openLearner(page, 'group')
    await expect(view.getByText(PLAN)).toBeVisible()
    await reflection(view).click()
    await expect(view.getByText(LEARNED)).toBeVisible()
    await expect(view.getByText('I would like to talk to my manager')).toBeVisible()
    await expect(view.getByTestId('study-result')).toHaveCount(4)
    // Nothing of the learner's can be changed from here.
    await expect(view.getByRole('button', { name: 'Save draft' })).toHaveCount(0)
    await view.getByLabel('Write a comment').fill(COMMENT)
    await view.getByRole('button', { name: 'Comment', exact: true }).click()
    await expect(view.getByRole('listitem').filter({ hasText: COMMENT })).toBeVisible()
    await expect(view.getByLabel('Write a comment')).toHaveValue('')
    await expectNoRawI18nKeys(page, 'learning record')

    await view.getByRole('link', { name: 'Change the schedule' }).click()
    await expect(page).toHaveURL(new RegExp(`/groups\\?group=${group.id}&section=study-plan`))
    await expect(page.getByRole('tab', { name: 'Study schedule' })).toHaveAttribute('aria-selected', 'true')
    await guard.check()
  })
})

test.describe('the administrator', () => {
  test.use({ storageState: ADMIN_STATE })

  test('reads the same comment from the member panel', { tag: '@imagepit' }, async ({ page, guard }) => {
    const view = await openLearner(page, 'member')
    await reflection(view).click()
    await expect(view.getByText(LEARNED)).toBeVisible()
    await expect(view.getByText(COMMENT)).toBeVisible()
    await expect(view.getByRole('button', { name: 'Delete comment' })).toHaveCount(0)
    await guard.check()
  })
})

test.describe('the learner, afterwards', () => {
  test.use({ storageState: LEARNER_STATE })

  test('rewrites the day without showing it, until it is shared again', { tag: '@imagepit' }, async ({ page, guard }) => {
    const panel = await openToday(page)
    await reflection(panel).click()
    await expect(panel.getByText(COMMENT)).toBeVisible()
    await panel.getByLabel('What I learned').fill(REWRITTEN)
    await panel.getByRole('button', { name: 'Save draft' }).click()
    await expect(panel.getByText('Changed since shared')).toBeVisible()
    for (const token of [managerToken, admin]) expect((await journalOf(token)).shared.learned).toBe(LEARNED)

    await panel.getByRole('button', { name: 'Save and share' }).click()
    await expect(panel.getByText('Shared', { exact: true })).toBeVisible()
    for (const token of [managerToken, admin]) expect((await journalOf(token)).shared.learned).toBe(REWRITTEN)
    await guard.check()
  })

  test('keeps the text when another screen saved first', { tag: '@imagepit' }, async ({ page, context, guard }) => {
    const other = await context.newPage()
    const [first, second] = [await openToday(page), await openToday(other)]
    await reflection(first).click()
    await reflection(second).click()
    await second.getByLabel('What I noticed').fill('Typed on the second screen')
    await first.getByLabel('What I noticed').fill('Typed on the first screen')
    await first.getByRole('button', { name: 'Save draft' }).click()
    await expect(first.getByText('Changed since shared')).toBeVisible()

    await second.getByRole('button', { name: 'Save draft' }).click()
    await expect(second.getByRole('alert')).toContainText('updated on another screen')
    await expect(second.getByLabel('What I noticed')).toHaveValue('Typed on the second screen')
    // Neither another day nor another tab takes the text away.
    await second.getByRole('button', { name: 'Previous day' }).click()
    await expect(second.getByRole('alert')).toBeVisible()
    await other.getByRole('tab', { name: 'Progress' }).click()
    await expect(second.getByLabel('What I noticed')).toHaveValue('Typed on the second screen')

    await second.getByRole('button', { name: 'Show what is saved' }).click()
    await expect(second.getByLabel('What I noticed')).toHaveValue('Typed on the first screen')
    await expect(second.getByRole('alert')).toHaveCount(0)
    await other.close()
    await guard.check()
  })

  test('takes the day back', { tag: '@imagepit' }, async ({ page, browser, guard }) => {
    const panel = await openToday(page)
    await reflection(panel).click()
    await panel.getByRole('button', { name: 'Stop sharing' }).click()
    await expect(panel.getByText('Draft', { exact: true })).toBeVisible()
    await expect(panel.getByText(COMMENT)).toBeVisible()
    for (const token of [managerToken, admin]) {
      const text = JSON.stringify(await asOthers(token))
      expect(text).not.toContain(REWRITTEN)
      expect(text).not.toContain(COMMENT)
    }
    const manager = await newPage(browser, MANAGER_STATE)
    const view = await openLearner(manager, 'group')
    await expect(view.getByText('Nothing has been shared for this day.')).toBeVisible()
    await expect(view.getByText(COMMENT)).toHaveCount(0)
    await manager.context().close()
    await guard.check()
  })

  test('saves what was typed when a link leads away', { tag: '@imagepit' }, async ({ page, guard }) => {
    const panel = await openToday(page)
    await panel.getByLabel("Today's plan").fill('Typed right before leaving')
    const saved = page.waitForResponse((response) => response.url().endsWith('/journal'))
    await reflection(panel).click()
    await panel.getByRole('link', { name: 'Check', exact: true }).click()
    expect((await saved).status()).toBe(200)
    await expect(page.locator('.lesson-section-body')).toBeVisible()
    await expect((await openToday(page)).getByLabel("Today's plan")).toHaveValue('Typed right before leaving')
    await guard.check()
  })

  test('can finish a lesson while nothing is recorded', { tag: '@imagepit' }, async ({ page }) => {
    await api.req('DELETE', `/trail/remove_activity/${lesson.activity_uuid}`, learnerToken)
    await page.route('**/imagepit/study/**', (route) => route.abort())
    await page.goto(lessonUrl())
    const body = page.locator('.lesson-section-body')
    await body.getByRole('link', { name: 'Check' }).click()
    await expect(body.getByText('Compare the results')).toBeVisible()
    await page.getByRole('checkbox', { name: /mark as complete/i }).first().click()
    await expect.poll(async () => {
      const run = await api.getRun(learnerToken, course.courseUuid)
      return run.steps.some((step: any) => step.activity_id === lesson.id && step.complete)
    }).toBe(true)
  })

  test('uses the plan on a phone', { tag: '@imagepit' }, async ({ page, guard }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    const panel = await openToday(page)
    for (const name of ["Today's plan", 'Reflection']) {
      await panel.getByRole('tab', { name }).click()
      expect(await horizontalOverflow(page)).toBeLessThanOrEqual(0)
    }
    await guard.check()
  })
})

async function newPage(browser: Browser, storageState: string): Promise<Page> {
  return (await browser.newContext({ storageState })).newPage()
}
