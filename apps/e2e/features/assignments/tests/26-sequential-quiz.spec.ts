import { test, expect } from '../../../core/fixtures'
import { login, req } from '../../../core/client'
import { STUDENT_STATE } from '../../../core/sharedAuth'
import { setupScenario } from '../scenario'
import { AssignmentPage } from '../pages/student'
import { getUserSubmission } from '../api'

test.use({ storageState: STUDENT_STATE })

test('an empty quiz cannot be submitted for grading', async ({ page }) => {
  const s = await setupScenario('empty-quiz', {
    courseName: 'Empty quiz course',
    assignmentTitle: 'Empty quiz',
    autoGrading: true,
    tasks: [{ title: 'Quiz', assignment_type: 'QUIZ', contents: { questions: [] } }],
  })
  const submissions: string[] = []
  await page.route(`**/assignments/${s.seeded.assignmentUuid}/submissions`, async route => {
    if (route.request().method() === 'POST') {
      submissions.push(route.request().url())
      await route.abort()
    } else {
      await route.continue()
    }
  })
  const view = new AssignmentPage(page)
  await view.open(s.bareCourseUuid, s.bareActivityUuid)
  await expect(page.getByText('No questions found', { exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Question 0/0' })).toHaveCount(0)
  await view.submitForGrading()
  expect(submissions).toHaveLength(0)
})

test('reveals quiz navigation after answering, supports review, and grades once at the end', async ({ page }, info) => {
  const questions = Array.from({ length: 10 }, (_, index) => ({
    questionUUID: `question-${index}`,
    questionText: `Sequential prompt ${index + 1}`,
    response_type: index === 1 ? 'multiple' : 'single',
    options: ['a', 'b', 'c'].map((optionUUID, optionIndex) => ({
      optionUUID,
      text: `Option ${optionUUID}`,
      assigned_right_answer: optionIndex === 0 || (index === 1 && optionIndex === 1),
    })),
  }))
  const s = await setupScenario('sequential-quiz', {
    courseName: 'Sequential quiz course',
    assignmentTitle: 'Ten question quiz',
    autoGrading: true,
    allowRetries: true,
    maxRetries: 2,
    tasks: [{ title: 'Quiz', assignment_type: 'QUIZ', contents: { questions } }],
  })
  const view = new AssignmentPage(page)
  await view.open(s.bareCourseUuid, s.bareActivityUuid)

  const next = page.getByRole('button', { name: 'Next question' })
  const previous = page.getByRole('button', { name: 'Previous question' })
  const submit = page.getByRole('button', { name: 'Submit for grading' })
  const position = (index: number) => page.getByRole('heading', { name: `Question ${index}/10` })
  const advanceTo = async (index: number) => {
    await next.click()
    await expect(position(index)).toBeVisible()
  }
  await expect(position(1)).toBeVisible()
  await expect(page.getByText('Sequential prompt 2', { exact: true })).toHaveCount(0)
  await expect(next).toBeHidden()
  await expect(previous).toBeHidden()
  await position(1).scrollIntoViewIfNeeded()
  await info.attach('desktop-question', { body: await page.screenshot(), contentType: 'image/png' })

  const submitPath = `**/assignments/${s.seeded.assignmentUuid}/submissions`
  const attemptedSubmits: string[] = []
  page.on('request', request => {
    if (request.method() === 'POST' && request.url().endsWith(`/assignments/${s.seeded.assignmentUuid}/submissions`)) {
      attemptedSubmits.push(request.url())
    }
  })
  await expect(page.getByText('Submit for grading', { exact: true })).toBeHidden()

  const savePath = `**/assignments/${s.seeded.assignmentUuid}/tasks/*/submissions`
  await page.route(savePath, route => route.request().method() === 'PUT' ? route.abort() : route.continue())
  await view.answerQuiz('C')
  await next.click()
  await expect(next).toBeEnabled()
  await expect(position(1)).toBeVisible()
  await expect(page.getByRole('radio', { name: /Option c/ })).toBeChecked()
  await page.unroute(savePath)
  await advanceTo(2)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.reload()
  await expect(position(2)).toBeVisible()
  await previous.scrollIntoViewIfNeeded()
  await info.attach('mobile-resumed-question', { body: await page.screenshot(), contentType: 'image/png' })
  await previous.click()
  await expect(position(1)).toBeFocused()
  await expect(page.getByRole('radio', { name: /Option c/ })).toBeChecked()
  await view.answerQuiz('A')
  await advanceTo(2)
  await view.answerQuiz('A')
  await view.answerQuiz('B')
  await advanceTo(3)

  for (let index = 3; index < questions.length; index++) {
    await view.answerQuiz('A')
    await advanceTo(index + 1)
  }

  await expect(next).toBeHidden()
  await expect(submit).toBeHidden()
  await view.answerQuiz('A')
  await expect(submit).toBeVisible()
  await expect(page.getByRole('button', { name: 'Save last answer' })).toBeHidden()
  await previous.click()
  await expect(position(9)).toBeFocused()
  await expect(submit).toBeHidden()
  await advanceTo(10)
  await expect(page.getByRole('radio', { name: /Option a/ })).toBeChecked()
  await expect(page.getByText('Submit for grading', { exact: true })).toHaveCount(1)

  await page.reload()
  await expect(position(10)).toBeVisible()
  await expect(submit).toBeVisible()

  await page.route(savePath, route => route.request().method() === 'PUT' ? route.abort() : route.continue())
  await view.answerQuiz('C')
  await view.submitForGrading()
  expect(attemptedSubmits).toHaveLength(0)
  await expect(position(10)).toBeVisible()
  await expect(page.getByRole('radio', { name: /Option c/ })).toBeChecked()
  await page.unroute(savePath)
  await view.answerQuiz('A')

  await page.route(submitPath, route => route.request().method() === 'POST' ? route.abort() : route.continue())
  await view.submitForGrading()
  await expect(position(10)).toBeVisible()
  await page.unroute(submitPath)
  await view.submitForGrading()
  await view.expectGraded(100)
  expect(attemptedSubmits).toHaveLength(2)
  const submission = await getUserSubmission(s.seeded.assignmentUuid, s.studentId, s.adminToken)
  expect(submission.submission_status).toBe('GRADED')
  expect(submission.grade).toBe(100)

  await view.retry()
  await expect(position(1)).toBeVisible()
  await expect(next).toBeHidden()
  await req('PUT', `/assignments/${s.seeded.assignmentUuid}`, s.adminToken, { due_date: '2020-01-01T00:00:00Z' })
  await page.reload()
  await expect(page.getByText('Deadline passed', { exact: true }).first()).toBeVisible()
  await expect(next).toBeHidden()
  await expect(page.getByRole('radio', { name: /Option a/ })).toBeDisabled()
})

test('shows the answers after every attempt and keeps the pass through a failed retry', async ({ page }, info) => {
  const s = await setupScenario('retry-after-pass', {
    courseName: 'Retry after pass course',
    assignmentTitle: 'Unlimited quiz',
    autoGrading: true,
    allowRetries: true,
    maxRetries: 0,
    solution: 'Why option a is right.',
    solutionReveal: 'AFTER_GRADING',
    tasks: [{
      title: 'Quiz',
      assignment_type: 'QUIZ',
      contents: {
        questions: [{
          questionUUID: 'question-0',
          questionText: 'Which option is right?',
          response_type: 'single',
          options: ['a', 'b'].map((optionUUID) => ({
            optionUUID, text: `Option ${optionUUID}`, assigned_right_answer: optionUUID === 'a',
          })),
        }],
      },
    }],
  })
  const view = new AssignmentPage(page)
  const correct = page.getByText('Correct', { exact: true })
  const solution = page.getByText('Why option a is right.', { exact: true })
  const status = async () => {
    const trail = await req<any>(
      'GET', `/trail/org/${s.org.id}/trail`, await login(s.student.email, s.student.password),
    )
    const run = trail.runs.find((item: any) => item.course.course_uuid === s.seeded.courseUuid)
    return { status: run.status, done: run.steps.filter((step: any) => step.complete).length }
  }
  const finished = { status: 'STATUS_COMPLETED', done: 1 }

  await view.open(s.bareCourseUuid, s.bareActivityUuid)
  for (const [answer, grade] of [['A', 100], ['B', 0]] as const) {
    await expect(correct).toHaveCount(0)
    await expect(solution).toHaveCount(0)
    await view.answerQuiz(answer)
    await view.saveProgress()
    await view.submitForGrading()
    await view.expectGraded(grade)
    await expect(correct.first()).toBeVisible()
    await expect(solution).toBeVisible()
    expect(await status()).toEqual(finished)
    await info.attach(`graded-${grade}`, { body: await page.screenshot({ fullPage: true }), contentType: 'image/png' })
    await view.retry()
    expect(await status()).toEqual(finished)
  }
})

test('imports one confirmation quiz and unlocks feedback after each completed attempt', async ({ page }) => {
  const importToken = process.env.E2E_OUTLINE_IMPORT_TOKEN || null
  test.skip(!importToken, 'Requires the Outline import token for this test instance')

  const s = await setupScenario('outline-quiz', {
    courseName: 'Existing Outline course',
    assignmentTitle: 'Existing assignment',
    tasks: [],
  })
  const courseId = 'e2e-outline-confirmation'
  const binding = { courseId, editionId: 'v1' }
  await req('PUT', '/courses/' + s.seeded.courseUuid, s.adminToken, { extra_metadata: { outline: binding } })
  const before = await req<{ chapters: { id: number }[] }>(
    'GET', '/courses/' + s.seeded.courseUuid + '/meta', s.adminToken,
  )
  const payload = {
    course_id: courseId,
    edition_id: 'v1',
    quizzes: [{
      document_id: 'a643712e-9c63-4166-8454-46dce7908341',
      title: 'Outline confirmation quiz',
      revision: 1,
      solution: '### 第一問\n\nExplanation for question one.\n\n### 第二問\n\nExplanation for question two.',
      questions: [
        {
          prompt: 'Which command starts a repository?',
          response_type: 'single',
          options: [{ text: '1. git init', correct: true }, { text: '2. git push', correct: false }],
        },
        {
          prompt: 'Select both correct options.',
          response_type: 'multiple',
          options: [
            { text: '1. First correct option', correct: true },
            { text: '2. Second correct option', correct: true },
            { text: '3. Wrong option', correct: false },
          ],
        },
      ],
    }],
  }
  type Receipt = { activity_uuid: string; assignment_uuid: string; created: boolean }
  const sendImport = () => req<Receipt[]>(
    'POST', '/activities/outline-quizzes/' + s.seeded.courseUuid, importToken, payload, false,
    { 'X-LearnHouse-Outline-Import': '1' },
  )
  const [[first], [second]] = await Promise.all([sendImport(), sendImport()])
  expect([first.created, second.created].sort()).toEqual([false, true])
  expect(first.activity_uuid).toBe(second.activity_uuid)
  expect(first.assignment_uuid).toBe(second.assignment_uuid)
  const after = await req<{ chapters: { id: number }[] }>(
    'GET', '/courses/' + s.seeded.courseUuid + '/meta', s.adminToken,
  )
  expect(after.chapters).toHaveLength(before.chapters.length + 1)
  expect(after.chapters.slice(0, -1)).toEqual(before.chapters)

  const view = new AssignmentPage(page)
  await view.open(s.bareCourseUuid, first.activity_uuid.replace(/^activity_/, ''))
  const solution = page.getByText('Explanation for question one.', { exact: true })
  const correct = page.getByText('Correct', { exact: true })
  const position = (index: number) => page.getByRole('heading', { name: `Question ${index}/2` })
  const next = page.getByRole('button', { name: 'Next question' })

  for (let attempt = 1; attempt <= 2; attempt++) {
    await expect(position(1)).toBeVisible()
    await expect(solution).toHaveCount(0)
    await expect(correct).toHaveCount(0)
    await view.answerQuiz(attempt === 1 ? 'B' : 'A')
    await next.click()
    await expect(position(2)).toBeVisible()
    await view.answerQuiz('A')
    await view.answerQuiz('B')
    await view.submitForGrading()
    // Each question is worth half the grade. The second question requires both correct options.
    const expectedGrade = attempt === 1 ? 50 : 100
    await view.expectGraded(expectedGrade)
    await expect(solution).toBeVisible()
    await expect(page.getByText('Explanation for question two.', { exact: true })).toBeVisible()
    await expect(correct.first()).toBeVisible()
    const submission = await getUserSubmission(first.assignment_uuid, s.studentId, s.adminToken)
    expect(submission.submission_status).toBe('GRADED')
    expect(submission.grade).toBe(expectedGrade)
    expect(submission.attempt_number).toBe(attempt)
    if (attempt === 1) await view.retry()
  }
})
