import { test, expect } from '../../../core/fixtures'
import { ADMIN_STATE, STUDENT_STATE } from '../../../core/sharedAuth'
import { req } from '../../../core/client'
import { getUserSubmission, login, TaskContents } from '../api'
import { setupScenario } from '../scenario'
import { AssignmentPage } from '../pages/student'
import { AssignmentEditorPage, TeacherSubmissionsPage } from '../pages/teacher'

test.use({ storageState: STUDENT_STATE, trace: 'off', video: 'off' })

const lines = [
  '修正対象は合計金額を計算する関数です。',
  '  条件は入力を変更しないことです。',
  'テストでは空の配列に対して 0 を返してください。',
]
const answer = lines.join('\n')

function writtenTask(multiline = false) {
  return setupScenario('written-answer', {
    courseName: 'TypeScript basics',
    assignmentTitle: 'AIへの修正指示',
    autoGrading: false,
    tasks: [{
      title: '修正対象、条件、期待結果を説明してください。',
      assignment_type: 'SHORT_ANSWER',
      contents: {
        ...TaskContents.shortAnswer(['参考回答']),
        ...(multiline ? { imagepit_multiline: true } : {}),
      },
    }],
  })
}

test('teachers opt into multiline input per manual task and can restore single line input', { tag: '@imagepit' }, async ({ page, browser }) => {
  const s = await writtenTask()
  const student = new AssignmentPage(page)
  await student.open(s.bareCourseUuid, s.bareActivityUuid)
  const field = page.getByPlaceholder('Type your answer...')
  await expect(field).toHaveJSProperty('tagName', 'INPUT')

  const admin = await browser.newContext({ storageState: ADMIN_STATE })
  try {
    const teacher = await admin.newPage()
    await new AssignmentEditorPage(teacher).open(s.bareAssignmentUuid)
    const toggle = teacher.getByRole('checkbox', { name: 'Allow multiple lines' })
    const path = `/assignments/${s.seeded.assignmentUuid}/tasks/${s.seeded.taskUuids[0]}`
    await expect(toggle).toBeVisible()
    for (const enabled of [true, false]) {
      await expect(toggle).toBeChecked({ checked: !enabled })
      await toggle.click()
      const [save] = await Promise.all([
        teacher.waitForResponse(r => r.request().method() === 'PUT' && new URL(r.url()).pathname.endsWith(path)),
        teacher.getByRole('button', { name: 'Save', exact: true }).click(),
      ])
      expect(save.ok()).toBe(true)
      await teacher.reload()
      await expect(toggle).toBeChecked({ checked: enabled })
      const saved = await req('GET', `/assignments/task/${s.seeded.taskUuids[0]}`, s.adminToken)
      expect(saved.contents.correct_answers).toEqual(['参考回答'])
      await page.reload()
      await expect(field).toHaveJSProperty('tagName', enabled ? 'TEXTAREA' : 'INPUT')
    }
  } finally {
    await admin.close()
  }
})

test('title autosave preserves the unsaved multiline setting', { tag: '@imagepit' }, async ({ browser }) => {
  const s = await writtenTask()
  const { assignmentUuid, taskUuids } = s.seeded
  const path = `/assignments/${assignmentUuid}/tasks/${taskUuids[0]}`
  const admin = await browser.newContext({ storageState: ADMIN_STATE })
  try {
    const teacher = await admin.newPage()
    await new AssignmentEditorPage(teacher).open(s.bareAssignmentUuid)
    const toggle = teacher.getByRole('checkbox', { name: 'Allow multiple lines' })
    const title = teacher.getByRole('textbox', { name: 'Title', exact: true })
    const waitForSave = () => teacher.waitForResponse(r =>
      r.request().method() === 'PUT' && new URL(r.url()).pathname.endsWith(path))
    await toggle.check()
    // The title is trimmed on blur. Its trimmed value appears only after the task reloads.
    await title.fill('  Revised instructions  ')
    const [titleSave] = await Promise.all([waitForSave(), title.press('Tab')])
    expect(titleSave.ok()).toBe(true)
    await expect(title).toHaveValue('Revised instructions')
    await expect(toggle).toBeChecked()
    const [save] = await Promise.all([
      waitForSave(), teacher.getByRole('button', { name: 'Save', exact: true }).click(),
    ])
    expect(save.ok()).toBe(true)
    await teacher.reload()
    await expect(toggle).toBeChecked()
    const task = await req('GET', `/assignments/task/${taskUuids[0]}`, s.adminToken)
    expect(task.contents.imagepit_multiline).toBe(true)
    expect(task.contents.correct_answers).toEqual(['参考回答'])
  } finally {
    await admin.close()
  }
})

test('editing a saved multiline draft after disabling the setting keeps its line breaks', { tag: '@imagepit' }, async ({ page }) => {
  const s = await writtenTask(true)
  const { assignmentUuid, taskUuids } = s.seeded
  const path = `/assignments/${assignmentUuid}/tasks/${taskUuids[0]}`
  const token = await login(s.student.email, s.student.password)
  const readDraft = async () => (await req('GET', path + '/submissions/me', token)).task_submission.answer
  const waitForSave = () => page.waitForResponse(r =>
    r.request().method() === 'PUT' && new URL(r.url()).pathname.endsWith(path + '/submissions'))
  await new AssignmentPage(page).open(s.bareCourseUuid, s.bareActivityUuid)
  const field = page.getByPlaceholder('Type your answer...')
  await expect(field).toHaveJSProperty('tagName', 'TEXTAREA')
  const [firstSave] = await Promise.all([waitForSave(), field.fill(answer)])
  expect(firstSave.ok()).toBe(true)
  expect(await readDraft()).toBe(answer)

  await req('PUT', path, s.adminToken, { contents: TaskContents.shortAnswer(['参考回答']) })
  await page.reload()
  await expect(field).not.toHaveValue('')
  await expect(field).toBeEditable()
  // Edit the loaded text in place. Replacing it with fill() would hide any lost newlines.
  await field.focus()
  await field.evaluate((el: HTMLInputElement | HTMLTextAreaElement) => el.setSelectionRange(0, 0))
  const [nextSave] = await Promise.all([waitForSave(), page.keyboard.insertText('追記 ')])
  expect(nextSave.ok()).toBe(true)
  expect(await readDraft()).toBe('追記 ' + answer)
  await page.reload()
  await expect(field).toHaveValue('追記 ' + answer)
  // Replacing all the text removes the final newline. Typing must keep going.
  await field.selectText()
  const [replacement] = await Promise.all([waitForSave(), page.keyboard.type('new')])
  expect(replacement.ok()).toBe(true)
  expect(await readDraft()).toBe('new')
  await page.reload()
  await expect(field).toHaveJSProperty('tagName', 'INPUT')
  await expect(field).toHaveValue('new')
})

test('multiline drafts survive submission and manual grading alongside an auto-graded short answer', { tag: '@imagepit' }, async ({ page, browser }, info) => {
  const s = await writtenTask(true)
  const { assignmentUuid, taskUuids, chapterId, courseId } = s.seeded
  const token = await login(s.student.email, s.student.password)
  const taskPath = `/assignments/${assignmentUuid}/tasks/${taskUuids[0]}/submissions`
  const student = new AssignmentPage(page)
  await page.setViewportSize({ width: 390, height: 844 })
  await student.open(s.bareCourseUuid, s.bareActivityUuid)
  const field = page.getByPlaceholder('Type your answer...')
  await expect(field).toHaveJSProperty('tagName', 'TEXTAREA')
  const expectFieldClearOfBar = () => expect.poll(() => field.evaluate(el => {
    const rect = el.getBoundingClientRect()
    return rect.left >= 0 && rect.right <= window.innerWidth &&
      document.elementFromPoint(rect.left + rect.width / 2, rect.bottom - 8) === el
  })).toBe(true)
  await field.click()
  await expectFieldClearOfBar()
  const saved = page.waitForResponse(r =>
    r.request().method() === 'PUT' && new URL(r.url()).pathname.endsWith(taskPath)
    && r.request().postDataJSON().task_submission.answer === answer)
  await field.fill(lines[0])
  for (const line of lines.slice(1)) {
    await field.press('Enter')
    await page.keyboard.insertText(line)
  }
  await expect(field).toHaveValue(answer)
  await expect(page.getByRole('dialog')).toHaveCount(0)
  expect((await saved).ok()).toBe(true)
  expect((await req('GET', taskPath + '/me', token)).task_submission.answer).toBe(answer)
  await expectFieldClearOfBar()
  await page.screenshot({ path: info.outputPath('mobile-draft.png') })
  await page.reload()
  await expect(field).toHaveValue(answer)
  await expect(field).toBeEditable()
  await field.focus()
  await expectFieldClearOfBar()
  await student.submitForGrading()
  await expect.poll(async () => (await getUserSubmission(assignmentUuid, s.studentId, s.adminToken)).submission_status).toBe('SUBMITTED')
  await page.reload()
  await expect(field).toHaveValue(answer)
  await expect(field).not.toBeEditable()

  const admin = await browser.newContext({ storageState: ADMIN_STATE })
  try {
    const teacher = await admin.newPage()
    const submissions = new TeacherSubmissionsPage(teacher)
    await submissions.open(s.bareAssignmentUuid)
    const modal = await submissions.evaluateFirst()
    const response = teacher.getByRole('dialog').getByText(lines[0])
    await expect(response).toBeVisible()
    expect(await response.innerText()).toBe(answer)
    await response.screenshot({ path: info.outputPath('grading.png') })
    await modal.gradeFirstTask('Full')
    await modal.finalizeAndComplete()
  } finally {
    await admin.close()
  }
  expect((await getUserSubmission(assignmentUuid, s.studentId, s.adminToken)).grade).toBe(100)
  await page.reload()
  await expect(field).toHaveValue(answer)
  await expect(field).not.toBeEditable()

  const title = '用語の確認'
  const activity = await req('POST', `/activities/?coursechapter_id=${chapterId}&org_id=${s.org.id}`, s.adminToken, {
    name: title, activity_type: 'TYPE_ASSIGNMENT', activity_sub_type: 'SUBTYPE_ASSIGNMENT_ANY',
    chapter_id: chapterId, published: true,
  })
  const short = await req('POST', '/assignments/', s.adminToken, {
    title, description: title, published: true, grading_type: 'NUMERIC', due_date: '2099-12-31',
    org_id: s.org.id, course_id: courseId, chapter_id: chapterId, activity_id: activity.id, auto_grading: true,
  })
  await req('POST', `/assignments/${short.assignment_uuid}/tasks`, s.adminToken, {
    title, description: title, hint: '', assignment_type: 'SHORT_ANSWER', max_grade_value: 100,
    contents: TaskContents.shortAnswer(['TypeScript']),
  })
  await req('PUT', `/assignments/${short.assignment_uuid}`, s.adminToken, { published: true })
  await student.open(s.bareCourseUuid, activity.activity_uuid.replace(/^activity_/, ''))
  await expect(field).toHaveJSProperty('tagName', 'INPUT')
  await student.answerShort('typescript')
  await student.submitForGrading()
  await expect.poll(async () => (await getUserSubmission(short.assignment_uuid, s.studentId, s.adminToken)).grade).toBe(100)
  await page.reload()
  await expect(field).toHaveValue('typescript')
  await expect(field).not.toBeEditable()
})
