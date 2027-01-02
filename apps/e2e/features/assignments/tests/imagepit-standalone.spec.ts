import { test, expect } from '../../../core/fixtures'
import { ADMIN_STATE, STUDENT_STATE } from '../../../core/sharedAuth'
import { activityPath, addUsersToGroup, coursePath, createDynamicActivity, createUsergroup, enroll, getRun, req } from '../../learner/api'
import { getMySubmission, getUserGrade, login, TaskContents } from '../api'
import { chapterTask } from '../load/code-blanks-load'
import { AssignmentPage } from '../pages/student'
import { TeacherSubmissionsPage } from '../pages/teacher'
import { setupScenario } from '../scenario'

test.use({ storageState: ADMIN_STATE, trace: 'off', video: 'off' })

test('without external services a learner completes a lesson, quiz and teacher-graded exercise without learning requests', {
  tag: '@imagepit',
}, async ({ page: teacher, browser }) => {
  const student = await browser.newContext({ storageState: STUDENT_STATE })
  const requests: string[] = []
  for (const context of [teacher.context(), student]) {
    context.on('request', request => {
      const path = new URL(request.url()).pathname
      if (path === '/learning-ops' || path.startsWith('/learning-ops/')) requests.push(path)
    })
  }
  try {
    const page = await student.newPage()
    const activity = new AssignmentPage(page)
    const quiz = await setupScenario('standalone-quiz', {
      courseName: 'Quiz course', assignmentTitle: 'Confirmation quiz',
      tasks: [{ title: 'Pick A', assignment_type: 'QUIZ', contents: TaskContents.quiz('a') }],
    })
    await activity.open(quiz.bareCourseUuid, quiz.bareActivityUuid)
    await activity.answerQuiz('A')
    await activity.saveProgress()
    await activity.submitForGrading()
    await activity.expectGraded(100)
    const token = await login(quiz.student.email, quiz.student.password)
    expect(await getMySubmission(quiz.seeded.assignmentUuid, token)).toMatchObject({ grade: 100, submission_status: 'GRADED' })

    const { task, correct } = chapterTask(10)
    const name = 'Standalone exercise course'
    const scenario = await setupScenario('standalone-exercise', {
      courseName: name, assignmentTitle: 'Required exercise', tasks: [task],
    })
    const { adminToken: admin, org, studentId, seeded: { courseUuid, chapterId, assignmentUuid } } = scenario
    const lesson = await createDynamicActivity(admin, org, chapterId, 'Reading', {
      type: 'doc',
      content: ['Prepare', 'Check'].flatMap(text => [
        { type: 'heading', attrs: { level: 2 }, content: [{ type: 'text', text }] },
        { type: 'paragraph', content: [{ type: 'text', text: 'Body of ' + text }] },
      ]),
    })
    await req('PUT', '/activities/' + lesson.activity_uuid, admin, { extra_metadata: { reader_layout: 'sections' } })

    await teacher.goto('/dash/courses/course/' + scenario.bareCourseUuid + '/gradebook')
    await teacher.getByRole('checkbox', { name: /Required exercise/ }).check()
    await teacher.getByRole('button', { name: 'Save completion requirements' }).click()
    await expect(teacher.getByText('Completion requirements saved.')).toBeVisible()
    await expect(teacher.locator('iframe[title="Gradebook"]')).toHaveCount(0)

    await enroll(token, courseUuid)
    await page.goto(activityPath(courseUuid, lesson.activity_uuid))
    await page.locator('.lesson-section-body').getByRole('link', { name: 'Check' }).click()
    await expect(page.getByText('Body of Check')).toBeVisible()
    await page.getByRole('checkbox', { name: /mark as complete/i }).first().click()
    await expect.poll(async () => (await getRun(token, courseUuid)).steps.filter((s: { complete: boolean }) => s.complete).length).toBe(1)
    await activity.open(scenario.bareCourseUuid, scenario.bareActivityUuid)
    for (const [id, value] of Object.entries(correct)) {
      await page.getByRole('textbox', { name: 'Blank ' + id, exact: true }).fill(value)
    }
    await activity.submitForGrading()
    await expect(page.getByText(/Please wait for your instructor to grade it/)).toBeVisible()
    expect((await getMySubmission(assignmentUuid, token)).submission_status).toBe('SUBMITTED')
    expect((await getRun(token, courseUuid)).completion).toEqual({ completed: false, reasons: ['pending'] })

    const submissions = new TeacherSubmissionsPage(teacher)
    await submissions.open(scenario.bareAssignmentUuid)
    const modal = await submissions.evaluateFirst()
    await modal.gradeFirstTask('Full')
    await modal.finalizeAndComplete()
    expect(await getUserGrade(assignmentUuid, studentId, admin)).toMatchObject({ grade: 100, max_grade: 100 })
    expect((await getRun(token, courseUuid)).status).toBe('STATUS_COMPLETED')
    await page.goto(coursePath(courseUuid) + '/activity/end')
    await expect(page.getByText('Completed', { exact: true }).first()).toBeVisible()
    await page.goto('/trail?section=plan')
    await page.getByRole('tab', { name: /^Completed/ }).click()
    await expect(page.getByText(name, { exact: true }).first()).toBeVisible()
    await expect(page.getByRole('tab', { name: /^(Study plan|Learning results)$/ })).toHaveCount(0)
    await expect(page.locator('iframe[src^="/learning-ops/"]')).toHaveCount(0)

    const group = await createUsergroup(admin, org, 'Standalone learners')
    await addUsersToGroup(admin, group.id, [studentId])
    await teacher.goto('/dash/users/settings/usergroups?group=' + group.id + '&section=study-plan')
    await expect(teacher.getByRole('tab', { name: /^Members/ })).toHaveAttribute('aria-selected', 'true')
    await expect(teacher.getByRole('tab', { name: 'Study schedule' })).toHaveCount(0)
    await teacher.getByRole('tab', { name: 'Progress', exact: true }).click()
    await expect(teacher.getByText(/^\d+\/\d+ courses$/).first()).toBeVisible()
    const record = teacher.getByRole('button', { name: /^Open the learning record of/ })
    await expect(record).toHaveCount(0)
    await teacher.goto('/dash/users/settings/users?user=' + studentId + '&utab=learning')
    await expect(teacher.getByText(name, { exact: true }).first()).toBeVisible()
    await expect(teacher.getByText('Learning record', { exact: true })).toHaveCount(0)
    await expect(record).toHaveCount(0)
    expect(requests).toEqual([])
  } finally {
    await student.close()
  }
})
