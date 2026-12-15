import { expect, test } from '../../../core/fixtures'
import { STUDENT_STATE, sharedStudent } from '../../../core/sharedAuth'
import { ADMIN_EMAIL, ADMIN_PASSWORD } from '../../../core/instance'
import { req } from '../../../core/client'
import { activityPath, completeActivity, coursePath, createChapter, createCourse, createDynamicActivity, enroll } from '../../learner/api'
import { shortDoc } from '../../learner/content'
import { getOrg, login, retryMe, saveTaskSubmission, submitAssignment, TaskContents } from '../api'

test.use({ storageState: STUDENT_STATE, trace: 'off', video: 'off' })

async function setupGradingCourse() {
  const admin = await login(ADMIN_EMAIL, ADMIN_PASSWORD)
  const student = sharedStudent()
  const learner = await login(student.email, student.password)
  const org = await getOrg()
  const course = await createCourse(admin, org, { name: 'Assignment progress' })
  const chapter = await createChapter(admin, org, course.id)
  const overview = coursePath(course.course_uuid)
  const end = overview + '/activity/end'
  await enroll(learner, course.course_uuid)

  async function submitExercise(chapterId: number, title: string, autoGrading = false) {
    const activity = await req('POST', `/activities/?coursechapter_id=${chapterId}&org_id=${org.id}`, admin, {
      name: title, activity_type: 'TYPE_ASSIGNMENT', activity_sub_type: 'SUBTYPE_ASSIGNMENT_ANY',
      chapter_id: chapterId, published: true,
    })
    const assignment = await req('POST', '/assignments/', admin, {
      title, description: title, published: true, grading_type: 'NUMERIC', due_date: '2099-12-31',
      org_id: org.id, course_id: course.id, chapter_id: chapterId, activity_id: activity.id,
      auto_grading: autoGrading, allow_retries: true,
    })
    const uuid = assignment.assignment_uuid
    const task = await req('POST', `/assignments/${uuid}/tasks`, admin, {
      title, description: title, hint: '', assignment_type: 'SHORT_ANSWER', max_grade_value: 100,
      contents: TaskContents.shortAnswer(['expected']),
    })
    await req('PUT', `/assignments/${uuid}`, admin, { published: true })
    await saveTaskSubmission(learner, uuid, task.assignment_task_uuid, { answer: 'other' })
    await submitAssignment(learner, uuid)
    return { title, href: activityPath(course.course_uuid, activity.activity_uuid), uuid, activityUuid: activity.activity_uuid }
  }

  return { admin, student, learner, org, course, chapter, overview, end, submitExercise }
}

test('completion and overview show the same pending work through grading, errors and retry', { tag: '@imagepit' }, async ({ page }, info) => {
  const { admin, student, learner, org, chapter, overview, end, submitExercise } = await setupGradingCourse()
  // Eight submissions (four automatically graded) and two lessons.
  const pending = []
  for (let i = 1; i <= 8; i++) {
    const exercise = await submitExercise(chapter.id, 'Exercise ' + i, i <= 4)
    if (i > 4) pending.push(exercise)
  }
  for (const name of ['Introduction', 'Summary']) {
    const lesson = await createDynamicActivity(admin, org, chapter.id, name, shortDoc(name))
    await completeActivity(learner, lesson.activity_uuid)
  }

  const card = page.getByRole('region', { name: 'Assignment grading' })
  for (const path of [overview, end]) {
    await page.goto(path)
    await expect(card).toContainText('4 assignments awaiting grading')
    await expect(card.getByRole('link')).toHaveCount(4)
    for (const item of pending) {
      await expect(card.getByRole('link', { name: item.title })).toHaveAttribute('href', item.href)
    }
    await expect(card).not.toContainText(/failed|passed|0 points/i)
    if (path === end) await expect(page.getByText('Course completed', { exact: true }).first()).toBeVisible()
    await card.screenshot({ path: info.outputPath(path === end ? 'end.png' : 'overview.png') })
  }

  await page.setViewportSize({ width: 390, height: 844 })
  // Match the language switcher: an explicit choice overrides the org default.
  await page.evaluate(() => {
    localStorage.setItem('i18nextLng_userPicked', '1')
    localStorage.setItem('i18nextLng', 'ja')
  })
  await page.reload()
  const japanese = page.getByRole('region', { name: '課題の採点状況' })
  await expect(japanese).toContainText('採点待ち 4件')
  await japanese.screenshot({ path: info.outputPath('mobile-ja.png') })
  await japanese.getByRole('link', { name: pending[0].title }).click()
  await expect(page).toHaveURL(new RegExp(pending[0].href + '$'))
  await page.evaluate(() => localStorage.setItem('i18nextLng', 'en'))
  await page.goto(end)
  await expect(card).toContainText('4 assignments awaiting grading')

  // Lose the API after a successful fetch. Keep the progress, never show a false zero.
  await page.route('**/assignments/me?*', route => route.fulfill({ status: 503, json: {} }), { times: 1 })
  await card.getByRole('button', { name: 'Refresh' }).click()
  await expect(card).toContainText('Could not load grading information')
  await expect(card.getByRole('link')).toHaveCount(0)
  await expect(page.getByText('Course completed', { exact: true }).first()).toBeVisible()

  for (const [i, item] of pending.entries()) {
    await req('POST', `/assignments/${item.uuid}/submissions/${student.id}/grade`, admin, {})
    await card.getByRole('button', { name: 'Refresh' }).click()
    await expect(card.getByRole('link')).toHaveCount(3 - i)
  }
  await expect(card).toContainText('Grading is complete')
  await expect(card).not.toContainText(/passed/i)
  await retryMe(learner, pending[0].uuid)
  await page.goto(overview)
  await expect(card).toContainText('still need to be submitted')
  await expect(card.getByRole('link')).toHaveCount(0)
})

test('a pending submission in an expired chapter prevents a false grading completion', { tag: '@imagepit' }, async ({ page }) => {
  const { admin, org, course, chapter, overview, end, submitExercise } = await setupGradingCourse()
  const limited = await createChapter(admin, org, course.id, 'Limited')
  await submitExercise(chapter.id, 'Graded exercise', true)
  const pending = await submitExercise(limited.id, 'Time-limited exercise')
  const card = page.getByRole('region', { name: 'Assignment grading' })
  await page.goto(end)
  await expect(card.getByRole('link', { name: pending.title })).toHaveAttribute('href', pending.href)

  await req('PUT', `/courses/${course.course_uuid}/drip`, admin, {
    settings: { enabled: true, anchor: 'fixed_date', start_date: '2025-01-01T00:00:00Z', notify_email: false, early_access_usergroups: [] },
    chapters: [{ chapter_uuid: limited.chapter_uuid, rule: { mode: 'date', release_at: '2025-01-02T00:00:00Z', available_days: 1 } }],
  })
  for (const path of [overview, end]) {
    await page.goto(path)
    await expect(card).toContainText('Some grading information is unavailable')
    await expect(card).not.toContainText(pending.title)
    await expect(card.getByRole('link')).toHaveCount(0)
  }
})

test('clearing the last completion keeps the pending submission on both screens', { tag: '@imagepit' }, async ({ page }) => {
  const { learner, chapter, overview, end, submitExercise } = await setupGradingCourse()
  const pending = await submitExercise(chapter.id, 'Written answer')
  await page.goto(end)
  await expect(page.getByText('Course completed', { exact: true }).first()).toBeVisible()
  await req('DELETE', `/trail/remove_activity/${pending.activityUuid}`, learner)

  const card = page.getByRole('region', { name: 'Assignment grading' })
  for (const path of [overview, end]) {
    await page.goto(path)
    if (path === end) await expect(page.getByRole('progressbar', { name: 'Course Progress' })).toHaveAttribute('aria-valuenow', '0')
    await expect(card).toContainText('1 assignment awaiting grading')
    await expect(card.getByRole('link', { name: pending.title })).toHaveAttribute('href', pending.href)
  }
})
