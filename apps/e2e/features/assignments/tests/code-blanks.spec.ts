import type { Page } from '@playwright/test'
import { apiGet, req } from '../../../core/client'
import { test, expect } from '../../../core/fixtures'
import { ADMIN_STATE, STUDENT_STATE } from '../../../core/sharedAuth'
import { getMySubmission, getUserGrade, login, saveTaskSubmission, submitAssignment, TaskContents } from '../api'
import { AssignmentPage } from '../pages/student'
import { AssignmentEditorPage, TeacherSubmissionsPage } from '../pages/teacher'
import { setupScenario } from '../scenario'

test.use({
  storageState: ADMIN_STATE,
  channel: process.env.E2E_CHROME === '1' ? 'chrome' : undefined,
  trace: 'off',
  video: 'off',
})

const tag = '@imagepit'
const offlineTemplate = 'const value: {{type}} = "example"\nconsole.log({{output}})'
const unavailableLanguageId = Number(process.env.E2E_CODE_BLANKS_OUTAGE_LANGUAGE_ID ?? 9999)
const gradingLanguageId = Number(process.env.E2E_CODE_BLANKS_LANGUAGE_ID)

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

test('code blanks can be authored, restored, submitted offline, manually graded and retried', { tag }, async ({ browser, page: teacher }, testInfo) => {
  const scenario = await setupScenario('code-blanks', {
    courseName: 'TypeScript syntax', assignmentTitle: 'Code blanks',
    tasks: [], autoGrading: true, showCorrectAnswers: true, allowRetries: true, antiCopyPaste: true,
  })
  const { assignmentUuid } = scenario.seeded
  const student = await browser.newContext({ storageState: STUDENT_STATE })
  const learner = await student.newPage()
  try {
    const editor = new AssignmentEditorPage(teacher)
    await editor.open(scenario.bareAssignmentUuid)
    await editor.addTask('Code')
    const title = teacher.getByRole('textbox', { name: 'Title', exact: true })
    const taskTitle = 'Complete the TypeScript fragment'
    await title.fill(taskTitle)
    const [saved] = await Promise.all([
      teacher.waitForResponse(response => response.request().method() === 'PUT' &&
        new URL(response.url()).pathname.includes(`/assignments/${assignmentUuid}/tasks/`)),
      title.blur(),
    ])
    expect(saved.ok()).toBe(true)
    await expect(title).toHaveValue(taskTitle)
    await teacher.getByRole('combobox', { name: 'Code task format' }).selectOption('code_blanks')
    await teacher.getByRole('spinbutton', { name: /Official grading language ID/ }).fill(String(unavailableLanguageId))
    await teacher.getByRole('textbox', { name: 'Code template' }).fill(offlineTemplate)
    await teacher.getByRole('combobox', { name: 'Scoring method' }).first().selectOption('exact')
    await teacher.getByRole('textbox', { name: 'Reference answer for type' }).fill('unknown')
    await teacher.getByRole('textbox', { name: 'Reference answer for output' }).fill('String(value)')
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
    await type.fill('unknown')
    await type.press('Tab')
    await expect(output).toBeFocused()
    const pasteAllowed = await output.evaluate((input) =>
      input.dispatchEvent(new ClipboardEvent('paste', { bubbles: true, cancelable: true }))
    )
    expect(pasteAllowed).toBe(false)
    await expect(learner.getByText('1 blank unanswered', { exact: true })).toBeVisible()
    await expect.poll(async () => {
      const submissions = await apiGet(`/assignments/${assignmentUuid}/tasks/submissions/me`, studentToken)
      return Object.values(submissions).some((row: any) => row?.task_submission?.answers[0]?.value === 'unknown')
    }).toBe(true)
    await learner.reload()
    await expect(type).toHaveValue('unknown')
    await expect(output).toHaveValue('')
    await expect(learner.getByText('1 of 1 answered', { exact: true }).first()).toBeVisible()
    await learner.screenshot({ path: testInfo.outputPath('code-blanks-draft.png'), fullPage: true })
    await output.fill('String(value)')
    const sent: Array<{ language_id: number; source_code: string; stdin: string }> = []
    const job = '00000000-0000-4000-8000-000000000045'
    await learner.route('http://127.0.0.1:2358/**', async (route) => {
      const path = new URL(route.request().url()).pathname
      if (path === '/languages/74') return route.fulfill({ json: { id: 74, name: 'TypeScript (5.9.3)' } })
      if (path === '/submissions') {
        sent.push(route.request().postDataJSON())
        return route.fulfill({ status: 201, json: { token: job } })
      }
      if (path === `/submissions/${job}`) {
        return route.fulfill({ json: {
          status: { id: 3, description: 'Accepted' },
          stdout: btoa(sent.length === 1 ? '42\n' : 'example\n'),
        } })
      }
      await route.abort()
    })
    await activity.connectLocal('a'.repeat(48))
    await expect(learner.getByText('Local language runtime is ready.')).toBeVisible()
    await activity.runCodeTests()
    await activity.expectLocalOutput('example')
    expect(sent).toHaveLength(2)
    expect(sent[1]).toEqual({
      language_id: 74,
      source_code: btoa('const value: unknown = "example"\nconsole.log(String(value))'),
      stdin: '',
    })
    expect(await apiGet(`/assignments/${assignmentUuid}/submissions/me`, studentToken)).toEqual([])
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
    await expect(blank(teacher, 'type')).toHaveValue('unknown')
    await expect(teacher.getByRole('button', { name: 'Grade with AI' })).toHaveCount(0)
    await expect(blank(teacher, 'output')).toHaveValue('String(value)')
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

test.describe('dedicated Judge0', () => {
  test.use({ storageState: STUDENT_STATE })
  test.skip(!Number.isInteger(gradingLanguageId) || gradingLanguageId <= 0,
    'An isolated grading server and its TypeScript language ID must be configured.')

  test('official TypeScript grading checks both input types and both async paths', { tag }, async ({ page }, testInfo) => {
    const scenario = await setupScenario('code-blanks-judge0', {
      courseName: 'TypeScript on the grading server', assignmentTitle: 'Narrowing and errors',
      autoGrading: true,
      tasks: [
        {
          title: 'Narrow unknown values', assignment_type: 'CODE', contents: {
            format: 'code_blanks', language_id: gradingLanguageId,
            template: `const value: {{type}} = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
if ({{operator}} value === "string") console.log(value.toUpperCase());
else if (typeof value === "number") console.log(value * 2);`,
            blanks: [{ id: 'type', mode: 'exact', answer: 'unknown' }, { id: 'operator', mode: 'behavior' }],
            test_cases: [
              { id: 'text', stdin: '"hello"', expectedStdout: 'HELLO' },
              { id: 'numeric', stdin: '21', expectedStdout: '42', hidden: true },
            ],
          },
        },
        {
          title: 'Handle an async failure', assignment_type: 'CODE', contents: {
            format: 'code_blanks', language_id: gradingLanguageId,
            template: `const mode = require("node:fs").readFileSync(0, "utf8").trim();
async function run() {
  {{first}} {
    const value = {{promise}} (mode === "ok" ? Promise.resolve("done") : Promise.reject(new Error("unpublished diagnostic")));
    console.log(value);
  } {{failure}} {
    console.log("failed");
  }
}
run();`,
            blanks: [
              { id: 'first', mode: 'exact', answer: 'try' },
              { id: 'promise', mode: 'exact', answer: 'await' },
              { id: 'failure', mode: 'behavior' },
            ],
            test_cases: [
              { id: 'success', stdin: 'ok', expectedStdout: 'done' },
              { id: 'failure', stdin: 'fail', expectedStdout: 'failed', hidden: true },
            ],
          },
        },
      ],
    })
    const activity = new AssignmentPage(page)
    await activity.open(scenario.bareCourseUuid, scenario.bareActivityUuid)
    for (const [id, value] of Object.entries({
      type: ' unknown ', operator: 'typeof', first: 'try', promise: 'await', failure: 'catch',
    })) {
      await blank(page, id).fill(value)
    }
    // Submission waits for Judge0 to compile and run all four cases.
    await activity.submitForGrading(60_000)
    const token = await login(scenario.student.email, scenario.student.password)
    await expect.poll(() => getMySubmission(scenario.seeded.assignmentUuid, token), { timeout: 60_000 })
      .toMatchObject({ submission_status: 'GRADED', grade: 200 })
    const grade = await getUserGrade(scenario.seeded.assignmentUuid, scenario.studentId, token)
    expect(grade.percentage).toBe(100)
    expect(JSON.stringify(grade)).not.toContain('unpublished diagnostic')
    await page.screenshot({ path: testInfo.outputPath('code-blanks-judge0.png'), fullPage: true })
  })
})
