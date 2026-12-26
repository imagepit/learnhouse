import { afterEach, expect, test } from 'bun:test'
import { readFileSync } from 'node:fs'
import { Window } from 'happy-dom'
import { coursePackageClient, isPackageAdmin } from '../services/courses/coursePackages.ts'

const browser = new Window({ url: 'http://localhost/' })
const storage = browser.sessionStorage
const originalFetch = globalThis.fetch
globalThis.sessionStorage = storage
afterEach(() => {
  globalThis.fetch = originalFetch
  storage.clear()
})

const id = () => crypto.randomUUID()
const client = () => coursePackageClient(4, 'session', 1)
const selection = { version: id(), sha256: 'a'.repeat(64), draft_name: '研修の下書き' }
const restore = { action: 'restore', ...selection, check_id: id(), operation_id: id() }
const saved = { operation_id: restore.operation_id, kind: 'restore', status: 'completed', course_uuid: 'course_new' }
const catalog = { settings: { enabled: false, generation: 0, scope: 'published', destination_ready: false },
  courses: [], versions: [], operations: [], next_before: null }

test('only a confirmed Admin membership in the current organization grants entry', () => {
  const member = (org, role) => ({ org: { id: org }, role: { id: role } })
  for (const session of [
    null, {}, { isAdmin: true }, { user: { is_backoffice_staff: true } },
    { roles: [null, member(4, 2), member(4, 3), member(4, 75), member(8, 1)] },
  ]) expect(isPackageAdmin(session, 4)).toBe(false)
  expect(isPackageAdmin({ roles: [member(4, 1)] }, undefined)).toBe(false)
  expect(isPackageAdmin({ roles: [member(8, 2), member(4, 1)] }, 4)).toBe(true)
})

test('first visit and older versions use the same private organization catalog', async () => {
  const calls = []
  globalThis.fetch = async (url, init) => {
    calls.push(new URL(url, browser.location.href).pathname + new URL(url, browser.location.href).search)
    expect(init.cache).toBe('no-store')
    expect(init.headers.get('Authorization')).toBe('Bearer session')
    return Response.json(calls.length === 1 ? catalog : { ...catalog, versions: [{ version: id() }, { version: id() }] })
  }
  expect(await client().list()).toEqual(catalog)
  expect((await client().list(44)).versions).toHaveLength(2)
  await expect(client().list(0)).rejects.toMatchObject({ status: 422 })
  await expect(client().operation('../9')).rejects.toMatchObject({ status: 422 })
  expect(calls).toEqual(['/api/v1/course-packages/4', '/api/v1/course-packages/4?before=44'])
})

test('new hire courses require a year and annual courses omit it', async () => {
  const sent = []
  globalThis.fetch = async (_, init) => {
    const body = JSON.parse(init.body)
    sent.push(body)
    return Response.json(body)
  }
  const api = client()
  const cmd = { action: 'classify', course_uuid: 'course_a', category: 'newhire' }
  for (const year of [null, 1899, 10000, 2026.5]) {
    await expect(api.submit({ ...cmd, year })).rejects.toMatchObject({ code: 'invalid_year' })
  }
  await expect(api.submit({ ...cmd, category: 'annual', year: 2027 })).rejects.toMatchObject({ status: 422 })
  await api.submit({ ...cmd, year: 2027 })
  await api.submit({ ...cmd, category: 'annual', year: null })
  expect(sent.map(row => row.year)).toEqual([2027, null])
  expect(sent[0].operation_id).not.toBe(sent[1].operation_id)
})

test('two clicks send only one request bound to the verified operation', async () => {
  const sent = []
  globalThis.fetch = async (_, init) => {
    sent.push(JSON.parse(init.body))
    return Response.json(saved)
  }
  const api = client()
  const first = api.submit(restore)
  await expect(api.submit(restore)).rejects.toMatchObject({ code: 'operation_pending' })
  expect(await first).toEqual(saved)
  expect(sent).toEqual([restore])
  expect(storage.length).toBe(0)
})

test('a lost response is queried by ID without submitting a second draft', async () => {
  const calls = []
  globalThis.fetch = async (url, init) => {
    calls.push(init.method)
    if (init.method === 'POST') throw Error('offline')
    expect(url.endsWith('/operations/' + restore.operation_id)).toBe(true)
    return Response.json(saved)
  }
  expect(await client().submit(restore)).toEqual(saved)
  expect(calls).toEqual(['POST', 'GET'])
  expect(storage.length).toBe(0)
})

test('reload after interruption recovers only this actor and organization', async () => {
  globalThis.fetch = async () => { throw Error('offline') }
  await expect(client().submit(restore)).rejects.toMatchObject({ status: 0 })
  expect(storage.length).toBe(1)
  expect(storage.getItem(storage.key(0))).toBe(restore.operation_id)
  expect(await coursePackageClient(7, 'session', 1).resume()).toBeNull()
  expect(await coursePackageClient(4, 'session', 8).resume()).toBeNull()
  globalThis.fetch = async (_, init) => {
    expect(init.method).toBe('GET')
    return Response.json(saved)
  }
  expect(await client().resume()).toEqual(saved)
  expect(await client().resume()).toBeNull()
})

test('expired confirmation and permission loss do not trigger a fresh submission', async () => {
  for (const [status, detail, code] of [
    [409, 'check_required', 'check_required'], [403, 'admin_required', 'admin_required'],
    [422, [{ input: 'private' }], 'request_failed'], [403, 'private', 'request_failed'],
  ]) {
    let requests = 0
    globalThis.fetch = async () => {
      requests++
      return Response.json({ detail }, { status })
    }
    await expect(client().submit(restore)).rejects.toMatchObject({ status, code })
    expect(requests).toBe(1)
    expect(storage.length).toBe(0)
  }
})

const translations = lang => JSON.parse(readFileSync(
  new URL('../locales/imagepit/' + lang + '.json', import.meta.url), 'utf8'
)).imagepit.packages

test('Japanese English and French have matching keys and placeholders', () => {
  const structure = value => typeof value === 'string'
    ? value.match(/{{[^}]+}}/g) ?? []
    : Object.fromEntries(Object.entries(value).map(([key, text]) => [key, structure(text)]))
  for (const lang of ['en', 'fr']) {
    expect(structure(translations(lang))).toEqual(structure(translations('ja')))
  }
})

// Mount the actual screen with the same API client. Stub only the page shell.
async function mountScreen() {
  globalThis.window = browser
  globalThis.document = browser.document
  globalThis.HTMLElement = browser.HTMLElement
  globalThis.IS_REACT_ACT_ENVIRONMENT = true
  const { act, createElement } = await import('react')
  const { createRoot } = await import('react-dom/client')
  const { createInstance } = await import('i18next')
  const { I18nextProvider } = await import('react-i18next')
  const { mock } = await import('bun:test')
  mock.module('next/link', () => ({ default: ({ href, children }) => createElement('a', { href }, children) }))
  mock.module('@components/Objects/Breadcrumbs/Breadcrumbs', () => ({ Breadcrumbs: () => null }))
  mock.module('@components/Objects/StyledElements/Modal/Modal', () => ({ default: () => null }))
  mock.module('@ee/components/Atlas/AskAtlasButton', () => ({ default: () => null }))
  const kit = await import('../components/Dashboard/Shared/DashKit/DashKit')
  const tabs = await import('../components/Dashboard/Shared/DashKit/SubTabs')
  const primitives = await import('../design/primitives')
  mock.module('@/design', () => ({ ...kit, ...tabs, ...primitives }))
  const { default: Screen } = await import('../app/orgs/[orgslug]/dash/courses/_components/CoursePackages')
  const i18n = createInstance()
  await i18n.init({ lng: 'ja', resources: { ja: { translation: { imagepit: { packages: translations('ja') } } } } })
  const host = document.createElement('main')
  document.body.append(host)
  const root = createRoot(host)
  const props = { orgId: 4, actorId: 1, orgslug: 'demo', token: 'session', onClose() {} }
  await act(async () => root.render(createElement(I18nextProvider, { i18n }, createElement(Screen, props))))
  return {
    host,
    click: async text => {
      const button = Array.from(host.querySelectorAll('button')).find(item => item.textContent === text)
      expect(button?.disabled).toBe(false)
      await act(async () => button.click())
    },
    close: async () => {
      await act(async () => root.unmount())
      host.remove()
    },
  }
}

test('screen distinguishes empty history, read errors and permission loss', async () => {
  for (const [status, expected] of [[200, '保存履歴はまだありません'], [503, '教材パッケージを取得できませんでした'], [403, '権限を確認できません']]) {
    globalThis.fetch = async () => Response.json(status === 200 ? catalog : {}, { status })
    const screen = await mountScreen()
    try {
      expect(screen.host.textContent).toContain(expected)
      expect(screen.host.textContent).not.toContain('非公開の下書きを作成')
    } finally {
      await screen.close()
    }
  }
})

test('screen checks a deleted course version and cancellation creates no draft', async () => {
  const selected = { ...selection, course_name: selection.draft_name, created_at: 100,
    course_uuid: 'course_deleted', category: 'annual', origin: 'manual', status: 'completed' }
  const requests = []
  let expired = true
  globalThis.fetch = async (_, init) => {
    if (init.method === 'GET') return Response.json({ ...catalog, versions: [selected] })
    const body = JSON.parse(init.body)
    requests.push(body)
    return Response.json({ ...body, kind: 'check', status: 'verified', created_at: 101, updated_at: 102,
      expires_at: Date.now() / 1000 + (expired ? -10 : 900),
      summary: { restore_operation_id: id(), counts: { chapters: 1, tasks: 2 } } })
  }
  const { host, click, close } = await mountScreen()
  try {
    await click('復元する版を選ぶ')
    await click('復元前に確認')
    expect(host.textContent).toContain('確認の有効期限が切れました')
    expect([...host.querySelectorAll('button')].some(b => b.textContent === '非公開の下書きを作成')).toBe(false)
    expired = false
    await click('復元前に確認')
    expect(host.textContent).toContain('受講登録・受講者')
    expect(host.textContent).toContain('成績')
    await click('確認を取り消す')
    expect(host.textContent).not.toContain('新しい下書きの名前')
    expect(requests.map(row => row.action)).toEqual(['check', 'check'])
    expect(requests[0]).toMatchObject(selection)
    expect(requests[1].operation_id).not.toBe(requests[0].operation_id)
  } finally {
    await close()
  }
})
