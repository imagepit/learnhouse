import { enableLearningOps } from '../../../core/learningOps'
import { expect, test } from '../../../core/fixtures'
import { ADMIN_STATE, STUDENT_STATE, sharedStudent } from '../../../core/sharedAuth'
import { ADMIN_EMAIL, ADMIN_PASSWORD } from '../../../core/instance'
import { uiLogin } from '../../../core/auth'
import { req } from '../../../core/client'
import {
  completeActivity, coursePath, createChapter, createCourse, createDynamicActivity, enroll, getRun, seedShortCourse,
} from '../../learner/api'
import { shortDoc } from '../../learner/content'
import { getOrg, getUserGrade, getUserSubmission, login, retryMe, saveTaskSubmission, submitAssignment, TaskContents } from '../api'

test.use({ storageState: ADMIN_STATE, trace: 'off', video: 'off' })

test('a background enrollment lock replaces the teacher draft with saved requirements', {
  tag: '@imagepit',
}, async ({ page }) => {
  const admin = await login(ADMIN_EMAIL, ADMIN_PASSWORD)
  const course = await createCourse(admin, await getOrg())
  let locked = false
  await page.route('**/courses/*/gradebook/completion', route => route.fulfill({ json: {
    chapters: [],
    assignments: ['Saved', 'Draft'].map(title => ({
      title, assignment_uuid: title, chapter_id: null,
    })),
    locked, required_assignment_uuids: ['Saved'], eligible_assignment_uuids: ['Saved', 'Draft'],
  } }))
  await page.goto('/dash/courses/course/' + course.course_uuid.replace(/^course_/, '') + '/gradebook')
  const draft = page.getByRole('checkbox', { name: 'Draft', exact: true })
  await draft.check()
  locked = true
  // Trigger SWR revalidation without remounting the form or submitting the draft.
  await expect(async () => {
    await page.evaluate(() => window.dispatchEvent(new Event('online')))
    await expect(draft).toBeDisabled({ timeout: 1000 })
  }).toPass({ timeout: 12000 })
  await expect(draft).not.toBeChecked()
  await expect(page.getByRole('checkbox', { name: 'Saved', exact: true })).toBeChecked()
})

test('a pending gradebook refresh is delivered once the frame is ready', { tag: '@imagepit' }, async ({ page }) => {
  const admin = await login(ADMIN_EMAIL, ADMIN_PASSWORD)
  const course = await createCourse(admin, await getOrg())
  await page.route('**/courses/*/gradebook/completion', route => route.fulfill({ json: {
    chapters: [],
    assignments: [{ title: 'Quiz', assignment_uuid: 'quiz', chapter_id: null }],
    locked: false,
    eligible_assignment_uuids: ['quiz'],
    required_assignment_uuids: route.request().method() === 'PUT' ? ['quiz'] : [],
  } }))
  await enableLearningOps(page)
  await page.route('**/learning-ops/courses/**', route => route.fulfill({
    contentType: 'text/html',
    body: `<output>0</output><script>
      const output = document.querySelector('output')
      addEventListener('message', ({origin, source, data}) => {
        if (origin === location.origin && source === parent && data?.source === 'learnhouse' && data.type === 'refresh') {
          output.textContent = String(Number(output.textContent) + 1)
        }
      })
    </script>`,
  }))
  await page.goto('/dash/courses/course/' + course.course_uuid.replace(/^course_/, '') + '/gradebook')
  const output = page.frameLocator('iframe[title="Gradebook"]').locator('output')
  await expect(output).toHaveText('0')
  await page.getByRole('checkbox', { name: 'Quiz', exact: true }).check()
  await page.getByRole('button', { name: 'Save completion requirements' }).click()
  await expect(page.getByText('Completion requirements saved.')).toBeVisible()
  await expect(output).toHaveText('0')
  await output.evaluate(() => parent.postMessage({ source: 'learning-ops', type: 'ready' }, location.origin))
  await expect(output).toHaveText('1')
})

test.describe('learner completion status', () => {
  test.use({ storageState: STUDENT_STATE })
  const trailUrl = '**/trail/org/*/trail'

  test('the learner can reload a failed trail with cached courses', { tag: '@imagepit' }, async ({ page }) => {
    const admin = await login(ADMIN_EMAIL, ADMIN_PASSWORD)
    const { course } = await seedShortCourse(admin, await getOrg(), { name: 'Cached course' })
    let failed = false
    await page.route(trailUrl, route => failed
      ? route.fulfill({ status: 503, json: { detail: 'Unavailable' } })
      : route.fulfill({ json: { runs: [{ course, steps: [], course_total_steps: 2 }] } }))
    await page.goto('/trail')
    await expect(page.getByText('Cached course', { exact: true }).first()).toBeVisible()
    failed = true
    const failure = page.waitForResponse(response => response.url().endsWith('/trail') && response.status() === 503)
    await page.evaluate(() => window.dispatchEvent(new Event('visibilitychange')))
    await failure
    const reload = page.getByRole('button', { name: 'Reload completion status' })
    await expect(reload).toBeVisible({ timeout: 16000 })
    await expect(page.getByText('Cached course', { exact: true }).first()).toBeVisible()
    failed = false
    await reload.click()
    await expect(reload).toHaveCount(0)
    await expect(page.getByText('Cached course', { exact: true }).first()).toBeVisible()
  })

  test('paused and cancelled courses have no in-progress label', { tag: '@imagepit' }, async ({ page }) => {
    const admin = await login(ADMIN_EMAIL, ADMIN_PASSWORD)
    const { course } = await seedShortCourse(admin, await getOrg())
    let reason = 'paused'
    await page.route(trailUrl, route => route.fulfill({ json: { runs: [{
      course, steps: [], completion: { completed: false, reasons: [reason, 'incomplete'] },
    }] } }))
    for (const label of ['Paused', 'Cancelled']) {
      reason = label.toLowerCase()
      for (const path of [coursePath(course.course_uuid), coursePath(course.course_uuid) + '/activity/end']) {
        await page.goto(path)
        await expect(page.getByRole('heading', { name: label, exact: true }).first()).toBeVisible()
        await expect(page.getByText('In progress', { exact: true })).toHaveCount(0)
        await expect(page.getByText('Lessons remaining', { exact: true })).toBeVisible()
      }
    }
  })

  test('certificate hints require a confirmed legacy enrollment', { tag: '@imagepit' }, async ({ page }) => {
    const admin = await login(ADMIN_EMAIL, ADMIN_PASSWORD)
    const { course } = await seedShortCourse(admin, await getOrg())
    let enrolled = true
    await page.route('**/certifications/course/*?org_id=*', route => route.fulfill({ json: [{ id: 1 }] }))
    await page.route(trailUrl, route => route.fulfill({ json: {
      runs: enrolled ? [{ course, steps: [], completion: null }] : [],
    } }))
    await page.goto(coursePath(course.course_uuid))
    const hint = page.getByText('Finish every activity to earn a certificate.', { exact: true })
    await expect(hint).toBeVisible()
    enrolled = false
    await page.reload()
    await expect(page.getByRole('button', { name: 'Start Course' }).first()).toBeVisible()
    await expect(hint).toHaveCount(0)
  })
})

test('required work gates completion at 26 of 26 across grading, retry and a new session', {
  tag: '@imagepit',
}, async ({ page: teacher, browser }) => {
  test.setTimeout(180_000)
  const admin = await login(ADMIN_EMAIL, ADMIN_PASSWORD)
  const student = sharedStudent()
  const token = await login(student.email, student.password)
  const org = await getOrg()
  const course = await createCourse(admin, org, { name: 'Required exercises' })
  const uuid = course.course_uuid
  const chapter = await createChapter(admin, org, course.id)
  const overview = coursePath(uuid)
  const end = overview + '/activity/end'
  const gradebook = '/dash/courses/course/' + uuid.replace(/^course_/, '') + '/gradebook'
  const lessons = []
  for (let i = 1; i <= 24; i++) {
    lessons.push(await createDynamicActivity(admin, org, chapter.id, 'Lesson ' + i, shortDoc('Lesson ' + i)))
  }

  async function exercise(title: string, automatic: boolean) {
    const activity = await req('POST', `/activities/?coursechapter_id=${chapter.id}&org_id=${org.id}`, admin, {
      name: title, activity_type: 'TYPE_ASSIGNMENT', activity_sub_type: 'SUBTYPE_ASSIGNMENT_ANY',
      chapter_id: chapter.id, published: true,
    })
    const assignment = await req('POST', '/assignments/', admin, {
      title, description: title, published: true, grading_type: 'NUMERIC', due_date: '2099-12-31',
      org_id: org.id, course_id: course.id, chapter_id: chapter.id, activity_id: activity.id,
      auto_grading: automatic, allow_retries: true, max_retries: 3,
    })
    const id = assignment.assignment_uuid
    const task = await req('POST', `/assignments/${id}/tasks`, admin, {
      title, description: title, hint: '', assignment_type: 'SHORT_ANSWER', max_grade_value: 100,
      contents: TaskContents.shortAnswer(['expected']),
    })
    await req('PUT', `/assignments/${id}`, admin, { published: true })
    return {
      id,
      async answer(answer: string) {
        await saveTaskSubmission(token, id, task.assignment_task_uuid, { answer })
        await submitAssignment(token, id)
      },
      grade: () => req('POST', `/assignments/${id}/submissions/${student.id}/grade`, admin, {}),
    }
  }

  const first = await exercise('Automatic exercise', true)
  const last = await exercise('Instructor exercise', false)
  await enableLearningOps(teacher)
  await teacher.route('**/learning-ops/courses/**', route => route.fulfill({
    contentType: 'text/html',
    body: `<output>Loaded</output><script>
      addEventListener('message', ({origin, source, data}) => {
        if (origin === location.origin && source === parent && data?.source === 'learnhouse' && data.type === 'refresh') {
          document.querySelector('output').textContent = 'Refreshed'
        }
      })
      parent.postMessage({ source: 'learning-ops', type: 'ready' }, location.origin)
    </script>`,
  }))
  await teacher.goto(gradebook)
  const grades = teacher.locator('iframe[title="Gradebook"]')
  await expect(grades.contentFrame().locator('output')).toHaveText('Loaded')
  const choice = teacher.getByRole('checkbox', { name: /Instructor exercise/ })
  await teacher.getByRole('checkbox', { name: /Automatic exercise/ }).check()
  await choice.check()
  await teacher.getByRole('button', { name: 'Save completion requirements' }).click()
  await expect(teacher.getByText('Completion requirements saved.')).toBeVisible()
  await expect(grades.contentFrame().locator('output')).toHaveText('Refreshed')
  await enroll(token, uuid)
  // Different activities can finish in parallel in separate browser tabs.
  await Promise.all(lessons.slice(0, 2).map(lesson => completeActivity(token, lesson.activity_uuid)))
  for (const lesson of lessons.slice(2)) await completeActivity(token, lesson.activity_uuid)
  await first.answer('expected')
  await last.answer('wrong')

  async function checkInbox(expected: number) {
    const result = await req('GET', `/notifications?org_id=${org.id}&type=imagepit_course_completed`, token)
    const notices = result.items.filter((item: { data: { course_uuid: string } }) => item.data.course_uuid === uuid)
    expect(notices).toHaveLength(expected)
  }

  async function checkRun(reason?: string) {
    const run = await getRun(token, uuid)
    expect(run.status).toBe(reason ? 'STATUS_IN_PROGRESS' : 'STATUS_COMPLETED')
    expect(run.completion).toEqual({ completed: !reason, reasons: reason ? [reason] : [] })
    expect(run.steps.filter((s: { complete: boolean }) => s.complete)).toHaveLength(26)
  }
  await checkRun('pending')
  await teacher.reload()
  await expect(choice).toBeDisabled()
  await expect(grades).toHaveAttribute('src', `/learning-ops/courses/${uuid}/gradebook?embed=1&lang=en-US`)
  await expect(grades.contentFrame().locator('output')).toHaveText('Loaded')
  expect((await getUserSubmission(last.id, student.id, admin)).submission_status).toBe('SUBMITTED')

  const context = await browser.newContext({ storageState: STUDENT_STATE })
  try {
    const page = await context.newPage()
    for (const path of [overview, end]) {
      await page.goto(path)
      await expect(page.getByText('Awaiting grading', { exact: true }).first()).toBeVisible()
      await expect(page.getByText('Course completed', { exact: true })).toHaveCount(0)
      const pending = page.getByRole('region', { name: 'Assignment grading' })
      await expect(pending.getByRole('link', { name: 'Instructor exercise' })).toBeVisible()
      await expect(pending.getByRole('link')).toHaveCount(1)
    }
    await last.grade()
    await checkRun('failed')
    await page.getByRole('button', { name: 'Reload completion status' }).click()
    await expect(page.getByText('Retry required', { exact: true })).toBeVisible()
    await expect(page.getByRole('region', { name: 'Assignment grading' })).toHaveCount(0)
    await teacher.reload()
    await expect(choice).toBeChecked()
    await expect(choice).toBeDisabled()
    expect(await getUserGrade(last.id, student.id, admin)).toMatchObject({ grade: 0, max_grade: 100 })
    await checkInbox(0)
    await retryMe(token, last.id)
    await page.reload()
    await expect(page.getByText('Retry in progress', { exact: true })).toBeVisible()
    await last.answer('expected')
    await checkRun('pending')
    await last.grade()
    await checkRun()
    await checkInbox(1)
    await teacher.reload()
    await expect(choice).toBeChecked()
    await expect(choice).toBeDisabled()
    for (const item of [first, last]) {
      expect(await getUserGrade(item.id, student.id, admin)).toMatchObject({ grade: 100, max_grade: 100 })
    }
  } finally {
    await context.close()
  }

  const fresh = await browser.newContext({ storageState: undefined })
  try {
    const page = await fresh.newPage()
    await uiLogin(page, student.email, student.password)
    await page.goto(end)
    await expect(page.getByText('Completed', { exact: true }).first()).toBeVisible()
    await expect(page.getByText('Retry required', { exact: true })).toHaveCount(0)
    await checkInbox(1)
  } finally {
    await fresh.close()
  }
})
