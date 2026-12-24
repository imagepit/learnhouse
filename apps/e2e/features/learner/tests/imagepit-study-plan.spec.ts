/**
 * IMAGEPIT: a manager schedules a learning path for a group, and the learners
 * of the group follow it on the "Study plan" tab of their dashboard.
 *
 * The tests build on each other: the first one creates the plan through the
 * dashboard, the others read it as a learner.
 */
import { join } from 'node:path'
import type { Browser, Page } from '@playwright/test'
import { test, expect } from '../fixtures'
import { expectNoRawI18nKeys } from '../../../core/guard'
import { uiLogin } from '../../../core/auth'
import { ADMIN_EMAIL, ADMIN_PASSWORD, uniqueSuffix } from '../../../core/instance'
import { ADMIN_STATE, AUTH_DIR, STUDENT_STATE } from '../../../core/sharedAuth'
import * as api from '../api'

test.describe.configure({ mode: 'serial' })

const LEARNER_STATE = join(AUTH_DIR, 'imagepit-study-plan.json')
const COURSES = ['Git', 'Java', 'Spring Boot', 'Review']
const CHAPTERS = 10

// The training day in Japan, whatever the time zone of this machine.
const TODAY = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Tokyo' }).format(new Date())
const day = (offset: number) => new Date(Date.parse(TODAY) + offset * 86_400_000).toISOString().slice(0, 10)
const DAY_OFF = day(5)
// 40 chapters from two days ago on, one a day, around one day off.
const STUDY_DAYS = Array.from({ length: 41 }, (_, index) => day(index - 2)).filter((date) => date !== DAY_OFF)

const suffix = uniqueSuffix()
const courseName = (index: number) => `${COURSES[index]} ${suffix}`
const chapterName = (course: number, chapter: number) => `${COURSES[course]} chapter ${chapter}`

let admin: string
let courses: any[]
let group: any
let path: any

const heading = (text: string) => ({ type: 'heading', attrs: { level: 2 }, content: [{ type: 'text', text }] })
const paragraph = (text: string) => ({ type: 'paragraph', content: [{ type: 'text', text }] })

async function createLesson(org: api.Org, chapterId: number, name: string) {
  const content = {
    type: 'doc',
    content: [
      heading('Prepare'), paragraph(`Prepare for ${name}`),
      heading('Check'), paragraph(`Check the result of ${name}`),
    ],
  }
  const lesson = await api.createDynamicActivity(admin, org, chapterId, name, content)
  await api.req('PUT', `/activities/${lesson.activity_uuid}`, admin, { extra_metadata: { reader_layout: 'sections' } })
}

test.beforeAll(async ({ browser }) => {
  admin = await api.login(ADMIN_EMAIL, ADMIN_PASSWORD)
  const org = await api.getOrg()
  courses = await Promise.all(COURSES.map(async (_, index) => {
    const course = await api.createCourse(admin, org, { name: courseName(index) })
    for (let number = 1; number <= CHAPTERS; number++) {
      const chapter = await api.createChapter(admin, org, course.id, chapterName(index, number))
      if (index === 0 && number === 3) {
        // Today's chapter: two lessons with the same headings.
        await createLesson(org, chapter.id, 'Lesson 3-A')
        await createLesson(org, chapter.id, 'Lesson 3-B')
      }
      // The chapter that moves to another day.
      if (index === 0 && number === 4) await createLesson(org, chapter.id, 'Lesson 4')
    }
    return course
  }))
  path = await api.createPath(admin, org, `Training ${suffix}`, courses.map((course) => course.course_uuid))
  group = await api.createUsergroup(admin, org, `Class ${suffix}`)
  const learner = await api.freshStudent(admin, org, 'study-plan')
  await api.addUsersToGroup(admin, group.id, [learner.id])
  // Pages of this browser would otherwise start with the session of the first test.
  const page = await browser.newPage({ storageState: { cookies: [], origins: [] } })
  await uiLogin(page, learner.email, learner.password)
  await page.context().storageState({ path: LEARNER_STATE })
  await page.close()
})

const cell = (page: Page, date: string) => page.locator(`[data-day="${date}"]`)
const dayPanel = (page: Page) => page.getByRole('region').filter({ has: page.locator('#study-day') })

/** Select a day, moving the calendar to its month first. */
async function openDay(page: Page, date: string) {
  for (let month = 0; month < 3 && !(await cell(page, date).isVisible()); month++) {
    await page.getByRole('button', { name: 'Next month' }).click()
    await expect(page.getByRole('grid')).toBeVisible()
  }
  await cell(page, date).click()
  await expect(cell(page, date)).toHaveAttribute('aria-selected', 'true')
}

async function openPlan(page: Page) {
  await page.goto('/trail')
  await page.getByRole('tab', { name: 'Study plan' }).click()
  await expect(page).toHaveURL(/section=plan/)
  await expect(cell(page, TODAY)).toBeVisible()
}

async function readPlan(): Promise<{ dates: string[]; chapters: string[] }> {
  const [summary] = await api.req<any[]>('GET', `/imagepit/study/groups/${group.id}/plans`, admin)
  const parts = await Promise.all([-2, 40].map((from) =>
    api.req<any>('GET', `/imagepit/study/plans/${summary.id}?start=${day(from)}&end=${day(from + 41)}`, admin)))
  const days = parts.flatMap((part) => part.days)
  return {
    dates: days.map((item) => item.date),
    chapters: days.flatMap((item) => item.entries.map((entry: any) => entry.chapter_name)),
  }
}

test.describe('as a manager', () => {
  test.use({ storageState: ADMIN_STATE })

  test('schedules four courses over 40 days and moves one of them', { tag: '@imagepit' }, async ({ page, guard }) => {
    await page.goto(`/dash/users/settings/usergroups?group=${group.id}`)
    await page.getByRole('tab', { name: 'Study schedule' }).click()
    await expect(page.getByText('There is no study schedule yet.')).toBeVisible()
    await page.getByRole('button', { name: 'Create a schedule' }).click()

    await page.getByLabel('Learning path').selectOption({ label: path.name })
    await expect(page.getByLabel('Schedule name')).toHaveValue(path.name)
    await page.getByLabel('Start date').fill(day(-2))
    for (const name of ['Sat', 'Sun']) await page.getByRole('button', { name, exact: true }).click()
    await page.getByLabel('Date of the day off').fill(DAY_OFF)
    await page.getByLabel('Name of the day off').fill('School holiday')
    await page.getByRole('button', { name: 'Add a day off' }).click()
    await page.getByRole('button', { name: 'Create a draft' }).click()

    const rows = page.getByTestId('study-row')
    await expect(rows).toHaveCount(COURSES.length * CHAPTERS)
    await expect(rows.first().getByLabel('Study date')).toHaveValue(day(-2))
    await expect(rows.last().getByLabel('Study date')).toHaveValue(day(38))
    await expectNoRawI18nKeys(page, 'new study schedule')

    // Today covers the same heading of two lessons.
    const today = rows.nth(2)
    await expect(today.getByLabel('Study date')).toHaveValue(TODAY)
    await today.getByLabel('Theme').fill('Check your work')
    await today.getByRole('button', { name: 'Whole chapter' }).click()
    const sections = page.getByRole('dialog').getByRole('checkbox', { name: 'Check' })
    await expect(sections).toHaveCount(2)
    await sections.first().check()
    await sections.last().check()
    await page.getByRole('button', { name: 'Choose', exact: true }).click()
    await expect(today.getByRole('button', { name: '2 sections' })).toBeVisible()
    await page.getByRole('button', { name: 'Save', exact: true }).click()

    await expect(page.getByRole('button', { name: 'Edit', exact: true })).toBeVisible()
    // It has started, so it can no longer be deleted.
    await expect(page.getByRole('button', { name: 'Delete', exact: true })).toHaveCount(0)
    const chapters = COURSES.flatMap((_, course) =>
      Array.from({ length: CHAPTERS }, (_, index) => chapterName(course, index + 1)))
    expect(await readPlan()).toEqual({ dates: STUDY_DAYS, chapters })

    // Tomorrow's chapter moves behind the last day. Past days are not editable.
    await page.getByRole('button', { name: 'Edit', exact: true }).click()
    await expect(page.getByText('Schedule up to today (3 days)')).toBeVisible()
    await expect(rows).toHaveCount(37)
    await expect(rows.first().getByLabel('Study date')).toHaveValue(day(1))
    await rows.first().getByLabel('Study date').fill(day(39))
    await rows.first().getByLabel('Study date').blur()
    await expect(rows.first().getByLabel('Study date')).toHaveValue(day(2))
    await expect(rows.last().getByLabel('Study date')).toHaveValue(day(39))
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(page.getByRole('button', { name: 'Edit', exact: true })).toBeVisible()
    await expectNoRawI18nKeys(page, 'study schedules')

    const [moved] = chapters.splice(3, 1)
    expect(await readPlan()).toEqual({
      dates: [...STUDY_DAYS.filter((date) => date !== day(1)), day(39)],
      chapters: [...chapters, moved],
    })
    await guard.check()
  })
})

test.describe('as a learner of the group', () => {
  test.use({ storageState: LEARNER_STATE })

  test('follows the plan day by day', { tag: '@imagepit' }, async ({ page, guard }) => {
    await openPlan(page)
    const panel = dayPanel(page)
    await expect(cell(page, TODAY)).toHaveAttribute('aria-current', 'date')
    await expect(panel.getByText('In progress')).toBeVisible()
    await expect(panel.getByText(courseName(0))).toBeVisible()
    await expect(panel.getByText(`Chapter 3: ${chapterName(0, 3)}`)).toBeVisible()
    await expect(panel.getByText('Check your work')).toBeVisible()
    await expect(page.getByTestId('study-band').filter({ hasText: courseName(0) }).first()).toBeVisible()
    await expectNoRawI18nKeys(page, 'study plan')

    await page.getByRole('button', { name: 'Previous day' }).click()
    await expect(panel.getByText('Done')).toBeVisible()
    // Past days open on the reflection.
    await panel.getByRole('tab', { name: "Today's plan" }).click()
    await expect(panel.getByText(`Chapter 2: ${chapterName(0, 2)}`)).toBeVisible()

    // Tomorrow was moved away; the day after is next. The arrow keys move too.
    await openDay(page, TODAY)
    await cell(page, TODAY).press('ArrowRight')
    await expect(cell(page, day(1))).toBeFocused()
    await expect(panel.getByText('Nothing is planned for this day.')).toBeVisible()
    await cell(page, day(1)).press('ArrowRight')
    await expect(panel.getByText('Planned')).toBeVisible()
    await expect(panel.getByText(`Chapter 5: ${chapterName(0, 5)}`)).toBeVisible()
    await openDay(page, DAY_OFF)
    await expect(panel.getByText('School holiday')).toBeVisible()
    await openDay(page, day(39))
    await expect(panel.getByText(courseName(0))).toBeVisible()
    await expect(panel.getByText(`Chapter 4: ${chapterName(0, 4)}`)).toBeVisible()
    await expect(panel.getByRole('link', { name: 'Prepare', exact: true })).toBeVisible()
    await expect(panel.getByRole('link', { name: 'Check', exact: true })).toBeVisible()
    await guard.check()
  })

  test('opens a section in the lesson it was planned from', { tag: '@imagepit' }, async ({ page, guard }) => {
    for (const [index, lesson] of ['Lesson 3-A', 'Lesson 3-B'].entries()) {
      await openPlan(page)
      const links = dayPanel(page).getByRole('link', { name: 'Check', exact: true })
      await expect(links).toHaveCount(2)
      await links.nth(index).click()
      const body = page.locator('.lesson-section-body')
      await expect(body.getByText(`Check the result of ${lesson}`)).toBeVisible()
      await expect(body.getByText(`Prepare for ${lesson}`)).toHaveCount(0)
    }
    await guard.check()
  })

  test('sees the same day in progress in every time zone', { tag: '@imagepit' }, async ({ browser }) => {
    for (const timezoneId of ['UTC', 'Pacific/Honolulu', 'Pacific/Kiritimati']) {
      const page = await newLearnerPage(browser, timezoneId)
      await openPlan(page)
      await expect(page.locator('[data-day][aria-current="date"]')).toHaveCount(1)
      await expect(cell(page, TODAY)).toHaveAttribute('aria-current', 'date')
      await expect(cell(page, TODAY)).toHaveText(new RegExp(`^${Number(TODAY.slice(8))}`))
      await expect(dayPanel(page).getByText('In progress')).toBeVisible()
      await page.context().close()
    }
  })

  test('keeps the names of a course deleted after it was planned', { tag: '@imagepit' }, async ({ page, guard }) => {
    await api.req('DELETE', `/courses/${courses[0].course_uuid}`, admin)
    await openPlan(page)
    const panel = dayPanel(page)
    await expect(panel.getByText(courseName(0))).toBeVisible()
    await expect(panel.getByText(chapterName(0, 3))).toBeVisible()
    await expect(panel.getByText('Check your work')).toBeVisible()
    await expect(panel.getByText('Material not found').first()).toBeVisible()
    await expect(panel.getByRole('link')).toHaveCount(0)
    await guard.check()
  })
})

test.describe('as a learner without a plan', () => {
  test.use({ storageState: STUDENT_STATE })

  test('sees the dashboard without tabs', { tag: '@imagepit' }, async ({ page, guard }) => {
    const plans = page.waitForResponse((response) => response.url().includes('/imagepit/study/plans'))
    await page.goto('/trail')
    expect(await (await plans).json()).toEqual([])
    await expect(page.locator('main').getByRole('heading').first()).toBeVisible()
    await expect(page.getByRole('tab', { name: 'Study plan' })).toHaveCount(0)
    await guard.check()
  })
})

async function newLearnerPage(browser: Browser, timezoneId: string): Promise<Page> {
  const context = await browser.newContext({ storageState: LEARNER_STATE, timezoneId })
  return context.newPage()
}
