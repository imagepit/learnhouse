import { createHash, randomUUID } from 'node:crypto'
import type { Locator, Page } from '@playwright/test'
import { test, expect } from '../../../core/fixtures'
import { req } from '../../../core/client'
import { BASE_URL } from '../../../core/instance'
import { STUDENT_STATE } from '../../../core/sharedAuth'
import { setupScenario } from '../scenario'

test.use({
  storageState: STUDENT_STATE,
  trace: 'off',
  channel: process.env.E2E_LOCAL_JUDGE0 === '1' ? 'chrome' : undefined,
})

const endpoint = 'http://127.0.0.1:2358'
const fakeKey = 'a'.repeat(48)
const token = '00000000-0000-4000-8000-000000000044'
const original = 'const input: number = Number(require("node:fs").readFileSync(0, "utf8"));\nconsole.log(input * 2);'
const recorded = '<b>42</b>\n'
const probe = 'const answer: number = 42; console.log(answer);'
const pythonProbe = 'print(42)'
const offline = 'To change the code and try it, connect to Judge0 on this computer.'
const connected = 'Connected to Judge0 on this computer. You can change the code and run it.'

function fence(id: string, output: string | null, options: { edited?: boolean; language?: string; source?: string; stdin?: string } = {}) {
  const language = options.language ?? 'typescript'
  const source = options.source ?? original
  const runtimeVersion = language === 'java' ? 'Java 21' : 'TypeScript 5.9.3'
  const stdin = options.stdin ?? '21'
  const sha256 = createHash('sha256').update(JSON.stringify([id, language, source, stdin, runtimeVersion, output])).digest('hex')
  return '```lh-exec\n' + JSON.stringify({
    id, language, source: options.edited ? source.replace('* 2', '* 3') : source, stdin, runtimeVersion, output, sha256,
  }) + '\n```'
}

async function openLesson(page: Page, markdown: string, imported = true) {
  const s = await setupScenario('lesson-exec-pair', {
    courseName: 'Lesson exercise verification',
    assignmentTitle: 'Example course fixture',
    tasks: [],
  })
  const lesson = await req<{ activity_uuid: string }>(
    'POST', `/activities/?coursechapter_id=${s.seeded.chapterId}&org_id=${s.org.id}`, s.adminToken,
    {
      name: 'Executable examples',
      chapter_id: s.seeded.chapterId,
      activity_type: 'TYPE_DYNAMIC',
      activity_sub_type: 'SUBTYPE_DYNAMIC_PAGE',
      extra_metadata: {
        reader_layout: 'sections',
        ...(imported ? { outline: { documentId: randomUUID() } } : {}),
      },
      published: true,
      content: { type: 'doc', content: [{ type: 'blockRichMarkdown', attrs: { source: markdown } }] },
    },
  )
  const url = `${BASE_URL}/course/${s.bareCourseUuid}/activity/${lesson.activity_uuid.replace('activity_', '')}`
  await page.goto(url)
  return { url, lesson, adminToken: s.adminToken }
}

function example(page: Page, id: string) {
  return page.getByRole('region', { name: `Executable example ${id}`, exact: true })
}

function parts(card: Locator) {
  return {
    code: card.getByRole('textbox', { name: 'Source code' }),
    stdin: card.getByRole('textbox', { name: 'Standard input' }),
    original: card.locator('.lh-exec-code'),
    run: card.getByRole('button', { name: 'Run', exact: true }),
    reset: card.getByRole('button', { name: 'Reset to original' }),
    recorded: card.locator('.lh-exec-recorded'),
    local: card.locator('.lh-exec-local'),
  }
}

const bar = (page: Page) => page.locator('.lh-lesson-runtime')

async function connect(page: Page, key: string | null = fakeKey) {
  page.once('dialog', dialog => key === null ? dialog.dismiss() : dialog.accept(key))
  await bar(page).getByRole('button', { name: 'Connect to local Judge0' }).click()
  page.removeAllListeners('dialog')
}

/** Every line is on screen: nothing to scroll in either direction. */
async function expectWholeCode(code: Locator) {
  await expect.poll(() => code.evaluate(element => [
    element.scrollHeight - element.clientHeight, element.scrollWidth - element.clientWidth,
  ])).toEqual([0, 0])
}

async function screenshot(card: Locator, path: string) {
  await card.evaluate(element => element.scrollIntoView({ block: 'center' }))
  await card.screenshot({ path })
}

async function mockJudge0(page: Page) {
  type Mode = 'old' | 'blocked' | 'auth' | 'unsupported' | 'offline' | 'ready' | 'compile' | 'timeout'
  let mode: Mode = 'ready'
  const sent: { language_id: number; source_code: string; stdin: string }[] = []
  await page.route(`${endpoint}/**`, async route => {
    if (mode === 'blocked') return route.abort('blockedbyclient')
    if (mode === 'offline') return route.abort('connectionrefused')
    if (mode === 'auth') return route.fulfill({ status: 403 })
    const request = route.request()
    const path = new URL(request.url()).pathname
    if (path === '/languages/74') {
      if (mode === 'unsupported') return route.fulfill({ status: 404 })
      return route.fulfill({ json: { id: 74, name: 'TypeScript (3.7.4)' } })
    }
    if (path === '/languages/62') return route.fulfill({ json: { id: 62, name: 'Java (OpenJDK 13.0.1)' } })
    if (path === '/languages/71') return route.fulfill({ json: { id: 71, name: 'Python (3.12.16)' } })
    if (path === '/submissions') {
      sent.push(request.postDataJSON())
      return route.fulfill({ status: 201, json: { token } })
    }
    if (path === `/submissions/${token}`) {
      if (mode === 'old') return route.fulfill({ json: {
        status: { id: 13, description: 'Internal Error' },
        message: btoa('This local worker supports only Python (71) and TypeScript (74).'),
      } })
      if (mode === 'compile') return route.fulfill({ json: {
        status: { id: 6, description: 'Compilation Error' }, compile_output: btoa('TS2322: Type mismatch'),
      } })
      if (mode === 'timeout') return route.fulfill({ json: { status: { id: 5, description: 'Time Limit Exceeded' } } })
      const { source_code, stdin } = sent.at(-1)!
      const code = atob(source_code)
      const value = code === probe || code === pythonProbe || code.includes('System.out.println(42)') ? 42 : Number(atob(stdin)) * (code.includes('* 3') ? 3 : 2)
      return route.fulfill({ json: { status: { id: 3, description: 'Accepted' }, stdout: btoa(`${value}\n`) } })
    }
    return route.abort()
  })
  return { sent, setMode: (next: Mode) => { mode = next } }
}

const java = 'class Main { public static void main(String[] args) {\n  int n = new java.util.Scanner(System.in).nextInt();\n  System.out.println(n * 2);\n} }'

test('shows setup instructions for a Java example on an old worker', { tag: '@imagepit' }, async ({ page }, info) => {
  const oldKey = process.env.E2E_LOCAL_JUDGE0_OLD === '1' ? process.env.E2E_LOCAL_JUDGE0_KEY : undefined
  if (!oldKey) {
    const judge = await mockJudge0(page)
    judge.setMode('old')
  }
  await openLesson(page, fence('java', '42\n', { language: 'java', source: java }))
  await connect(page, oldKey ?? fakeKey)
  await expect(bar(page)).toHaveCount(1)
  await expect(bar(page).getByRole('status')).toHaveText('This local Judge0 does not support the selected language. Run the latest setup script again.')
  const card = parts(example(page, 'java'))
  await expect(card.code).toHaveCount(0)
  await card.run.click()
  await expect(card.recorded.locator('pre')).toHaveText('42')
  await page.screenshot({ path: info.outputPath('java-old-worker.png'), fullPage: true })
})

test('edits and runs Java while JavaScript and external libraries keep their recorded output', { tag: '@imagepit' }, async ({ page }, info) => {
  const judge = await mockJudge0(page)
  await openLesson(page, [
    fence('java', '42\n', { language: 'java', source: java }),
    fence('js', '42\n', { language: 'javascript', source: 'console.log(42)' }),
    fence('lombok', '42\n', { language: 'java', source: `import lombok.Value;\n${java}` }),
  ].join('\n\n'))
  await expect(bar(page)).toHaveCount(1)
  await connect(page)
  await expect(bar(page)).toContainText(connected)
  const card = parts(example(page, 'java'))
  const edited = java.replace('* 2', '* 3')
  await card.code.fill(edited)
  await card.run.click()
  await expect(card.local.locator('pre')).toHaveText('63')
  for (const id of ['js', 'lombok']) {
    const fixed = parts(example(page, id))
    await expect(fixed.code).toHaveCount(0)
    await fixed.run.click()
    await expect(fixed.recorded.locator('pre')).toHaveText('42')
  }
  expect(judge.sent.map(item => item.language_id)).toEqual([62, 62])
  expect(judge.sent[1]).toEqual({ language_id: 62, source_code: btoa(edited), stdin: btoa('21') })
  await page.screenshot({ path: info.outputPath('java-edited.png'), fullPage: true })
})

test('shows standard input only for an example that uses it', { tag: '@imagepit' }, async ({ page }, info) => {
  const judge = await mockJudge0(page)
  const plain = 'class Main { public static void main(String[] args) { System.out.println(42); } }'
  await openLesson(page, [
    fence('plain', '42\n', { language: 'java', source: plain, stdin: '' }),
    fence('recorded-input', '42\n', { language: 'java', source: java }),
  ].join('\n\n'))
  await connect(page)
  await expect(bar(page)).toContainText(connected)
  const card = parts(example(page, 'plain'))
  await expect(parts(example(page, 'recorded-input')).stdin).toHaveValue('21')
  await expect(card.code).toHaveValue(plain)
  await expect(card.stdin).toHaveCount(0)
  await page.screenshot({ path: info.outputPath('lesson-stdin.png'), fullPage: true })
  await card.run.click()
  await expect(card.local.locator('pre')).toHaveText('42')
  expect(judge.sent.at(-1)).toEqual({ language_id: 62, source_code: btoa(plain), stdin: '' })

  await card.code.fill(java)
  await card.stdin.fill('7')
  await card.run.click()
  await expect(card.local.locator('pre')).toHaveText('14')
  await card.reset.click()
  await expect(card.stdin).toHaveCount(0)
})

test('shows every line and only the recorded result while disconnected', { tag: '@imagepit' }, async ({ page }, info) => {
  const requests: string[] = []
  page.on('request', request => {
    if (request.url().startsWith(endpoint)) requests.push(request.url())
  })
  await page.setViewportSize({ width: 390, height: 844 })
  const long = Array.from({ length: 30 }, (_, index) =>
    `console.log(${index}, "a long line that wraps on a narrow screen", ${index} * 2)`).join('\n')
  const fixture = await openLesson(page, [
    fence('recorded', recorded, { source: long }), fence('empty', ''), fence('unrecorded', null),
    fence('no-language', recorded, { language: 'ruby' }),
  ].join('\n\n'))
  const card = example(page, 'recorded')
  const { code, original: listing, run, recorded: recording } = parts(card)
  await expect(run).toBeEnabled()
  await expect(card.getByRole('button')).toHaveCount(1)
  await expect(code).toHaveCount(0)
  await expect(listing).toHaveText([long, '21'])
  await expectWholeCode(listing.first())
  await screenshot(card, info.outputPath('lesson-offline-390.png'))
  await run.focus()
  await page.keyboard.press('Enter')
  await expect(recording.locator('strong')).toHaveText('Recorded result from this lesson')
  await expect(recording.locator('pre')).toHaveText('<b>42</b>')
  await expect(recording.locator('pre b')).toHaveCount(0)
  await expect(run).toBeFocused()
  const bounds = await card.boundingBox()
  expect(bounds && bounds.x + bounds.width).toBeLessThanOrEqual(390)
  await screenshot(card, info.outputPath('lesson-recorded-390.png'))
  await page.setViewportSize({ width: 1280, height: 960 })
  await expectWholeCode(listing.first())

  const empty = parts(example(page, 'empty'))
  await empty.run.click()
  await expect(empty.recorded.getByText('(no output)', { exact: true })).toBeVisible()
  await expect(parts(example(page, 'unrecorded')).run).toBeDisabled()
  await expect(example(page, 'unrecorded').getByText('No output was recorded for this example.')).toBeVisible()
  await expect(bar(page)).toHaveCount(1)
  await expect(bar(page)).toContainText(offline)

  await req('PUT', `/activities/${fixture.lesson.activity_uuid}`, fixture.adminToken, {
    content: { type: 'doc', content: [
      { type: 'blockRichMarkdown', attrs: { source: fence('recorded', recorded, { edited: true }) } },
    ] },
  })
  await page.reload()
  await expect(card.getByText('The recorded example could not be verified.')).toBeVisible()
  await expect(run).toBeDisabled()
  await expect(recording).toHaveCount(0)

  await req('PUT', `/activities/${fixture.lesson.activity_uuid}`, fixture.adminToken, {
    content: { type: 'doc', content: [
      { type: 'blockRichMarkdown', attrs: { source: fence('no-language', recorded, { language: 'ruby' }) } },
    ] },
  })
  await page.reload()
  const unsupported = parts(example(page, 'no-language'))
  await unsupported.run.click()
  await expect(unsupported.recorded.locator('pre')).toHaveText('<b>42</b>')
  await expect(bar(page)).toHaveCount(0)
  expect(requests).toEqual([])
})

test('ordinary lessons and editor previews keep executable fences as code listings', { tag: '@imagepit' }, async ({ page }) => {
  await openLesson(page, fence('ordinary', recorded), false)
  await expect(page.locator('.lh-rich-markdown .ui-code-block')).toBeVisible()
  await expect(page.locator('.lh-exec-example, .lh-lesson-runtime')).toHaveCount(0)

  const { url } = await openLesson(page, fence('preview', recorded))
  await expect(parts(example(page, 'preview')).run).toBeEnabled()
  await page.goto(`${url}?preview=editor`)
  await expect(page.locator('.lh-rich-markdown .ui-code-block')).toBeVisible()
  await expect(page.locator('.lh-exec-example, .lh-lesson-runtime')).toHaveCount(0)
})

test('the same button runs edits while connected and shows the recording after a disconnect', { tag: '@imagepit' }, async ({ page }, info) => {
  await page.setViewportSize({ width: 1280, height: 960 })
  const judge = await mockJudge0(page)
  await openLesson(page, [
    fence('local', recorded), fence('other', recorded, { language: 'python', source: 'print(int(input()) * 2)' }),
  ].join('\n\n'))
  const card = example(page, 'local')
  const { code, stdin, original: listing, run, reset, recorded: recording, local } = parts(card)
  const other = parts(example(page, 'other'))
  const status = bar(page).getByRole('status')
  await connect(page, null)
  await expect(status).toHaveText(offline)
  expect(judge.sent).toEqual([])
  for (const [mode, message] of [
    ['blocked', /Chrome allows local connections/],
    ['auth', 'Check the local run key.'],
  ] as const) {
    judge.setMode(mode)
    await connect(page)
    await expect(status).toHaveText(message)
    await expect(code).toHaveCount(0)
  }
  await run.click()
  await expect(recording.locator('pre')).toHaveText('<b>42</b>')
  expect(judge.sent).toEqual([])

  // Only the languages this Judge0 supports become editable.
  judge.setMode('unsupported')
  await connect(page)
  await expect(status).toHaveText(/does not support the selected language/)
  await expect(other.code).toBeEditable()
  await expect(code).toHaveCount(0)
  await bar(page).getByRole('button', { name: 'Disconnect' }).click()
  await expect(other.code).toHaveCount(0)
  judge.sent.length = 0

  // One connection checks each language in the lesson and replaces the recording.
  judge.setMode('ready')
  await connect(page)
  await expect(status).toHaveText(connected)
  await expect(code).toBeEditable()
  await expect(other.code).toBeEditable()
  await expect(recording).toHaveCount(0)
  await expect(card.getByRole('button')).toHaveCount(1)
  await other.run.click()
  await expect(other.local.locator('pre')).toHaveText('42')
  expect(judge.sent.pop()).toEqual({ language_id: 71, source_code: btoa('print(int(input()) * 2)'), stdin: btoa('21') })
  expect(judge.sent.map(item => atob(item.source_code)).sort()).toEqual([probe, pythonProbe])

  const edited = original.replace('* 2', '* 3') + '\n// ' + 'a long comment '.repeat(20) + '\n'.repeat(12)
  await code.fill(edited)
  await expectWholeCode(code)
  await page.setViewportSize({ width: 390, height: 844 })
  await expectWholeCode(code)
  await page.setViewportSize({ width: 1280, height: 960 })
  await stdin.fill('7')
  await run.click()
  await expect(local.locator('strong')).toHaveText('Your run on this computer')
  await expect(local.locator('pre')).toHaveText('21')
  await expect(recording).toHaveCount(0)
  expect(judge.sent.at(-1)).toEqual({ language_id: 74, source_code: btoa(edited), stdin: btoa('7') })
  await screenshot(card, info.outputPath('lesson-local-desktop.png'))
  await stdin.fill('14')
  await expect(local).toHaveCount(0)

  // Disconnected again: the original code and its recording, never the draft.
  await bar(page).getByRole('button', { name: 'Disconnect' }).click()
  await expect(status).toHaveText(offline)
  await expect(code).toHaveCount(0)
  await expect(other.code).toHaveCount(0)
  await expect(listing).toHaveText([original, '21'])
  await expect(card.getByText('Your edits are kept. Reconnect to continue from them.')).toBeVisible()
  const sent = judge.sent.length
  await run.click()
  await expect(recording.locator('pre')).toHaveText('<b>42</b>')
  await expect(local).toHaveCount(0)
  expect(judge.sent).toHaveLength(sent)
  await screenshot(card, info.outputPath('lesson-disconnected-desktop.png'))

  await connect(page)
  await expect(code).toHaveValue(edited)
  await expect(stdin).toHaveValue('14')
  for (const [mode, message] of [
    ['compile', 'Compilation failed.'],
    ['timeout', 'Local execution reached its time limit.'],
  ] as const) {
    judge.setMode(mode)
    await run.click()
    await expect(card.getByText(message, { exact: true })).toBeVisible()
    await expect(code).toHaveValue(edited)
    await expect(recording).toHaveCount(0)
  }
  // A failed run says so instead of falling back to the recording.
  judge.setMode('offline')
  await run.click()
  await expect(card.getByText(/Could not reach the local Judge0 runtime/)).toBeVisible()
  await expect(listing).toHaveText([original, '21'])
  await expect(recording).toHaveCount(0)
  await expect(local).toHaveCount(0)

  judge.setMode('ready')
  await connect(page)
  await expect(code).toHaveValue(edited)
  await reset.click()
  await expect(code).toHaveValue(original)
  await expect(code).toBeFocused()
  await expect(stdin).toHaveValue('21')
  await expect(reset).toHaveCount(0)
})

test('keeps code and standard input in lesson memory across sections', { tag: '@imagepit' }, async ({ page }) => {
  await mockJudge0(page)
  const s = await setupScenario('lesson-exec-pair-drafts', {
    courseName: 'Draft isolation', assignmentTitle: 'Example course fixture', tasks: [],
  })
  const sections = [
    ['First example', fence('first', recorded)],
    ['Second example', fence('second', recorded)],
    ['No example', 'Plain text'],
  ].flatMap(([title, source]) => [
    { type: 'heading', attrs: { level: 2 }, content: [{ type: 'text', text: title }] },
    { type: 'blockRichMarkdown', attrs: { source } },
  ])
  const createLesson = (name: string, content: typeof sections) => req<{ activity_uuid: string }>(
    'POST', `/activities/?coursechapter_id=${s.seeded.chapterId}&org_id=${s.org.id}`, s.adminToken, {
      name, chapter_id: s.seeded.chapterId, activity_type: 'TYPE_DYNAMIC', activity_sub_type: 'SUBTYPE_DYNAMIC_PAGE',
      extra_metadata: { reader_layout: 'sections', outline: { documentId: randomUUID() } },
      published: true, content: { type: 'doc', content },
    },
  )
  const lesson = await createLesson('Draft sections', sections)
  const other = await createLesson('Other lesson', sections.slice(0, 2))
  await page.goto(`${BASE_URL}/course/${s.bareCourseUuid}/activity/${lesson.activity_uuid.replace('activity_', '')}`)

  const first = example(page, 'first')
  const { code, stdin, original: listing, run, reset, local } = parts(first)
  const edited = original.replace('* 2', '* 3')
  const next = page.locator('.lesson-section-nav').getByRole('link', { name: /Second example/ })
  await connect(page)
  await expect(code).toBeEditable()
  await code.fill(edited)
  await stdin.fill('7')

  const pollUrl = `${endpoint}/submissions/${token}*`
  let finishPoll = () => {}
  const pendingPoll = new Promise<void>(resolve => { finishPoll = resolve })
  await page.route(pollUrl, async route => {
    await pendingPoll
    await route.fulfill({ json: { status: { id: 3, description: 'Accepted' }, stdout: btoa('21\n') } })
  }, { times: 1 })
  try {
    const poll = page.waitForRequest(pollUrl)
    await run.click()
    const request = await poll
    await expect(run).toBeDisabled()
    const [failed] = await Promise.all([
      page.waitForEvent('requestfailed', { predicate: failed => failed === request, timeout: 5000 }),
      next.click(),
    ])
    expect(failed.failure()?.errorText).toBe('net::ERR_ABORTED')
  } finally {
    finishPoll()
  }
  await expect(first).toHaveCount(0)
  // The connection outlives the section, and the cancelled run does not block the next one.
  const second = parts(example(page, 'second'))
  await expect(second.code).toBeEditable()
  await expect(second.code).toHaveValue(original)
  await expect(second.stdin).toHaveValue('21')
  await second.run.click()
  await expect(second.local.locator('pre')).toHaveText('42')
  await page.locator('.lesson-section-nav').getByRole('link', { name: /No example/ }).click()
  await expect(page.getByText('Plain text')).toBeVisible()
  await expect(bar(page)).toHaveCount(0)
  await page.goBack()
  await expect(second.code).toBeEditable()
  await page.goBack()
  await expect(code).toHaveValue(edited)
  await expect(stdin).toHaveValue('7')
  await expect(code).toBeEditable()
  await expect(local).toHaveCount(0)

  await reset.click()
  await next.click()
  await expect(first).toHaveCount(0)
  await page.goBack()
  await expect(code).toHaveValue(original)
  await expect(stdin).toHaveValue('21')

  // Another lesson starts from its own original, already connected with the key kept in this tab.
  await code.fill(edited)
  await page.getByRole('button', { name: /Next.*Other lesson/i }).first().click()
  await expect(page).toHaveURL(new RegExp(`/activity/${other.activity_uuid.replace('activity_', '')}`))
  await expect(code).toBeEditable()
  await expect(code).toHaveValue(original)
  await expect(stdin).toHaveValue('21')

  // After a disconnect the key is gone, so the next lesson stays disconnected.
  await bar(page).getByRole('button', { name: 'Disconnect' }).click()
  await page.goBack()
  await expect(page).toHaveURL(new RegExp(`/activity/${lesson.activity_uuid.replace('activity_', '')}`))
  await expect(listing).toHaveText([original, '21'])
  await expect(code).toHaveCount(0)
  await expect(bar(page)).toContainText(offline)
})

test('runs edited TypeScript and preserves the draft after real Judge0 errors in Chrome', { tag: '@imagepit' }, async ({ page }, info) => {
  const key = process.env.E2E_LOCAL_JUDGE0_KEY
  test.skip(process.env.E2E_LOCAL_JUDGE0 !== '1' || !key,
    'Requires Chrome and a dedicated local TypeScript Judge0 with E2E_LOCAL_JUDGE0 and E2E_LOCAL_JUDGE0_KEY set')
  await page.setViewportSize({ width: 1280, height: 960 })
  await openLesson(page, fence('real', '42\n'))
  const card = example(page, 'real')
  const { code, run, reset, recorded: recording, local } = parts(card)
  await run.click()
  await expect(recording.locator('pre')).toHaveText('42')
  await connect(page, key)
  await expect(code).toBeEditable({ timeout: 20_000 })
  const edited = original.replace('* 2', '* 3')
  await code.fill(edited)
  await run.click()
  await expect(local.locator('pre')).toHaveText('63', { timeout: 20_000 })
  await expect(recording).toHaveCount(0)
  await screenshot(card, info.outputPath('lesson-chrome-real.png'))
  for (const [source, message] of [
    ['const invalid: number = "text";', 'Compilation failed.'],
    ['while (true) {}', 'Local execution reached its time limit.'],
  ]) {
    await code.fill(source)
    await run.click()
    await expect(card.getByText(message, { exact: true })).toBeVisible({ timeout: 20_000 })
    await expect(code).toHaveValue(source)
  }
  await bar(page).getByRole('button', { name: 'Disconnect' }).click()
  await expect(code).toHaveCount(0)
  await connect(page, key)
  await expect(code).toHaveValue('while (true) {}', { timeout: 20_000 })
  await reset.click()
  await expect(code).toHaveValue(original)
  await run.click()
  await expect(local.locator('pre')).toHaveText('42', { timeout: 20_000 })
})
