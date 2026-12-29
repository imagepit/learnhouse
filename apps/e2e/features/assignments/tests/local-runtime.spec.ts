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

const compiled = [
  {
    language: 'Java', id: 62,
    source: 'class Main { public static void main(String[] args) { int n = new java.util.Scanner(System.in).nextInt(); System.out.println(n * 2); } }',
    typeError: 'class Main { public static void main(String[] args) { int 答え = "違います"; } }',
    runtimeError: 'class Main { public static void main(String[] args) { throw new RuntimeException(); } }',
    loop: 'class Main { public static void main(String[] args) { while (true) {} } }',
    network: 'class Main { public static void main(String[] args) throws Exception { new java.net.Socket("1.1.1.1", 443); } }',
  },
  {
    language: 'Go', id: 60,
    source: 'package main\nimport "fmt"\nfunc main() { var n int; fmt.Scan(&n); fmt.Println(n * 2) }',
    typeError: 'package main\nfunc main() { var x int = "wrong"; _ = x }',
    runtimeError: 'package main\nfunc main() { panic("example") }',
    loop: 'package main\nfunc main() { for {} }',
    network: 'package main\nimport "net"\nfunc main() { if _, err := net.Dial("tcp", "1.1.1.1:443"); err != nil { panic(err) } }',
  },
  {
    language: 'Rust', id: 73,
    source: 'fn main() { let mut s = String::new(); std::io::stdin().read_line(&mut s).unwrap(); let n: i32 = s.trim().parse().unwrap(); println!("{}", n * 2); }',
    typeError: 'fn main() { let x: i32 = "wrong"; }',
    runtimeError: 'fn main() { panic!("example"); }',
    loop: 'fn main() { loop { std::hint::spin_loop() } }',
    network: 'fn main() { std::net::TcpStream::connect("1.1.1.1:443").unwrap(); }',
  },
  {
    language: 'C#', id: 51,
    source: 'using System; class Program { static void Main() { int n = int.Parse(Console.ReadLine()); Console.WriteLine(n * 2); } }',
    typeError: 'int x = "wrong";',
    runtimeError: 'throw new System.Exception("example");',
    loop: 'while (true) {}',
    network: 'new System.Net.Sockets.TcpClient("1.1.1.1", 443);',
  },
]

function codeTask(title: string, languageId: number, opts: Parameters<typeof TaskContents.code>[2] = {}): TaskSpec {
  return {
    title,
    assignment_type: 'CODE',
    contents: TaskContents.code(languageId, languageId === 71 ? python : compiled.find(item => item.id === languageId)?.source ?? typescript, opts),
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
  let mode: 'auth' | 'unsupported' | 'compile' | 'ready' | 'offline' | 'pending' = 'ready'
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
      if (mode === 'pending') return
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
  await expect(page.getByText('This local Judge0 does not support the selected language. Run the latest setup script again.', { exact: true })).toBeVisible()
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

test('片方を切断すると同じタブの両方の接続と進行中の実行が解除される', { tag: '@imagepit' }, async ({ page }) => {
  const loopback = await mockJudge0(page)
  const { assignment } = await openAssignment(page, [
    codeTask('Python', 71, { publicTest }),
    codeTask('TypeScript', 74, { publicTest }),
  ])

  page.once('dialog', dialog => dialog.accept(fakeKey))
  await assignment.localConnect().first().click()
  const ready = page.getByText('Local language runtime is ready.', { exact: true })
  await expect(ready).toHaveCount(1)
  await assignment.localConnect().click()
  await expect(ready).toHaveCount(2)

  const disconnect = page.getByRole('button', { name: 'Disconnect', exact: true })
  const run = page.getByRole('button', { name: 'Run Tests', exact: true })
  loopback.setMode('pending')
  const [poll] = await Promise.all([
    page.waitForRequest(request => request.url().startsWith(`${endpoint}/submissions/${token}?`)),
    run.last().click(),
  ])
  await Promise.all([
    page.waitForEvent('requestfailed', { predicate: request => request === poll, timeout: 5_000 }),
    disconnect.first().click(),
  ])

  await expect(ready).toHaveCount(0)
  await expect(disconnect).toHaveCount(0)
  await expect(run).toHaveCount(0)
  await expect(assignment.localConnect()).toHaveCount(2)
  await expect(assignment.localConnect().last()).toBeEnabled()
  expect(await page.evaluate(() => sessionStorage.getItem('learnhouse.localJudge0.key') === null)).toBe(true)
  expect(loopback.sent.map(submission => submission.language_id)).toEqual([71, 74, 74])

  loopback.setMode('ready')
  let prompted = false
  page.once('dialog', dialog => {
    prompted = true
    return dialog.accept(fakeKey)
  })
  await assignment.localConnect().last().click()
  await expect(ready).toHaveCount(1)
  await expect(assignment.localConnect()).toHaveCount(1)
  expect(prompted).toBe(true)
  await assignment.runCodeTests()
  await assignment.expectLocalOutput('42')
})

test('実機のPythonとTypeScriptで公開テストとエラーを確認する', { tag: '@imagepit' }, async ({ page }) => {
  test.skip(process.env.E2E_LOCAL_JUDGE0 !== '1' || !process.env.E2E_LOCAL_JUDGE0_KEY,
    'Apple Silicon と Docker Desktop または OrbStack の専用 Judge0 を構成し、E2E_LOCAL_JUDGE0 と実行キーを設定した場合に実行する')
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

for (const { language, id, source, typeError, runtimeError, loop } of compiled) {
  test(`実機の${language}で正常出力・不一致・コンパイル失敗・実行時エラー・時間切れを区別する`, { tag: '@imagepit' }, async ({ page }, info) => {
    const key = process.env.E2E_LOCAL_JUDGE0_KEY
    test.skip(process.env.E2E_LOCAL_JUDGE0 !== '1' || !key, 'Requires the local Judge0 worker')
    const { assignment } = await openAssignment(page, [codeTask(language, id, { publicTest })])
    await assignment.connectLocal(key!)
    await expect(page.getByText('Local language runtime is ready.', { exact: true })).toBeVisible()
    await assignment.runCodeTests()
    await assignment.expectLocalOutput('42')
    const capture = (name: string) => page.screenshot({ path: info.outputPath(`local-${id}-${name}.png`), fullPage: true })
    await capture('success')
    await assignment.editCode(source.replace('n * 2', 'n * 2 - 1'))
    await assignment.runCodeTests()
    await assignment.expectLocalOutput('41')
    await expect(page.getByText('The output did not match the expected result.', { exact: true })).toBeVisible()
    await capture('mismatch')
    if (id === 62) {
      await assignment.editCode('class Main { public static void main(String[] args) { System.out.println("日本語の出力"); } }')
      await assignment.runCodeTests()
      await assignment.expectLocalOutput('日本語の出力')
      await capture('utf8')
    }
    for (const [name, code, message] of [
      ['compile', typeError, 'Compilation failed.'],
      ['runtime', runtimeError, 'The program failed at runtime.'],
      ['timeout', loop, 'Local execution reached its time limit.'],
    ]) {
      await assignment.editCode(code)
      await assignment.runCodeTests()
      await expect(page.getByText(message, { exact: true })).toBeVisible({ timeout: 21_000 })
      if (id === 62 && name === 'compile') await expect(page.locator('code').filter({ hasText: 'int 答え = "違います"' })).toBeVisible()
      await capture(name)
    }
  })
}

test('実機のAPIから上限を指定しても言語ごとの実行制限が適用される', { tag: '@imagepit' }, async () => {
  test.skip(process.env.E2E_LOCAL_JUDGE0 !== '1' || !process.env.E2E_LOCAL_JUDGE0_KEY,
    '実機のJudge0を起動し、E2E_LOCAL_JUDGE0 と実行キーを設定した場合に実行する')
  test.setTimeout(180_000)
  const headers = { 'X-Auth-Token': process.env.E2E_LOCAL_JUDGE0_KEY!, 'Content-Type': 'application/json' }

  function submit(language_id: number, source_code: string, limits: Record<string, number>) {
    return fetch(`${endpoint}/submissions?wait=false`, {
      method: 'POST', headers, body: JSON.stringify({ language_id, source_code, ...limits }),
    })
  }

  type Result = { status: { id: number }; time: string | null; wall_time: string | null; message: string | null; stderr: string | null }
  async function result(languageId: number, source: string, limits: Record<string, number> = {}) {
    const response = await submit(languageId, source, limits)
    expect(response.status).toBe(201)
    const { token } = await response.json() as { token: string }
    let finished: Result | undefined
    await expect.poll(async () => {
      const poll = await fetch(`${endpoint}/submissions/${token}?fields=status,time,wall_time,message,stderr`, { headers })
      expect(poll.status).toBe(200)
      const data = await poll.json() as Result
      if (data.status.id > 2) finished = data
      return data.status.id
    }, { timeout: 20_000 }).toBeGreaterThan(2)
    return finished!
  }

  const aboveLimit = await submit(74, 'console.log(42);', { cpu_time_limit: 5, wall_time_limit: 8 })
  expect(aboveLimit.status).toBe(422)
  expect(await aboveLimit.json()).toMatchObject({ cpu_time_limit: expect.any(Array), wall_time_limit: expect.any(Array) })

  const cpu = await result(74, 'while (true) {}', { cpu_time_limit: 2, cpu_extra_time: 5 })
  expect(cpu.status.id).toBe(5)
  expect(Number(cpu.time)).toBeGreaterThanOrEqual(2)
  expect(Number(cpu.time)).toBeLessThan(2.4)

  const zeroCpu = await result(74, 'while (true) {}', { cpu_time_limit: 0, cpu_extra_time: 5 })
  expect(zeroCpu.status.id).toBe(5)
  expect(Number(zeroCpu.time)).toBeGreaterThan(0)
  expect(Number(zeroCpu.time)).toBeLessThan(0.5)

  const wall = await result(74, 'setTimeout(() => console.log(42), 8000);', { wall_time_limit: 4 })
  expect(wall.status.id).toBe(5)
  expect(Number(wall.wall_time)).toBeGreaterThanOrEqual(4)
  expect(Number(wall.wall_time)).toBeLessThan(4.5)

  const python = await result(71, 'while True: pass', { cpu_time_limit: 2, cpu_extra_time: 0 })
  expect(python.status.id).toBe(5)
  expect(Number(python.time)).toBeGreaterThanOrEqual(1)
  expect(Number(python.time)).toBeLessThan(1.4)

  for (const { language, id, loop, network } of compiled) {
    const timed = await result(id, loop, { cpu_time_limit: 2, cpu_extra_time: 5 })
    expect(timed.status.id, language).toBe(5)
    expect(Number(timed.time), language).toBeGreaterThanOrEqual(2)
    expect(Number(timed.time), language).toBeLessThan(2.4)
    const blocked = await result(id, network)
    expect([7, 8, 9, 10, 11, 12], language).toContain(blocked.status.id)
    expect(blocked.stderr, language).toMatch(/network (?:is )?unreachable|networkunreachable/i)
    console.log(`${language}: CPU ${timed.time}s, wall ${timed.wall_time}s, network status ${blocked.status.id}`)
  }

  // Go reserves about 700 MiB at startup and fails intermittently with the 1,024,000 KiB limit.
  const goLimit = await result(60, 'package main\nimport ("os"; "syscall")\nfunc main() { var r syscall.Rlimit; if syscall.Getrlimit(syscall.RLIMIT_AS, &r) != nil || r.Cur != 2048000*1024 { os.Exit(1) } }', { memory_limit: 1024000 })
  expect(goLimit.status.id).toBe(3)

  const h2 = await result(62, 'class Main { public static void main(String[] args) throws Exception { try (var c = java.sql.DriverManager.getConnection("jdbc:h2:mem:check"); var r = c.createStatement().executeQuery("SELECT 42")) { r.next(); if (r.getInt(1) != 42) System.exit(1); } } }')
  expect(h2.status.id, h2.stderr ?? '').toBe(3)

  const unsupported = await result(50, 'int main(void) { return 0; }')
  expect(unsupported).toMatchObject({
    status: { id: 13 }, time: null, wall_time: null,
    message: 'This local worker supports only Python (71), TypeScript (74), Java (62), Go (60), Rust (73) and C# (51).',
  })
})
