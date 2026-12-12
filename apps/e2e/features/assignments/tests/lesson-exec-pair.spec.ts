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

function fence(id: string, output: string | null, options: { edited?: boolean; language?: string } = {}) {
  const language = options.language ?? 'typescript'
  const runtimeVersion = 'TypeScript 5.9.3'
  const stdin = '21'
  const sha256 = createHash('sha256').update(JSON.stringify([id, language, original, stdin, runtimeVersion, output])).digest('hex')
  return '```lh-exec\n' + JSON.stringify({
    id, language, source: options.edited ? original.replace('* 2', '* 3') : original, stdin, runtimeVersion, output, sha256,
  }) + '\n```'
}

async function openLesson(page: Page, markdown: string, imported = true) {
  const s = await setupScenario('lesson-exec-pair', {
    courseName: 'TypeScript exercise verification',
    assignmentTitle: 'Example course fixture',
    tasks: [],
  })
  const lesson = await req<{ activity_uuid: string }>(
    'POST', `/activities/?coursechapter_id=${s.seeded.chapterId}&org_id=${s.org.id}`, s.adminToken,
    {
      name: 'TypeScript examples',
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

async function connect(page: Page, card: Locator, key: string | null = fakeKey) {
  page.once('dialog', dialog => key === null ? dialog.dismiss() : dialog.accept(key))
  await card.getByRole('button', { name: 'Connect to local Judge0' }).click()
  page.removeAllListeners('dialog')
}

async function screenshot(card: Locator, path: string) {
  await card.evaluate(element => element.scrollIntoView({ block: 'center' }))
  await card.screenshot({ path })
}

async function mockJudge0(page: Page) {
  type Mode = 'blocked' | 'auth' | 'unsupported' | 'offline' | 'ready' | 'compile' | 'timeout'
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
    if (path === '/submissions') {
      sent.push(request.postDataJSON())
      return route.fulfill({ status: 201, json: { token } })
    }
    if (path === `/submissions/${token}`) {
      if (mode === 'compile') return route.fulfill({ json: {
        status: { id: 6, description: 'Compilation Error' }, compile_output: btoa('TS2322: Type mismatch'),
      } })
      if (mode === 'timeout') return route.fulfill({ json: { status: { id: 5, description: 'Time Limit Exceeded' } } })
      const { source_code, stdin } = sent.at(-1)!
      const code = atob(source_code)
      const value = code === probe ? 42 : Number(atob(stdin)) * (code.includes('* 3') ? 3 : 2)
      return route.fulfill({ json: { status: { id: 3, description: 'Accepted' }, stdout: btoa(`${value}\n`) } })
    }
    return route.abort()
  })
  return { sent, setMode: (next: Mode) => { mode = next } }
}

test('replays only verified recorded text at 390px without requesting Judge0', { tag: '@imagepit' }, async ({ page }, info) => {
  const requests: string[] = []
  page.on('request', request => {
    if (request.url().startsWith(endpoint)) requests.push(request.url())
  })
  await page.setViewportSize({ width: 390, height: 844 })
  const fixture = await openLesson(page, [
    fence('recorded', recorded), fence('empty', ''), fence('unrecorded', null), fence('no-language', null, { language: 'ruby' }),
  ].join('\n\n'))
  const card = example(page, 'recorded')
  const replay = card.getByRole('button', { name: 'Replay recorded example' })
  await expect(card.getByRole('textbox', { name: 'Source code' })).toHaveAttribute('readonly')
  await expect(replay).toBeEnabled()
  await screenshot(card, info.outputPath('lesson-offline-390.png'))
  await replay.focus()
  await page.keyboard.press('Enter')
  await expect(card.locator('.lh-exec-recorded > pre')).toHaveText('<b>42</b>')
  await expect(card.locator('.lh-exec-recorded > pre b')).toHaveCount(0)
  const bounds = await card.boundingBox()
  expect(bounds && bounds.x + bounds.width).toBeLessThanOrEqual(390)
  await screenshot(card, info.outputPath('lesson-replay-390.png'))

  const empty = example(page, 'empty')
  await empty.getByRole('button', { name: 'Replay recorded example' }).click()
  await expect(empty.getByText('(no output)', { exact: true })).toBeVisible()
  await expect(example(page, 'unrecorded').getByRole('button', { name: 'Replay recorded example' })).toBeDisabled()
  await expect(example(page, 'no-language').getByRole('button', { name: 'Connect to local Judge0' })).toHaveCount(0)

  await req('PUT', `/activities/${fixture.lesson.activity_uuid}`, fixture.adminToken, {
    content: { type: 'doc', content: [
      { type: 'blockRichMarkdown', attrs: { source: fence('recorded', recorded, { edited: true }) } },
    ] },
  })
  await page.reload()
  await expect(card.getByText('The recorded example could not be verified.')).toBeVisible()
  await expect(replay).toBeDisabled()
  await expect(card.locator('.lh-exec-recorded')).toHaveCount(0)
  expect(requests).toEqual([])
})

test('ordinary lessons and editor previews keep executable fences as code listings', { tag: '@imagepit' }, async ({ page }) => {
  await openLesson(page, fence('ordinary', recorded), false)
  await expect(page.locator('.lh-rich-markdown .ui-code-block')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Replay recorded example' })).toHaveCount(0)

  const { url } = await openLesson(page, fence('preview', recorded))
  await expect(example(page, 'preview').getByRole('button', { name: 'Replay recorded example' })).toBeEnabled()
  await page.goto(`${url}?preview=editor`)
  await expect(page.locator('.lh-rich-markdown .ui-code-block')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Replay recorded example' })).toHaveCount(0)
})

test('keeps edits through permission refusal, unsupported runtime, disconnect and execution errors', { tag: '@imagepit' }, async ({ page }, info) => {
  await page.setViewportSize({ width: 1280, height: 960 })
  const judge = await mockJudge0(page)
  await openLesson(page, fence('local', recorded))
  const card = example(page, 'local')
  const code = card.getByRole('textbox', { name: 'Source code' })
  const run = card.getByRole('button', { name: 'Run on this computer' })
  const disconnect = card.getByRole('button', { name: 'Disconnect' })
  const ready = card.getByText('Local language runtime is ready.', { exact: true })
  await connect(page, card, null)
  expect(judge.sent).toEqual([])
  judge.setMode('blocked')
  await connect(page, card)
  await expect(card.getByText(/Chrome allows local connections/)).toBeVisible()
  judge.setMode('auth')
  await connect(page, card)
  await expect(card.getByText('Check the local run key.', { exact: true })).toBeVisible()
  judge.setMode('unsupported')
  await connect(page, card)
  await expect(card.getByText(/does not support the selected language/)).toBeVisible()
  expect(judge.sent).toEqual([])

  judge.setMode('ready')
  await connect(page, card)
  await expect(ready).toBeVisible()
  expect(judge.sent.map(item => atob(item.source_code))).toEqual([probe])
  const replay = card.getByRole('button', { name: 'Replay recorded example' })
  const recording = card.locator('.lh-exec-recorded')
  const mismatch = recording.getByText('Your code or standard input differs from the recording.')
  await replay.click()
  await expect(recording.getByText('Recorded output from the original example')).toBeVisible()
  await expect(mismatch).toHaveCount(0)
  await card.getByRole('textbox', { name: 'Standard input' }).fill('14')
  await expect(mismatch).toBeVisible()
  await card.getByRole('textbox', { name: 'Standard input' }).fill('21')
  await expect(mismatch).toHaveCount(0)
  const edited = original.replace('* 2', '* 3')
  await code.fill(edited)
  await expect(mismatch).toBeVisible()
  await card.getByRole('textbox', { name: 'Standard input' }).fill('14')
  await disconnect.click()
  await expect(code).toHaveAttribute('readonly')
  await expect(code).toHaveValue(edited)
  await card.getByRole('button', { name: 'Hide recorded output' }).click()
  await replay.click()
  await expect(mismatch).toBeVisible()
  await recording.getByText('View the original code and standard input').click()
  await expect(recording.locator('details pre')).toHaveText([original, '21'])
  await expect(card.locator('.lh-exec-local')).toHaveCount(0)
  expect(judge.sent).toHaveLength(1)
  await connect(page, card)
  await expect(ready).toBeVisible()
  await expect(code).toBeEditable()
  await expect(card.getByRole('textbox', { name: 'Standard input' })).toHaveValue('14')
  await card.getByRole('textbox', { name: 'Standard input' }).fill('7')
  await run.click()
  await expect(card.locator('.lh-exec-local strong')).toHaveText('Your run on this computer')
  await expect(card.locator('.lh-exec-local pre')).toHaveText('21')
  await expect(card.locator('.lh-exec-recorded > pre')).toHaveText('<b>42</b>')
  expect(judge.sent.at(-1)).toEqual({ language_id: 74, source_code: btoa(edited), stdin: btoa('7') })
  await screenshot(card, info.outputPath('lesson-local-desktop.png'))

  for (const [mode, message] of [
    ['compile', 'Compilation failed.'],
    ['timeout', 'Local execution reached its time limit.'],
    ['offline', /Could not reach the local Judge0 runtime/],
  ] as const) {
    judge.setMode(mode)
    await run.click()
    await expect(card.getByText(message, { exact: true })).toBeVisible()
    await expect(code).toHaveValue(edited)
    await expect(card.locator('.lh-exec-recorded > pre')).toHaveText('<b>42</b>')
  }
  await expect(code).toHaveAttribute('readonly')
  judge.setMode('ready')
  await connect(page, card)
  await expect(ready).toBeVisible()
  await card.getByRole('button', { name: 'Reset to original' }).click()
  await expect(code).toHaveValue(original)
  await expect(mismatch).toHaveCount(0)
  await expect(recording.locator('details')).toHaveCount(0)
  await expect(card.locator('.lh-exec-local')).toHaveCount(0)
  await expect(card.getByRole('textbox', { name: 'Standard input' })).toHaveValue('21')
})

test('keeps code and standard input in lesson memory across sections', { tag: '@imagepit' }, async ({ page }) => {
  await mockJudge0(page)
  const s = await setupScenario('lesson-exec-pair-drafts', {
    courseName: 'Draft isolation', assignmentTitle: 'Example course fixture', tasks: [],
  })
  const sections = [
    ['First example', fence('first', recorded)],
    ['Second example', fence('second', recorded)],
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
  const code = first.getByRole('textbox', { name: 'Source code' })
  const stdin = first.getByRole('textbox', { name: 'Standard input' })
  const edited = original.replace('* 2', '* 3')
  const next = page.locator('.lesson-section-nav').getByRole('link', { name: /Second example/ })
  await connect(page, first)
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
    await first.getByRole('button', { name: 'Run on this computer' }).click()
    const request = await poll
    const [failed] = await Promise.all([
      page.waitForEvent('requestfailed', { predicate: failed => failed === request, timeout: 5000 }),
      next.click(),
    ])
    expect(failed.failure()?.errorText).toBe('net::ERR_ABORTED')
  } finally {
    finishPoll()
  }
  await expect(first).toHaveCount(0)
  const second = example(page, 'second')
  await expect(second.getByRole('textbox', { name: 'Source code' })).toHaveValue(original)
  await expect(second.getByRole('textbox', { name: 'Standard input' })).toHaveValue('21')
  await page.goBack()
  await expect(code).toHaveValue(edited)
  await expect(stdin).toHaveValue('7')
  await expect(code).toHaveAttribute('readonly')
  await expect(stdin).toHaveAttribute('readonly')
  await expect(first.locator('.lh-exec-local')).toHaveCount(0)

  await connect(page, first)
  await first.getByRole('button', { name: 'Reset to original' }).click()
  await next.click()
  await page.goBack()
  await expect(code).toHaveValue(original)
  await expect(stdin).toHaveValue('21')

  await connect(page, first)
  await expect(code).toBeEditable()
  await code.fill(edited)
  await stdin.fill('7')
  await page.getByRole('button', { name: /Next.*Other lesson/i }).first().click()
  await expect(page).toHaveURL(new RegExp(`/activity/${other.activity_uuid.replace('activity_', '')}`))
  await expect(code).toHaveValue(original)
  await expect(stdin).toHaveValue('21')
  await expect(code).toHaveAttribute('readonly')
  await page.goBack()
  await expect(page).toHaveURL(new RegExp(`/activity/${lesson.activity_uuid.replace('activity_', '')}`))
  await expect(code).toHaveValue(original)
  await expect(stdin).toHaveValue('21')
})

test('runs edited TypeScript and preserves the draft after real Judge0 errors in Chrome', { tag: '@imagepit' }, async ({ page }, info) => {
  const key = process.env.E2E_LOCAL_JUDGE0_KEY
  test.skip(process.env.E2E_LOCAL_JUDGE0 !== '1' || !key,
    'Requires Chrome and a dedicated local TypeScript Judge0 with E2E_LOCAL_JUDGE0 and E2E_LOCAL_JUDGE0_KEY set')
  await page.setViewportSize({ width: 1280, height: 960 })
  await openLesson(page, fence('real', '42\n'))
  const card = example(page, 'real')
  const code = card.getByRole('textbox', { name: 'Source code' })
  const run = card.getByRole('button', { name: 'Run on this computer' })
  await connect(page, card, key)
  await expect(code).toBeEditable()
  await card.getByRole('button', { name: 'Replay recorded example' }).click()
  const edited = original.replace('* 2', '* 3')
  await code.fill(edited)
  await run.click()
  await expect(card.locator('.lh-exec-local pre')).toHaveText('63')
  await expect(card.locator('.lh-exec-recorded > pre')).toHaveText('42')
  await screenshot(card, info.outputPath('lesson-chrome-real.png'))
  for (const [source, message] of [
    ['const invalid: number = "text";', 'Compilation failed.'],
    ['while (true) {}', 'Local execution reached its time limit.'],
  ]) {
    await code.fill(source)
    await run.click()
    await expect(card.getByText(message, { exact: true })).toBeVisible()
    await expect(code).toHaveValue(source)
  }
  await card.getByRole('button', { name: 'Disconnect' }).click()
  await expect(code).toHaveAttribute('readonly')
  await connect(page, card, key)
  await expect(code).toHaveValue('while (true) {}')
  await card.getByRole('button', { name: 'Reset to original' }).click()
  await expect(code).toHaveValue(original)
  await run.click()
  await expect(card.locator('.lh-exec-local pre')).toHaveText('42')
})
