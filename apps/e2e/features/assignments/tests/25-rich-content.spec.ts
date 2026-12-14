import { test, expect } from '../../../core/fixtures'
import { ADMIN_STATE, STUDENT_STATE } from '../../../core/sharedAuth'
import { req } from '../../../core/client'
import { BASE_URL } from '../../../core/instance'
import { getAssignment, login, TaskContents } from '../api'
import { AssignmentPage } from '../pages/student'
import { AssignmentEditorPage } from '../pages/teacher'
import { setupScenario } from '../scenario'

test.use({ storageState: STUDENT_STATE })

const content = [
  ':::note Check the repository', 'Start with the current branch.', ':::',
  '', ':::step', '1. Inspect the status', '1. Review the changes', ':::',
  '', '```tree title="Repository"', '.', '├── README.md', '└── src/', '    └── ++ app.ts <--[Entry point]', '```',
  '', '```mermaid', 'flowchart LR', '  A["Local <branch>"] --> B[Remote]', '```',
  '', '```bash', '//highlightstart', 'git status # <--[Look for changes]', '//highlightend', '```',
].join('\n')
const solution = '## Worked answer for the release quiz\n\n' + content

test('teacher previews and saves rich content; a learner unlocks it after grading', async ({ page, browser }, info) => {
  const [question] = TaskContents.quiz('a').questions
  const task = { questions: [{ ...question, questionText: 'Which command checks the current state?' }] }
  const taskDescription = '**Inspect the repository first.**'
  const s = await setupScenario('rich-content', {
    courseName: 'Rich Git course',
    assignmentTitle: 'Rich Git quiz',
    autoGrading: true,
    tasks: [{ title: 'Repository check', description: taskDescription, assignment_type: 'QUIZ', contents: task }],
  })
  const admin = await browser.newContext({ storageState: ADMIN_STATE })
  try {
    const teacher = await admin.newPage()
    await new AssignmentEditorPage(teacher).open(s.bareAssignmentUuid)
    const taskFormat = teacher.getByRole('combobox', { name: 'Text format' }).first()
    const taskDescriptionField = teacher.getByRole('textbox', { name: 'Description', exact: true })
    const questionField = teacher.getByRole('textbox', { name: 'Question', exact: true })
    const taskPath = `/assignments/${s.seeded.assignmentUuid}/tasks/${s.seeded.taskUuids[0]}`
    const waitForTaskSave = () => teacher.waitForResponse(response =>
      new URL(response.url()).pathname.endsWith(taskPath) && response.request().method() === 'PUT')

    await expect(taskDescriptionField).toHaveValue(taskDescription)
    await expect(taskFormat).toHaveValue('plain')
    await taskFormat.focus()
    await taskFormat.selectOption('markdown')
    const [formatSave] = await Promise.all([waitForTaskSave(), questionField.focus()])
    expect(formatSave.ok()).toBe(true)
    expect(formatSave.request().postDataJSON()).toEqual({ description: taskDescription, description_format: 'markdown' })
    await teacher.reload()
    await expect(taskFormat).toHaveValue('markdown')
    await expect(taskDescriptionField).toHaveValue(taskDescription)

    await teacher.getByRole('combobox', { name: 'Text format' }).last().selectOption('markdown')
    await questionField.fill('**Which command checks the current state?**')
    await teacher.getByRole('button', { name: 'Preview', exact: true }).last().click()
    await expect(teacher.locator('.lh-rich-markdown strong')).toHaveText('Which command checks the current state?')
    const [questionSave] = await Promise.all([
      waitForTaskSave(), teacher.getByRole('button', { name: 'Save', exact: true }).click(),
    ])
    expect(questionSave.ok()).toBe(true)

    await teacher.getByRole('tab', { name: 'General', exact: true }).click()
    await teacher.getByRole('tab', { name: 'Details', exact: true }).click()
    const details = teacher.getByRole('tabpanel', { name: /^Details(?: Unsaved changes)?$/ })
    const detailsFormat = details.getByRole('combobox', { name: 'Text format' })
    const descriptionField = details.getByRole('textbox', { name: 'Assignment Description', exact: true })
    await detailsFormat.selectOption('markdown')
    await descriptionField.fill(content)
    await details.getByRole('button', { name: 'Preview', exact: true }).click()
    const preview = details.locator('.lh-rich-markdown')
    await expect(preview.getByText('Check the repository', { exact: true })).toBeVisible()
    const fileTree = preview.getByRole('region', { name: 'Repository' })
    await expect(fileTree.getByText('README.md', { exact: true })).toBeVisible()
    const directory = fileTree.locator('summary').filter({ hasText: 'src' })
    const file = fileTree.getByText('app.ts', { exact: true })
    await expect(file).toBeVisible()
    await expect(fileTree.locator('[data-status="added"] .ui-file-tree__label')).toHaveCSS('padding-inline-start', '24px')
    await directory.click()
    await expect(fileTree.getByText('app.ts', { exact: true })).toBeHidden()
    await directory.click()
    await expect(fileTree.getByText('Entry point', { exact: true })).toBeVisible()
    await expect(preview.locator('.ui-step__marker').first()).toHaveCSS('border-radius', '999px')
    await expect(preview.locator('.rw-learning-callout__title')).toHaveCSS('position', 'absolute')
    await expect(preview.getByText(/Review the changes/)).toBeVisible()
    await expect(preview.locator('.lh-rich-diagram svg')).toBeVisible()
    await expect(preview.getByText('Local <branch>', { exact: true })).toBeVisible()
    await expect(preview.locator('.ui-mermaid__error')).toHaveCount(0)
    await expect(preview.locator('.line--highlight')).toContainText('Look for changes')
    await info.attach('teacher-preview', { body: await details.screenshot(), contentType: 'image/png' })

    const solutionTab = teacher.getByRole('tab', { name: 'Model answer', exact: true })
    await solutionTab.click()
    const solutionPanel = teacher.getByRole('tabpanel', { name: /^Model answer(?: Unsaved changes)?$/ })
    const solutionFormat = solutionPanel.getByRole('combobox', { name: 'Text format' })
    const solutionField = solutionPanel.getByRole('textbox', { name: 'Model answer', exact: true })
    await solutionFormat.selectOption('markdown')
    await solutionField.fill(solution)
    await solutionPanel.getByRole('radio', { name: /^After grading/ }).click()

    const saveSettings = teacher.getByRole('button', { name: 'Save changes', exact: true })
    await saveSettings.click()
    await expect(saveSettings).toBeHidden()
    await teacher.reload()
    await solutionTab.click()
    await expect(solutionFormat).toHaveValue('markdown')
    await expect(solutionField).toHaveValue(solution)
    await teacher.getByRole('tab', { name: 'Details', exact: true }).click()
    await expect(detailsFormat).toHaveValue('markdown')
    await expect(descriptionField).toHaveValue(content)
  } finally {
    await admin.close()
  }

  const studentToken = await login(s.student.email, s.student.password)
  const view = new AssignmentPage(page)
  await view.open(s.bareCourseUuid, s.bareActivityUuid)
  await expect(page.getByText('Check the repository')).toBeVisible()
  await expect(page.locator('.lh-rich-markdown strong').getByText('Inspect the repository first.')).toBeVisible()
  const explanation = page.getByRole('heading', { name: 'Answers and explanations' })
  const before = await getAssignment(studentToken, s.seeded.assignmentUuid)
  expect(before.solution).toBeNull()
  expect(before.solution_format).toBeNull()
  await expect(explanation).toHaveCount(0)
  const answerSavePath = `/assignments/${s.seeded.assignmentUuid}/tasks/${s.seeded.taskUuids[0]}/submissions`
  const [answerSave] = await Promise.all([
    page.waitForResponse(response => new URL(response.url()).pathname.endsWith(answerSavePath) &&
      response.request().method() === 'PUT'),
    view.answerQuiz('A'),
  ])
  expect(answerSave.ok()).toBe(true)
  await expect(explanation).toHaveCount(0)
  await info.attach('learner-before', { body: await page.screenshot(), contentType: 'image/png' })
  await view.submitForGrading()
  await view.expectGraded(100)
  // The grade chip can update before the separate grade-details request finishes.
  const result = page.getByRole('dialog').filter({ has: page.getByRole('heading', { name: '100/100' }) })
  await result.getByRole('button', { name: 'Close dialog' }).click()
  await expect(result).toBeHidden()
  await expect(explanation).toBeVisible()
  const after = await getAssignment(studentToken, s.seeded.assignmentUuid)
  expect(after.solution_format).toBe('markdown')
  expect(after.solution).toBe(solution)
  expect(await page.getByText('Which command checks the current state?', { exact: true }).evaluate(
    (question, heading) => Boolean(question.compareDocumentPosition(heading) & Node.DOCUMENT_POSITION_FOLLOWING),
    await explanation.elementHandle(),
  )).toBe(true)
  await expect(page.getByRole('heading', { name: 'Worked answer for the release quiz' })).toBeVisible()
  await explanation.scrollIntoViewIfNeeded()
  await info.attach('learner-graded', { body: await page.screenshot(), contentType: 'image/png' })
})

test('answering a 60-question quiz leaves its diagrams in place', async ({ page }, info) => {
  const [template] = TaskContents.quiz('a').questions
  const diagram = '\n\n```mermaid\nflowchart LR\n A[Local] --> B[Remote]\n```'
  const questions = Array.from({ length: 60 }, (_, index) => ({
    ...template,
    questionUUID: `q-${index}`,
    questionText: `Question ${index + 1}` + (index < 3 ? diagram : ''),
    questionTextFormat: 'markdown',
  }))
  const s = await setupScenario('rich-content-performance', {
    courseName: 'Rich Git performance course',
    assignmentTitle: 'Sixty question quiz',
    autoGrading: true,
    tasks: [{ title: 'Repository check', assignment_type: 'QUIZ', contents: { questions } }],
  })
  const view = new AssignmentPage(page)
  const start = performance.now()
  await view.open(s.bareCourseUuid, s.bareActivityUuid)
  const diagrams = page.locator('.lh-rich-diagram svg')
  await expect(diagrams).toHaveCount(1)
  const elapsed = Math.round(performance.now() - start)
  const original = await diagrams.elementHandle()
  await view.answerQuiz('A')
  await expect(diagrams).toHaveCount(1)
  expect(await diagrams.evaluate((svg, oldSvg) => svg.isSameNode(oldSvg), original)).toBe(true)
  await info.attach('diagram-measurement', {
    body: `60 questions; 1 visible figure; initial display ${elapsed} ms; 0 replaced SVGs after an answer`,
    contentType: 'text/plain',
  })
})

test('task description keeps newer edits when an earlier save reloads the task', async ({ browser }) => {
  const s = await setupScenario('task-description-save-race', {
    courseName: 'Task description course',
    assignmentTitle: 'Task description quiz',
    tasks: [{ title: 'Quiz task', assignment_type: 'QUIZ', contents: TaskContents.quiz('a') }],
  })
  const admin = await browser.newContext({ storageState: ADMIN_STATE })
  let releaseSave!: () => void
  const holdSave = new Promise<void>(resolve => { releaseSave = resolve })
  try {
    const teacher = await admin.newPage()
    await new AssignmentEditorPage(teacher).open(s.bareAssignmentUuid)
    const description = teacher.getByRole('textbox', { name: 'Description', exact: true })
    const title = teacher.getByRole('textbox', { name: 'Title', exact: true })
    const taskPath = `/assignments/${s.seeded.assignmentUuid}/tasks/${s.seeded.taskUuids[0]}`
    const isTaskSave = (url: string, method: string) => new URL(url).pathname.endsWith(taskPath) && method === 'PUT'
    const firstDraft = 'First saved description'
    const nextDraft = 'Newer description still being edited'
    await teacher.route(`**${taskPath}`, async route => {
      const request = route.request()
      if (isTaskSave(request.url(), request.method()) && request.postDataJSON().description === firstDraft) {
        await holdSave
      }
      await route.continue()
    })

    await description.fill(firstDraft)
    const [firstRequest] = await Promise.all([
      teacher.waitForRequest(request => isTaskSave(request.url(), request.method())),
      title.focus(),
    ])
    expect(firstRequest.postDataJSON().description).toBe(firstDraft)
    await description.fill(nextDraft)

    // The changed title makes the reload observable without interrupting the description edit.
    await req('PUT', taskPath, s.adminToken, { title: 'Reloaded quiz task' })
    releaseSave()
    await expect(title).toHaveValue('Reloaded quiz task')
    await expect(description).toHaveValue(nextDraft)
    const [nextSave] = await Promise.all([
      teacher.waitForResponse(response => isTaskSave(response.url(), response.request().method())),
      title.focus(),
    ])
    expect(nextSave.ok()).toBe(true)
    expect(nextSave.request().postDataJSON().description).toBe(nextDraft)
    await teacher.reload()
    await expect(description).toHaveValue(nextDraft)
  } finally {
    releaseSave()
    await admin.close()
  }
})

test('teacher previews and saves a page exercise that a learner can read', async ({ page, browser }) => {
  const s = await setupScenario('rich-page', {
    courseName: 'Rich Git page course',
    assignmentTitle: 'Practice companion',
    tasks: [],
  })
  const exercise = await req<{ activity_uuid: string }>(
    'POST', `/activities/?coursechapter_id=${s.seeded.chapterId}&org_id=${s.org.id}`, s.adminToken,
    {
      name: 'Rich Git exercise',
      chapter_id: s.seeded.chapterId,
      activity_type: 'TYPE_DYNAMIC',
      activity_sub_type: 'SUBTYPE_DYNAMIC_PAGE',
      published: true,
      content: { type: 'doc', content: [{ type: 'blockRichMarkdown', attrs: { source: content } }] },
    },
  )
  const activityId = exercise.activity_uuid.replace(/^activity_/, '')
  const admin = await browser.newContext({ storageState: ADMIN_STATE })
  try {
    const teacher = await admin.newPage()
    await teacher.goto(`${BASE_URL}/course/${s.bareCourseUuid}/activity/${activityId}/edit`)
    await expect(teacher.getByTestId('save-status')).toHaveAttribute('data-status', 'live')
    const markdownEditor = teacher.locator('[data-node-view-wrapper]').filter({
      has: teacher.getByRole('textbox', { name: 'Markdown', exact: true }),
    })
    await markdownEditor.getByRole('textbox', { name: 'Markdown', exact: true }).fill(content + '\n\nThe exercise was updated.')
    await markdownEditor.getByRole('button', { name: 'Preview', exact: true }).click()
    await expect(markdownEditor.locator('.lh-rich-markdown').getByText('The exercise was updated.')).toBeVisible()
    await expect.poll(async () => {
      const saved = await req<{ content: unknown }>('GET', `/activities/${exercise.activity_uuid}`, s.adminToken)
      return JSON.stringify(saved.content)
    }).toContain('The exercise was updated.')
  } finally {
    await admin.close()
  }
  await page.goto(`${BASE_URL}/course/${s.bareCourseUuid}/activity/${activityId}`)
  await expect(page.getByRole('heading', { name: 'Rich Git exercise', exact: true })).toBeVisible()
  const block = page.locator('.lh-rich-markdown')
  await expect(block.getByText('Check the repository')).toBeVisible()
  await expect(block.getByText('The exercise was updated.')).toBeVisible()
  await expect(page.getByRole('textbox', { name: 'Markdown' })).toHaveCount(0)
  await expect(block.locator('.lh-rich-diagram svg')).toBeVisible()
})
