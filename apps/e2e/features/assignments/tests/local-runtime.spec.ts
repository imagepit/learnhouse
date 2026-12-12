import type { Page } from '@playwright/test'
import { test, expect } from '../../../core/fixtures'
import { apiGet } from '../../../core/client'
import { STUDENT_STATE } from '../../../core/sharedAuth'
import { TaskContents, login, getMySubmission, type TaskSpec } from '../api'
import { AssignmentPage } from '../pages/student'
import { setupScenario } from '../scenario'

test.use({
  storageState: STUDENT_STATE,
  trace: 'off',
  channel: process.env.E2E_LOCAL_JUDGE0 === '1' ? 'chrome' : undefined,
})

const endpoint = 'http://127.0.0.1:2358'
const fakeKey = 'a'.repeat(48)
const token = '00000000-0000-4000-8000-000000000043'
const publicTest = { stdin: '21', expectedStdout: '42' }
const python = 'print(int(input()) * 2)'
const typescript = 'const n: number = Number(require("node:fs").readFileSync(0, "utf8")); console.log(n * 2);'

function codeTask(title: string, languageId: number, opts: Parameters<typeof TaskContents.code>[2] = {}): TaskSpec {
  return {
    title,
    assignment_type: 'CODE',
    contents: TaskContents.code(languageId, languageId === 71 ? python : typescript, opts),
  }
}

async function openAssignment(page: Page, tasks: TaskSpec[]) {
  const scenario = await setupScenario('local-runtime', {
    courseName: 'Local runtime course', assignmentTitle: 'Local runtime assignment', tasks, autoGrading: false,
  })
  const assignment = new AssignmentPage(page)
  await assignment.open(scenario.bareCourseUuid, scenario.bareActivityUuid)
  return { assignment, scenario }
}

type Submission = { language_id: number; source_code: string; stdin: string }

async function mockJudge0(page: Page) {
  const sent: Submission[] = []
  let mode: 'auth' | 'unsupported' | 'compile' | 'ready' | 'offline' = 'ready'
  let output = '42\n'

  await page.route(`${endpoint}/**`, async route => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    if (mode === 'offline') return route.abort('connectionrefused')
    if (mode === 'auth') return route.fulfill({ status: 401 })
    if (path.startsWith('/languages/')) {
      if (mode === 'unsupported' && path === '/languages/74') return route.fulfill({ status: 404 })
      const id = Number(path.split('/').pop())
      return route.fulfill({ json: { id, name: id === 71 ? 'Python (3.8.1)' : 'TypeScript (3.7.4)' } })
    }
    if (path === '/submissions') {
      sent.push(request.postDataJSON())
      return route.fulfill({ status: 201, json: { token } })
    }
    if (path === `/submissions/${token}`) {
      const json = mode === 'compile'
        ? { status: { id: 6, description: 'Compilation Error' }, compile_output: btoa('TS2322: Type mismatch') }
        : { status: { id: 3, description: 'Accepted' }, stdout: btoa(output) }
      return route.fulfill({ json })
    }
    await route.abort()
  })

  return { sent, setMode: (value: typeof mode) => { mode = value }, setOutput: (value: string) => { output = value } }
}

test('許可された単一ファイルだけでPC実行でき、練習では成績が変わらない', { tag: '@imagepit' }, async ({ page }, testInfo) => {
  const loopback = await mockJudge0(page)
  const { assignment, scenario } = await openAssignment(page, [
    codeTask('Allowed TypeScript', 74, { publicTest }),
    codeTask('PC run disabled', 74, { publicTest, local: false }),
    codeTask('Only hidden tests', 74),
    codeTask('Must pass before save', 74, { publicTest, requirePass: true }),
    codeTask('No practice permitted', 74, { publicTest, allowRun: false }),
    codeTask('Unsupported JavaScript', 63, { publicTest }),
  ])
  const studentToken = await login(scenario.student.email, scenario.student.password)
  const submissions = () => apiGet(`/assignments/${scenario.seeded.assignmentUuid}/submissions/me`, studentToken)
  const before = await submissions()
  await expect(assignment.localConnect()).toHaveCount(1)
  expect(loopback.sent).toEqual([])
  await page.screenshot({ path: testInfo.outputPath('before-connection.png'), fullPage: true })

  await assignment.connectLocal(fakeKey)
  await expect(page.getByText('Local language runtime is ready.', { exact: true })).toBeVisible()
  expect(loopback.sent).toEqual([{ language_id: 74, source_code: btoa('const answer: number = 42; console.log(answer);'), stdin: '' }])

  // The three other Run Tests buttons belong to tasks that use server-side practice.
  const practice = page.getByRole('button', { name: 'Disconnect' }).locator('..')
  loopback.setOutput('41\n')
  await practice.getByRole('button', { name: 'Run Tests' }).click()
  await assignment.expectLocalOutput('41')
  await expect(page.getByText('The output did not match the expected result.', { exact: true })).toBeVisible()
  loopback.setOutput('42\n')
  await practice.getByRole('button', { name: 'Run Tests' }).click()
  await assignment.expectLocalOutput('42')
  const publicSubmission = { language_id: 74, source_code: btoa(typescript), stdin: btoa(publicTest.stdin) }
  expect(loopback.sent.slice(1)).toEqual([publicSubmission, publicSubmission])
  expect(await submissions()).toEqual(before)
  await page.screenshot({ path: testInfo.outputPath('after-practice.png'), fullPage: true })

  await practice.getByRole('button', { name: 'Disconnect' }).click()
  await expect(assignment.localConnect()).toHaveCount(1)
  await expect(page.getByText('Local language runtime is ready.', { exact: true })).toHaveCount(0)
})

test('接続拒否、Pythonのみの環境、コンパイル不能を区別し、切断中も正式に提出できる', { tag: '@imagepit' }, async ({ page }) => {
  const loopback = await mockJudge0(page)
  const { assignment, scenario } = await openAssignment(page, [codeTask('TypeScript', 74, { publicTest })])
  loopback.setMode('auth')
  await assignment.connectLocal(fakeKey)
  await expect(page.getByText('Check the local run key.', { exact: true })).toBeVisible()
  expect(loopback.sent).toEqual([])

  loopback.setMode('unsupported')
  await assignment.connectLocal(fakeKey)
  await expect(page.getByText('This local Judge0 does not support the selected language.', { exact: true })).toBeVisible()
  expect(loopback.sent).toEqual([])

  loopback.setMode('compile')
  await assignment.localConnect().click()
  await expect(page.getByText('Compilation failed.', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Run Tests', exact: true })).toHaveCount(0)

  loopback.setMode('ready')
  await assignment.localConnect().click()
  await expect(page.getByText('Local language runtime is ready.', { exact: true })).toBeVisible()
  loopback.setMode('offline')
  await assignment.runCodeTests()
  await expect(page.getByText(/Could not reach the local Judge0 runtime/)).toBeVisible()
  await assignment.submitForGrading()
  const studentToken = await login(scenario.student.email, scenario.student.password)
  expect((await getMySubmission(scenario.seeded.assignmentUuid, studentToken)).submission_status).toBe('SUBMITTED')
})

test('実機のPythonとTypeScriptで公開テストとエラーを確認する', { tag: '@imagepit' }, async ({ page }) => {
  test.skip(process.env.E2E_LOCAL_JUDGE0 !== '1' || !process.env.E2E_LOCAL_JUDGE0_KEY,
    'Apple Silicon と OrbStack の専用 Judge0 を構成し、E2E_LOCAL_JUDGE0 と実行キーを設定した場合に実行する')
  const key = process.env.E2E_LOCAL_JUDGE0_KEY!

  for (const [language, id] of [['Python', 71], ['TypeScript', 74]] as const) {
    const { assignment } = await openAssignment(page, [codeTask(language, id, { publicTest })])
    await assignment.connectLocal(key)
    await expect(page.getByText('Local language runtime is ready.', { exact: true })).toBeVisible()
    await assignment.runCodeTests()
    await assignment.expectLocalOutput('42')
    await assignment.editCode(id === 71 ? 'print(41)' : 'console.log(41);')
    await assignment.runCodeTests()
    await assignment.expectLocalOutput('41')
    await expect(page.getByText('The output did not match the expected result.', { exact: true })).toBeVisible()

    if (id === 74) {
      for (const [source, message] of [
        ['const answer: number = "wrong";', 'Compilation failed.'],
        ['throw new Error("example");', 'The program failed at runtime.'],
        ['while (true) {}', 'Local execution reached its time limit.'],
      ]) {
        await assignment.editCode(source)
        await assignment.runCodeTests()
        await expect(page.getByText(message, { exact: true })).toBeVisible()
      }
    }
    await page.getByRole('button', { name: 'Disconnect' }).click()
  }
})
