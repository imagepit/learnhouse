import { expect, test } from '../../../core/fixtures'
import { STUDENT_STATE, sharedStudent } from '../../../core/sharedAuth'
import { ADMIN_EMAIL, ADMIN_PASSWORD } from '../../../core/instance'
import { req } from '../../../core/client'
import { activityPath, completeActivity, coursePath, createChapter, createCourse, createDynamicActivity, enroll } from '../../learner/api'
import { shortDoc } from '../../learner/content'
import { getOrg, login, retryMe, saveTaskSubmission, submitAssignment, TaskContents } from '../api'

test.use({ storageState: STUDENT_STATE, trace: 'off', video: 'off' })

test('completion and overview show the same pending work through grading, errors and retry', { tag: '@imagepit' }, async ({ page }, info) => {
  const admin = await login(ADMIN_EMAIL, ADMIN_PASSWORD)
  const student = sharedStudent()
  const learner = await login(student.email, student.password)
  const org = await getOrg()
  const course = await createCourse(admin, org, { name: 'Assignment progress' })
  const chapter = await createChapter(admin, org, course.id)
  const overview = coursePath(course.course_uuid)
  const end = overview + '/activity/end'
  await enroll(learner, course.course_uuid)

  // Eight submissions (four automatically graded) and two lessons.
  const pending: { title: string; href: string; uuid: string }[] = []
  for (let i = 1; i <= 8; i++) {
    const title = 'Exercise ' + i
    const activity = await req('POST', `/activities/?coursechapter_id=${chapter.id}&org_id=${org.id}`, admin, {
      name: title, activity_type: 'TYPE_ASSIGNMENT', activity_sub_type: 'SUBTYPE_ASSIGNMENT_ANY',
      chapter_id: chapter.id, published: true,
    })
    const assignment = await req('POST', '/assignments/', admin, {
      title, description: title, published: true, grading_type: 'NUMERIC', due_date: '2099-12-31',
      org_id: org.id, course_id: course.id, chapter_id: chapter.id, activity_id: activity.id,
      auto_grading: i <= 4, allow_retries: true,
    })
    const uuid = assignment.assignment_uuid
    const task = await req('POST', `/assignments/${uuid}/tasks`, admin, {
      title, description: title, hint: '', assignment_type: 'SHORT_ANSWER', max_grade_value: 100,
      contents: TaskContents.shortAnswer(['expected']),
    })
    await req('PUT', `/assignments/${uuid}`, admin, { published: true })
    await saveTaskSubmission(learner, uuid, task.assignment_task_uuid, { answer: 'other' })
    await submitAssignment(learner, uuid)
    if (i > 4) pending.push({ title, href: activityPath(course.course_uuid, activity.activity_uuid), uuid })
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
