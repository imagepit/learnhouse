import { createHash, randomUUID } from 'node:crypto'
import type { Browser, Page, TestInfo } from '@playwright/test'
import { expect, test } from '../../../core/fixtures'
import { req } from '../../../core/client'
import { ADMIN_STATE, STUDENT_STATE, sharedStudent } from '../../../core/sharedAuth'
import { getMySubmission, login } from '../api'
import { TeacherSubmissionsPage } from '../pages/teacher'
import { setupScenario } from '../scenario'

test.use({ trace: 'off', video: 'off', viewport: { width: 1920, height: 1080 } })

const source = 'const text: string = require("node:fs").readFileSync(0, "utf8"); console.log(text)'
const stdin = 'Hello 教材'
const practiceInput = 'Hello 練習'
const output = stdin + '\n'
const lessonTitle = '第10章　型を指定して標準入力を読み取る'
const instructions = '空欄に型を入力してください。'

async function createCourse() {
  const s = await setupScenario('learner-language', {
    courseName: 'TypeScript基礎', assignmentTitle: '第12章　コードを完成させる',
    autoGrading: true, allowRetries: true,
    tasks: [{
      title: instructions, assignment_type: 'CODE',
      contents: {
        format: 'code_blanks', language_id: 9999, run_on_student_pc: true,
        template: source.replace(': string', ': {{type}}'),
        blanks: [{ id: 'type', mode: 'behavior' }],
        test_cases: [{ id: 'text', stdin, expectedStdout: stdin }],
      },
    }],
  })
  const id = 'demo'
  const language = 'typescript'
  const runtimeVersion = 'TypeScript 5.9.3'
  const sha256 = createHash('sha256').update(JSON.stringify([id, language, source, stdin, runtimeVersion, output])).digest('hex')
  const fence = '```lh-exec\n' + JSON.stringify({ id, language, source, stdin, runtimeVersion, output, sha256 }) + '\n```'
  const { chapterId } = s.seeded
  const lesson = await req<{ activity_uuid: string }>('POST', `/activities/?coursechapter_id=${chapterId}&org_id=${s.org.id}`, s.adminToken, {
    name: lessonTitle, chapter_id: chapterId, published: true,
    activity_type: 'TYPE_DYNAMIC', activity_sub_type: 'SUBTYPE_DYNAMIC_PAGE',
    extra_metadata: { reader_layout: 'sections', outline: { documentId: randomUUID() } },
    content: { type: 'doc', content: [{ type: 'blockRichMarkdown', attrs: { source: fence } }] },
  })
  const root = `/course/${s.bareCourseUuid}/activity/`
  return { ...s, lesson: root + lesson.activity_uuid.replace(/^activity_/, ''), exercise: root + s.bareActivityUuid, end: root + 'end' }
}

async function chooseLanguage(page: Page, locale: 'ja' | 'en') {
  await page.getByRole('button', { name: new RegExp(sharedStudent().username, 'i') }).click()
  await page.getByRole('menuitem', { name: /^(Language|言語)$/ }).hover()
  await page.getByRole('menuitem', { name: locale === 'ja' ? /日本語/ : /English/ }).click()
  await expect(page.locator('html')).toHaveAttribute('lang', locale)
}

async function loginWithLanguage(page: Page, locale: 'ja' | 'en') {
  const ja = locale === 'ja'
  const student = sharedStudent()
  await page.goto('/login')
  await page.getByRole('button', { name: 'EN', exact: true }).click()
  await page.getByRole('menuitem', { name: ja ? /日本語/ : /English/ }).click()
  await page.getByRole('textbox', { name: ja ? 'メールアドレス' : 'Email' }).fill(student.email)
  await page.getByRole('textbox', { name: ja ? 'パスワード' : 'Password' }).fill(student.password)
  await page.getByRole('button', { name: ja ? 'ログイン' : 'Login', exact: true }).click()
  await page.waitForURL(url => !url.pathname.startsWith('/login'))
  await expect(page.getByRole('button', { name: new RegExp(student.username, 'i') })).toBeVisible()
}

test('an explicit language choice survives login and switches on the same Japanese lesson', { tag: '@imagepit' }, async ({ page }) => {
  const s = await createCourse()
  await loginWithLanguage(page, 'ja')
  await page.goto(s.lesson)
  await expect(page.getByRole('button', { name: '実行例を再生' })).toBeEnabled()
  for (const locale of ['en', 'ja'] as const) {
    const replay = page.getByRole('button', { name: locale === 'ja' ? '実行例を再生' : 'Replay recorded example' })
    await chooseLanguage(page, locale)
    await expect(replay).toBeEnabled()
    await page.reload()
    await expect(replay).toBeEnabled()
    await expect(page.getByRole('heading', { name: lessonTitle, exact: true }).first()).toBeVisible()
    await expect(page.getByRole('textbox', { name: locale === 'ja' ? 'ソースコード' : 'Source code' })).toHaveValue(source)
    await expect(page.getByRole('textbox', { name: locale === 'ja' ? '標準入力' : 'Standard input' })).toHaveValue(stdin)
  }
})

test.describe('first language choice after login', () => {
  // The shared student signed in without touching the login language switcher.
  test.use({ storageState: STUDENT_STATE })

  test('the profile menu keeps the first language choice on reload', { tag: '@imagepit' }, async ({ page }) => {
    const s = await createCourse()
    await page.goto(s.lesson)
    await expect(page.getByRole('button', { name: 'Replay recorded example' })).toBeEnabled()
    await chooseLanguage(page, 'ja')
    const replay = page.getByRole('button', { name: '実行例を再生' })
    await expect(replay).toBeEnabled()
    await page.reload()
    await expect(replay).toBeEnabled()
    await expect(page.getByRole('textbox', { name: 'ソースコード' })).toHaveValue(source)
  })

  test('the mobile menu keeps the first language choice on reload', { tag: '@imagepit' }, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    await page.goto('/courses')
    await page.getByRole('navigation', { name: 'Main', exact: true }).getByRole('button', { name: 'More' }).click()
    const sheet = page.getByRole('dialog')
    await sheet.getByRole('button', { name: /^Language/ }).click()
    await sheet.getByRole('button', { name: '日本語', exact: true }).click()
    await expect(sheet.getByRole('button', { name: /^言語/ })).toBeVisible()
    await page.reload()
    const tabs = page.getByRole('navigation', { name: 'メイン', exact: true })
    await tabs.getByRole('button', { name: 'もっと見る' }).click()
    await expect(sheet.getByRole('button', { name: /^言語/ })).toBeVisible()
  })
})

// Mock only the learner's loopback client. The course, drafts and submission use the real API.
async function mockLocalRun(page: Page) {
  const token = '00000000-0000-4000-8000-000000000055'
  let probe = true
  await page.route('http://127.0.0.1:2358/**', async route => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    if (path === '/languages/74') return route.fulfill({ json: { id: 74, name: 'TypeScript (5.9.3)' } })
    if (path === '/submissions') {
      const data = request.postDataJSON()
      probe = !data.stdin
      if (!probe) {
        expect(Buffer.from(data.source_code, 'base64').toString()).toBe(source)
        expect(Buffer.from(data.stdin, 'base64').toString()).toBe(practiceInput)
      }
      return route.fulfill({ status: 201, json: { token } })
    }
    if (path === '/submissions/' + token) return route.fulfill({ json: {
      status: { id: 3, description: 'Accepted' }, stdout: Buffer.from(probe ? '42\n' : practiceInput + '\n').toString('base64'),
    } })
    return route.abort()
  })
}

async function checkLearnerFlow(page: Page, browser: Browser, info: TestInfo, locale: 'ja' | 'en') {
  const ja = locale === 'ja'
  const s = await createCourse()
  const token = await login(s.student.email, s.student.password)
  const { assignmentUuid, taskUuids } = s.seeded
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  await mockLocalRun(page)
  await loginWithLanguage(page, locale)
  await page.goto(s.lesson)
  await button(ja ? '実行例を再生' : 'Replay recorded example').click()
  const recorded = page.locator('.lh-exec-recorded')
  await expect(recorded.locator('strong')).toHaveText(ja ? '教材原本の収録出力' : 'Recorded output from the original example')
  await expect(recorded.locator('pre')).toHaveText(stdin)
  const connect = button(ja ? 'このPCのJudge0に接続' : 'Connect to local Judge0')
  page.once('dialog', dialog => dialog.accept('a'.repeat(48)))
  await connect.click()
  const status = page.locator('.lh-exec-status')
  await expect(status).toHaveText(ja ? 'このPCで選択した言語を実行できます。' : 'Local language runtime is ready.')
  await page.getByRole('textbox', { name: ja ? '標準入力' : 'Standard input' }).fill(practiceInput)
  await button(ja ? 'このPCで実行' : 'Run on this computer').click()
  const local = page.locator('.lh-exec-local')
  await expect(local.locator('strong')).toHaveText(ja ? 'このPCでの実行結果' : 'Your run on this computer')
  await expect(local.locator('pre')).toHaveText(practiceInput)
  await expect(recorded.locator('pre').first()).toHaveText(stdin)
  await page.locator('.lh-exec-example').screenshot({ path: info.outputPath('example.png') })
  await button(ja ? '切断' : 'Disconnect').click()
  await expect(connect).toBeEnabled()
  await expect(status).toHaveText(ja ? '実行環境に未接続です。コードは読み取り専用です。' : 'Local runtime is disconnected. The code is read-only.')
  const complete = page.getByRole('checkbox', { name: ja ? '完了にする' : 'Mark as complete' }).first()
  await complete.click()
  await page.getByRole('link', { name: ja ? /^続ける/ : /^Continue:/ }).click()
  await expect(page).toHaveURL(new RegExp(s.exercise + '$'))
  const blank = page.getByRole('textbox', { name: ja ? '空欄 type' : 'Blank type' })
  await expect(blank).toBeEditable()
  const drafts = `/assignments/${assignmentUuid}/tasks/${taskUuids[0]}/submissions`
  let release!: () => void
  const hold = new Promise<void>(resolve => { release = resolve })
  await page.route('**' + drafts, async route => {
    if (route.request().method() === 'PUT') await hold
    await route.continue()
  })
  try {
    await blank.fill('string')
    await expect(page.getByText(ja ? '未保存の変更' : 'Unsaved changes', { exact: true })).toBeVisible()
    await expect(page.getByText(ja ? '保存中…' : 'Saving…', { exact: true })).toBeVisible()
  } finally {
    release()
  }
  await expect(page.getByText(ja ? '保存済み' : 'Saved', { exact: true })).toBeVisible()
  await page.locator('main').getByRole('button', { name: ja ? /^採点を依頼/ : /^Submit for grading/ }).first().click()
  const submit = button(ja ? '課題を提出' : 'Submit Assignment')
  await expect(submit).toBeVisible()
  await submit.click()
  await expect(page.getByText(ja ? '採点待ち' : 'Grading in progress', { exact: true }).first()).toBeVisible()
  await expect(blank).toHaveValue('string')
  expect((await getMySubmission(assignmentUuid, token)).submission_status).toBe('SUBMITTED')
  await page.screenshot({ path: info.outputPath('submitted.png'), fullPage: true })
  await expect(page.getByRole('status').filter({ hasText: ja ? '採点サーバー' : 'grading server' }))
    .toContainText(ja ? '提出を受け付けました。講師の採点をお待ちください。' : 'Your submission was received. Please wait for your instructor to grade it.')

  await page.goto(s.end)
  await expect(page.getByText(ja ? 'コースを修了しました' : 'Course completed', { exact: true }).first()).toBeVisible()
  const card = page.getByRole('region', { name: ja ? '課題の採点状況' : 'Assignment grading' })
  await expect(card).toContainText(ja ? '採点待ち 1件' : '1 assignment awaiting grading')
  await card.getByRole('link').click()
  await expect(blank).toHaveValue('string')
  if (ja) {
    await chooseLanguage(page, 'en')
    await expect(page.getByRole('textbox', { name: 'Blank type' })).toHaveValue('string')
    await chooseLanguage(page, 'ja')
    await page.reload()
    await expect(blank).toHaveValue('string')
  }
  const teacher = await browser.newContext({ storageState: ADMIN_STATE })
  try {
    const submissions = new TeacherSubmissionsPage(await teacher.newPage())
    await submissions.open(s.bareAssignmentUuid)
    const modal = await submissions.evaluateFirst()
    await modal.gradeFirstTask('Half')
    await modal.finalizeAndComplete()
  } finally {
    await teacher.close()
  }
  await page.reload()
  const retry = ja ? 'もう一度試す' : 'Try again'
  await button(retry).first().click()
  await page.getByRole('dialog').getByRole('button', { name: retry }).click()
  await expect(blank).toBeEditable()
  await expect(blank).toHaveValue('')
}

test.describe('learner guidance', () => {
  test('Japanese guidance from replay to retry preserves learner input', { tag: '@imagepit' }, async ({ page, browser }, info) => {
    await checkLearnerFlow(page, browser, info, 'ja')
  })

  test('English guidance from replay to retry preserves learner input', { tag: '@imagepit' }, async ({ page, browser }, info) => {
    await checkLearnerFlow(page, browser, info, 'en')
  })
})
