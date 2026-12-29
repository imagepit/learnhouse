import type { Page } from '@playwright/test'
import { apiGet, req } from '../../../core/client'
import { test as base, expect } from '../../../core/fixtures'
import { ADMIN_STATE, STUDENT_STATE } from '../../../core/sharedAuth'
import { getMySubmission, getUserGrade, login, saveTaskSubmission, submitAssignment, TaskContents, type TaskSpec } from '../api'
import { allowCourses, assertIsolatedRuntime, dbQuery, gradingConnections, guardContext, setGradingConnected } from '../code-blanks-runtime'
import { chapterTask } from '../load/code-blanks-load'
import { AssignmentPage } from '../pages/student'
import { AssignmentEditorPage, TeacherSubmissionsPage } from '../pages/teacher'
import { setupScenario, type Scenario } from '../scenario'

const tag = '@imagepit'
const javaTemplate = 'class Main { public static void main(String[] args) {\n  {{type}} value = "example";\n  System.out.println({{output}});\n} }'
const typescriptTemplate = 'const value: {{type}} = "example"\nconsole.log({{output}})'
const liveGrading = process.env.E2E_CODE_BLANKS_LIVE === '1'
if (liveGrading) assertIsolatedRuntime()
const typescriptId = 74
const localEndpoint = 'http://127.0.0.1:2358'
const localKey = !liveGrading && process.env.E2E_LOCAL_JUDGE0 === '1' ? process.env.E2E_LOCAL_JUDGE0_KEY : undefined
const practiceKey = localKey ?? 'a'.repeat(48)

const test = base.extend<{ isolatedGrading: void }>({
  isolatedGrading: [async ({ context }, use) => {
    if (!liveGrading) {
      await use()
      return
    }
    assertIsolatedRuntime()
    await guardContext(context)
    allowCourses([])
    try {
      await use()
    } finally {
      allowCourses([])
    }
  }, { auto: true }],
})

test.use({
  storageState: ADMIN_STATE,
  channel: localKey || process.env.E2E_CHROME === '1' ? 'chrome' : undefined,
  serviceWorkers: 'block',
  trace: 'off',
  video: 'off',
})

async function readTask(assignmentUuid: string, token: string) {
  const tasks = await apiGet(`/assignments/${assignmentUuid}/tasks`, token)
  return tasks[0].contents
}

function expectStudentTask(contents: Record<string, unknown>) {
  expect(contents.blanks).toEqual([{ id: 'type' }, { id: 'output' }])
  const serialized = JSON.stringify(contents)
  for (const value of ['"unknown"', 'PRIVATE-INPUT', 'PRIVATE-OUTPUT', 'version_salt']) {
    expect(serialized).not.toContain(value)
  }
}

function blank(page: Page, id: string) {
  return page.getByRole('textbox', { name: `Blank ${id}`, exact: true })
}

type PracticeTest = { stdin: string; expectedStdout: string }
type PracticeSubmission = { language_id: number; source_code: string; stdin: string }

async function observePractice(page: Page, tests: PracticeTest[], languageId = typescriptId) {
  const sent: PracticeSubmission[] = []
  if (localKey) {
    page.on('request', request => {
      if (request.method() === 'POST' && request.url().startsWith(`${localEndpoint}/submissions?`)) {
        sent.push(request.postDataJSON())
      }
    })
    return sent
  }
  const job = '00000000-0000-4000-8000-000000000045'
  // This page route fulfills the loopback protocol entirely in Playwright.
  await page.route(`${localEndpoint}/**`, async (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    if (path === `/languages/${languageId}` && request.method() === 'GET') {
      return route.fulfill({ json: { id: languageId, name: languageId === 62 ? 'Java (OpenJDK 13.0.1)' : 'TypeScript (3.7.4)' } })
    }
    if (path === '/submissions' && request.method() === 'POST') {
      sent.push(request.postDataJSON())
      return route.fulfill({ status: 201, json: { token: job } })
    }
    if (path === `/submissions/${job}` && request.method() === 'GET') {
      const output = sent.length === 1 ? '42' : tests[sent.length - 2]?.expectedStdout
      return route.fulfill({ json: {
        status: { id: 3, description: 'Accepted' },
        stdout: Buffer.from(`${output ?? ''}\n`).toString('base64'),
      } })
    }
    await route.abort()
  })
  return sent
}

test('code blanks can be authored, restored, submitted offline, manually graded and retried', { tag }, async ({ browser, page: teacher }, testInfo) => {
  const languageId = liveGrading ? typescriptId : 62
  const language = liveGrading ? 'TypeScript' : 'Java'
  const template = liveGrading ? typescriptTemplate : javaTemplate
  const typeAnswer = liveGrading ? 'unknown' : 'String'
  const outputAnswer = liveGrading ? 'String(value)' : 'value'
  const scenario = await setupScenario('code-blanks', {
    courseName: `${language} syntax`, assignmentTitle: 'Code blanks',
    tasks: [], autoGrading: true, showCorrectAnswers: true, allowRetries: true, antiCopyPaste: true,
  })
  const { assignmentUuid } = scenario.seeded
  const student = await browser.newContext({ storageState: STUDENT_STATE, serviceWorkers: 'block' })
  try {
    if (liveGrading) await guardContext(student)
    const learner = await student.newPage()
    const editor = new AssignmentEditorPage(teacher)
    await editor.open(scenario.bareAssignmentUuid)
    await editor.addTask('Code')
    const title = teacher.getByRole('textbox', { name: 'Title', exact: true })
    const taskTitle = `Complete the ${language} fragment`
    await title.fill(taskTitle)
    const [saved] = await Promise.all([
      teacher.waitForResponse(response => response.request().method() === 'PUT' &&
        new URL(response.url()).pathname.includes(`/assignments/${assignmentUuid}/tasks/`)),
      title.blur(),
    ])
    expect(saved.ok()).toBe(true)
    await expect(title).toHaveValue(taskTitle)
    await teacher.getByRole('combobox', { name: 'Code task format' }).selectOption('code_blanks')
    await teacher.getByRole('spinbutton', { name: /Language ID for local practice and grading/ }).fill(String(languageId))
    await teacher.getByRole('textbox', { name: 'Code template' }).fill(template)
    await teacher.getByRole('combobox', { name: 'Scoring method' }).first().selectOption('exact')
    await teacher.getByRole('textbox', { name: 'Reference answer for type' }).fill(typeAnswer)
    await teacher.getByRole('textbox', { name: 'Reference answer for output' }).fill(outputAnswer)
    await teacher.getByPlaceholder('Expected output').first().fill('example')
    await teacher.getByRole('button', { name: /Add test case/i }).click()
    await teacher.getByPlaceholder('Input', { exact: true }).last().fill('PRIVATE-INPUT')
    await teacher.getByPlaceholder('Expected output').last().fill('PRIVATE-OUTPUT')
    await teacher.getByRole('button', { name: 'Public', exact: true }).last().click()
    await teacher.getByRole('button', { name: 'Save', exact: true }).click()
    await expect.poll(async () => (await readTask(assignmentUuid, scenario.adminToken)).format).toBe('code_blanks')
    expect((await apiGet(`/assignments/${assignmentUuid}/tasks`, scenario.adminToken))[0].title).toBe(taskTitle)
    await teacher.screenshot({ path: testInfo.outputPath('code-blanks-author.png'), fullPage: true })

    const studentToken = await login(scenario.student.email, scenario.student.password)
    expectStudentTask(await readTask(assignmentUuid, studentToken))
    const activity = new AssignmentPage(learner)
    await activity.open(scenario.bareCourseUuid, scenario.bareActivityUuid)
    const type = blank(learner, 'type')
    const output = blank(learner, 'output')
    await expect(type).toBeEditable()
    await learner.screenshot({ path: testInfo.outputPath('code-blanks-before.png'), fullPage: true })
    await type.fill(typeAnswer)
    await type.press('Tab')
    await expect(output).toBeFocused()
    const pasteAllowed = await output.evaluate((input) =>
      input.dispatchEvent(new ClipboardEvent('paste', { bubbles: true, cancelable: true }))
    )
    expect(pasteAllowed).toBe(false)
    await expect(learner.getByText('1 blank unanswered', { exact: true })).toBeVisible()
    await expect.poll(async () => {
      const submissions = await apiGet(`/assignments/${assignmentUuid}/tasks/submissions/me`, studentToken)
      return Object.values(submissions).some((row: any) => row?.task_submission?.answers[0]?.value === typeAnswer)
    }).toBe(true)
    await learner.reload()
    await expect(type).toHaveValue(typeAnswer)
    await expect(output).toHaveValue('')
    await expect(learner.getByText('1 of 1 answered', { exact: true }).first()).toBeVisible()
    await learner.screenshot({ path: testInfo.outputPath('code-blanks-draft.png'), fullPage: true })
    await output.fill(outputAnswer)
    const submissionPath = `/assignments/${assignmentUuid}/submissions/me`
    expect(await apiGet(submissionPath, studentToken)).toEqual([])
    const sent = await observePractice(learner, [{ stdin: '', expectedStdout: 'example' }], languageId)
    await activity.connectLocal(practiceKey)
    await expect(learner.getByText('Local language runtime is ready.')).toBeVisible()
    await activity.runCodeTests()
    await activity.expectLocalOutput('example')
    expect(sent).toHaveLength(2)
    expect(sent[1]).toEqual({
      language_id: languageId,
      source_code: btoa(template.replace('{{type}}', typeAnswer).replace('{{output}}', outputAnswer)),
      stdin: '',
    })
    expect(await apiGet(submissionPath, studentToken)).toEqual([])
    await learner.screenshot({ path: testInfo.outputPath('code-blanks-practice.png'), fullPage: true })
    await learner.getByRole('button', { name: 'Disconnect' }).click()
    await activity.submitForGrading()
    await expect(learner.getByText(/grading server could not run the tests/)).toBeVisible()
    await expect(type).toHaveAttribute('readonly')
    expect((await getMySubmission(assignmentUuid, studentToken)).submission_status).toBe('SUBMITTED')
    await learner.screenshot({ path: testInfo.outputPath('code-blanks-pending.png'), fullPage: true })

    const submissions = new TeacherSubmissionsPage(teacher)
    await submissions.open(scenario.bareAssignmentUuid)
    await expect(teacher.getByRole('button', { name: 'Grade all ungraded with AI' })).toHaveCount(0)
    const modal = await submissions.evaluateFirst()
    await expect(blank(teacher, 'type')).toHaveValue(typeAnswer)
    await expect(teacher.getByRole('button', { name: 'Grade with AI' })).toHaveCount(0)
    await expect(blank(teacher, 'output')).toHaveValue(outputAnswer)
    await teacher.getByText('Instructor reference answers', { exact: true }).click()
    await expect(teacher.getByText('Awaiting final grade', { exact: true })).toBeVisible()
    await teacher.screenshot({ path: testInfo.outputPath('code-blanks-grading.png'), fullPage: true })
    await modal.gradeFirstTask('Half')
    await modal.finalizeAndComplete()
    expect(await getUserGrade(assignmentUuid, scenario.studentId, scenario.adminToken)).toMatchObject({
      grade: 50, max_grade: 100,
    })

    const tasks = await apiGet(`/assignments/${assignmentUuid}/tasks`, scenario.adminToken)
    await req('PUT', `/assignments/${assignmentUuid}/tasks/${tasks[0].assignment_task_uuid}`, scenario.adminToken, {
      max_grade_value: 250,
    })
    await learner.reload()
    await activity.expectGraded(50)
    await expect(learner.getByText(/50\s*\/\s*100 points/).first()).toBeVisible()
    expectStudentTask(await readTask(assignmentUuid, studentToken))
    await learner.screenshot({ path: testInfo.outputPath('code-blanks-graded.png'), fullPage: true })
    await activity.retry()
    await expect(type).toBeEditable()
    await expect(type).toHaveValue('')
    await expect(output).toHaveValue('')
  } finally {
    await student.close()
  }
})

test('an instruction-writing short answer waits for the instructor', { tag }, async ({ page }) => {
  const scenario = await setupScenario('code-blanks-instructions', {
    courseName: 'TypeScript terminology', assignmentTitle: 'Explain the requested changes',
    autoGrading: false,
    tasks: [{ title: 'Write a revision instruction', assignment_type: 'SHORT_ANSWER', contents: TaskContents.shortAnswer([]) }],
  })
  const token = await login(scenario.student.email, scenario.student.password)
  const { assignmentUuid, taskUuids } = scenario.seeded
  await saveTaskSubmission(token, assignmentUuid, taskUuids[0], {
    answer: 'Use a type annotation to accept unknown. Keep the two cases and return a safe error.',
  })
  await submitAssignment(token, assignmentUuid)
  expect((await getMySubmission(assignmentUuid, token)).submission_status).toBe('SUBMITTED')
  const submissions = new TeacherSubmissionsPage(page)
  await submissions.open(scenario.bareAssignmentUuid)
  const modal = await submissions.evaluateFirst()
  await modal.gradeFirstTask('Full')
  await modal.finalizeAndComplete()
  expect((await getUserGrade(assignmentUuid, scenario.studentId, scenario.adminToken)).grade).toBe(100)
})

async function seedChapter(chapter: 10 | 12, label: string, task: TaskSpec, practice = false) {
  const contents = { ...task.contents, language_id: typescriptId, run_on_student_pc: practice, allow_student_run: practice }
  return setupScenario(label, {
    courseName: `Chapter ${chapter} ${label}`,
    assignmentTitle: task.title,
    tasks: [{ ...task, contents }],
    autoGrading: true,
    allowRetries: true,
  })
}

async function openActivity(page: Page, scenario: Scenario) {
  const activity = new AssignmentPage(page)
  await activity.open(scenario.bareCourseUuid, scenario.bareActivityUuid)
  return activity
}

async function fillBlanks(page: Page, answers: Record<string, string>) {
  for (const [id, value] of Object.entries(answers)) {
    await blank(page, id).fill(value)
  }
}

function readStoredGrade(scenario: Scenario) {
  const { seeded: { activityId }, studentId } = scenario
  if (!Number.isSafeInteger(activityId) || activityId <= 0 || !Number.isSafeInteger(studentId) || studentId <= 0) {
    throw new Error('Invalid seeded activity or student ID')
  }
  const row = dbQuery(`
    SELECT submission.submission_status, submission.attempt_number, submission.grade,
           task_submission.grade, task_submission.manually_graded::int,
           COALESCE(task_submission.task_submission->>'grading_pending_reason', '-'),
           COALESCE(submission.grade_snapshot->'grade'->>'grade', '-'),
           COALESCE(submission.grade_snapshot->'grade'->>'max_grade', '-')
      FROM assignmentusersubmission AS submission
      JOIN assignment ON assignment.id = submission.assignment_id
      JOIN assignmenttask AS task ON task.assignment_id = assignment.id
      JOIN assignmenttasksubmission AS task_submission
        ON task_submission.assignment_task_id = task.id AND task_submission.user_id = submission.user_id
     WHERE assignment.activity_id = ${activityId} AND submission.user_id = ${studentId}
  `)
  const fields = row.trim().split('\t')
  expect(fields).toHaveLength(8)
  const [status, attempt, grade, taskGrade, manuallyGraded, pendingReason, snapshotGrade, snapshotMax] = fields
  return { status, attempt, grade, taskGrade, manuallyGraded, pendingReason, snapshotGrade, snapshotMax }
}

async function expectStoredGrade(activity: AssignmentPage, scenario: Scenario, grade: number, attempt: number, manual = false) {
  await activity.expectGraded(grade)
  expect(readStoredGrade(scenario)).toMatchObject({
    status: 'GRADED',
    attempt: String(attempt),
    grade: String(grade),
    taskGrade: String(grade),
    manuallyGraded: manual ? '1' : '0',
    snapshotGrade: String(grade),
    snapshotMax: '100',
    ...(!manual && { pendingReason: '-' }),
  })
}

async function expectPending(page: Page, scenario: Scenario, attempt = 1) {
  await expect(page.getByText(/grading server could not run the tests/)).toBeVisible()
  const grade = readStoredGrade(scenario)
  expect(grade).toMatchObject({
    status: 'SUBMITTED', attempt: String(attempt), manuallyGraded: '0',
    pendingReason: 'judge0_unavailable', snapshotGrade: '-',
  })
  return grade
}

test.describe('local TypeScript practice', () => {
  test.use({ storageState: STUDENT_STATE })
  test('practices a TypeScript blank without submitting or grading it', { tag }, async ({ page }, info) => {
    const { task, correct } = chapterTask(10)
    const scenario = await seedChapter(10, 'TypeScript practice', task, true)
    const studentToken = await login(scenario.student.email, scenario.student.password)
    const path = `/assignments/${scenario.seeded.assignmentUuid}/submissions/me`
    const sent = await observePractice(page, [{ stdin: '"hello"', expectedStdout: 'HELLO' }])
    const activity = await openActivity(page, scenario)
    await fillBlanks(page, correct)
    expect(await apiGet(path, studentToken)).toEqual([])
    await activity.connectLocal(practiceKey)
    await expect(page.getByText('Local language runtime is ready.')).toBeVisible()
    await activity.runCodeTests()
    await activity.expectLocalOutput('HELLO')
    expect(sent.map(item => item.language_id)).toEqual([74, 74])
    expect(await apiGet(path, studentToken)).toEqual([])
    await page.screenshot({ path: info.outputPath('typescript-blanks.png'), fullPage: true })
  })
})

test.describe('dedicated Judge0', () => {
  test.skip(!liveGrading, 'Set E2E_CODE_BLANKS_LIVE=1 to run against the isolated grading runtime.')
  test.use({ storageState: STUDENT_STATE })

  for (const chapter of [10, 12] as const) {
    test(`chapter ${chapter} grades an executed wrong answer at 0 and a retry at 100 across reloads`, { tag }, async ({ page }, testInfo) => {
      test.setTimeout(300_000)
      const { task, wrong, correct } = chapterTask(chapter)
      const scenario = await seedChapter(chapter, 'grading', task)
      allowCourses([scenario.seeded])

      const activity = await openActivity(page, scenario)
      await expect(blank(page, Object.keys(correct)[0])).toBeEditable()
      await expect(activity.localConnect()).toHaveCount(0)
      const beforeWrong = gradingConnections()
      await fillBlanks(page, wrong)
      await activity.submitForGrading(110_000)
      await expectStoredGrade(activity, scenario, 0, 1)
      expect(gradingConnections()).toBeGreaterThan(beforeWrong)
      await page.reload()
      await expectStoredGrade(activity, scenario, 0, 1)
      await page.screenshot({ path: testInfo.outputPath(`chapter-${chapter}-first.png`) })

      await activity.retry()
      for (const id of Object.keys(correct)) {
        await expect(blank(page, id)).toBeEditable()
        await expect(blank(page, id)).toHaveValue('')
      }
      const beforeCorrect = gradingConnections()
      await fillBlanks(page, correct)
      await activity.submitForGrading(110_000)
      await expectStoredGrade(activity, scenario, 100, 2)
      expect(gradingConnections()).toBeGreaterThan(beforeCorrect)
      await page.reload()
      await expectStoredGrade(activity, scenario, 100, 2)
      await page.screenshot({ path: testInfo.outputPath(`chapter-${chapter}-retry.png`) })
    })
  }

  test('out-of-scope submissions and public PC practice make zero grading connections', { tag }, async ({ page }) => {
    const { task, correct } = chapterTask(10)
    const practice = await seedChapter(10, 'practice', task, true)
    const excluded = await seedChapter(10, 'outside the grading allowlist', task)
    allowCourses([practice.seeded])

    const beforeExcluded = gradingConnections()
    const excludedActivity = await openActivity(page, excluded)
    await fillBlanks(page, correct)
    await excludedActivity.submitForGrading()
    await expectPending(page, excluded)
    expect(gradingConnections()).toBe(beforeExcluded)

    const beforePractice = gradingConnections()
    const cases = task.contents.test_cases as Array<PracticeTest & { hidden?: boolean }>
    const publicCases = cases.filter(({ hidden }) => !hidden)
    expect(publicCases.length).toBeGreaterThan(0)
    expect(publicCases.length).toBeLessThan(cases.length)
    const sent = await observePractice(page, publicCases)
    const activity = await openActivity(page, practice)
    const studentToken = await login(practice.student.email, practice.student.password)
    const submissionPath = `/assignments/${practice.seeded.assignmentUuid}/submissions/me`
    await fillBlanks(page, correct)
    expect(await apiGet(submissionPath, studentToken)).toEqual([])

    await activity.connectLocal(practiceKey)
    await expect(page.getByText('Local language runtime is ready.', { exact: true })).toBeVisible()
    expect(sent).toHaveLength(1)
    await activity.runCodeTests()
    await expect(page.getByText('Local practice results', { exact: true })).toBeVisible()

    const source = String(task.contents.template).replace(/\{\{([A-Za-z][A-Za-z0-9_]*)\}\}/g, (_, id: string) => correct[id])
    expect(sent.slice(1)).toEqual(publicCases.map(({ stdin }) => ({
      language_id: typescriptId,
      source_code: Buffer.from(source).toString('base64'),
      stdin: Buffer.from(stdin).toString('base64'),
    })))
    expect(await apiGet(submissionPath, studentToken)).toEqual([])
    expect(gradingConnections()).toBe(beforePractice)
  })

  test('recovery preserves pending work for manual finalization and auto-grades fresh work', { tag }, async ({ page, browser }, testInfo) => {
    test.setTimeout(240_000)
    const { task, correct } = chapterTask(12)
    const pending = await seedChapter(12, 'outage', task)
    const fresh = await seedChapter(12, 'after recovery', task)
    allowCourses([pending.seeded, fresh.seeded])

    const activity = await openActivity(page, pending)
    await fillBlanks(page, correct)
    const beforeOutage = gradingConnections()
    setGradingConnected(false)
    try {
      await activity.submitForGrading(60_000)
      await expectPending(page, pending)
      expect(gradingConnections()).toBe(beforeOutage)
    } finally {
      setGradingConnected(true)
    }

    await page.reload()
    const pendingGrade = await expectPending(page, pending)
    expect(gradingConnections()).toBe(beforeOutage)

    const teacherContext = await browser.newContext({ storageState: ADMIN_STATE, serviceWorkers: 'block' })
    const manualGrade = 37
    try {
      await guardContext(teacherContext)
      const teacher = await teacherContext.newPage()
      const submissions = new TeacherSubmissionsPage(teacher)
      await submissions.open(pending.bareAssignmentUuid)
      const modal = await submissions.evaluateFirst()
      const finalize = teacher.getByRole('button', { name: 'Finalize & Complete' })
      const [rejected] = await Promise.all([
        teacher.waitForResponse(response => response.request().method() === 'POST' &&
          new URL(response.url()).pathname.endsWith(`/assignments/${pending.seeded.assignmentUuid}/submissions/${pending.studentId}/grade`)),
        finalize.click(),
      ])
      expect(rejected.status()).toBe(409)
      await expect(finalize).toBeEnabled()
      expect(await expectPending(page, pending)).toEqual(pendingGrade)
      expect(gradingConnections()).toBe(beforeOutage)

      await modal.gradeFirstTaskNumeric(manualGrade)
      expect(readStoredGrade(pending)).toMatchObject({
        status: 'SUBMITTED', attempt: '1', taskGrade: String(manualGrade), manuallyGraded: '1',
      })
      await modal.finalizeAndComplete()
      expect(gradingConnections()).toBe(beforeOutage)
    } finally {
      await teacherContext.close()
    }

    await page.reload()
    await expectStoredGrade(activity, pending, manualGrade, 1, true)
    await page.screenshot({ path: testInfo.outputPath('recovered-manual.png') })
    expect(gradingConnections()).toBe(beforeOutage)

    const freshActivity = await openActivity(page, fresh)
    await fillBlanks(page, correct)
    await freshActivity.submitForGrading(80_000)
    await expectStoredGrade(freshActivity, fresh, 100, 1)
    expect(gradingConnections()).toBeGreaterThan(beforeOutage)

    // Roll back the course allowlist without restarting the application.
    allowCourses([])
    const beforeRollback = gradingConnections()
    await freshActivity.retry()
    await expect(blank(page, Object.keys(correct)[0])).toHaveValue('')
    await fillBlanks(page, correct)
    await freshActivity.submitForGrading()
    await expectPending(page, fresh, 2)
    await page.reload()
    await expectPending(page, fresh, 2)
    await page.screenshot({ path: testInfo.outputPath('rolled-back-pending.png') })
    expect(gradingConnections()).toBe(beforeRollback)
    expect(readStoredGrade(pending)).toMatchObject({ status: 'GRADED', grade: String(manualGrade) })
  })
})
