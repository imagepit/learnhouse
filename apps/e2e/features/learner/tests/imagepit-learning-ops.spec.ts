import { enableLearningOps } from '../../../core/learningOps'
import type { Page } from '@playwright/test'
import { expect, test } from '../fixtures'
import { ADMIN_EMAIL, ADMIN_PASSWORD } from '../../../core/instance'
import { ADMIN_STATE, STUDENT_STATE, sharedStudent } from '../../../core/sharedAuth'
import * as api from '../api'

test.beforeEach(async ({ page }) => enableLearningOps(page))

// 計画の入力と枠の受け渡しだけを再現する。
const embedded = `<!doctype html><meta charset="utf-8">
  <textarea aria-label="Notes"></textarea>
  <button>Open today's plan</button>
  <output></output>
  <script>
    const send = data => parent.postMessage({source:'learning-ops', ...data}, location.origin)
    const output = document.querySelector('output')
    output.textContent = new URLSearchParams(location.search).get('section') || 'loaded'
    document.querySelector('button').onclick = () => {
      output.textContent = 'plan'
      send({type:'section', section:'plan'})
    }
    addEventListener('message', ({origin,source,data}) => {
      if (origin !== location.origin || source !== parent || data?.source !== 'learnhouse') return
      if (data.type === 'section') {
        output.dataset.received = data.section
        output.textContent = data.section
      }
      if (data.type === 'viewport') {
        output.dataset.top = data.top
        output.dataset.bottom = data.bottom
        output.dataset.width = data.width
      }
      if (data.type === 'leave') {
        output.dataset.leave = data.id
        sessionStorage.setItem('last-leave', String(data.id))
        const note = document.querySelector('textarea').value
        send({type:'left', id:data.id - 1, ok:true})
        send({type:'left', id:data.id, ok:'yes'})
        if (note !== 'silent') send({type:'left', id:data.id, ok:note !== 'unsaved'})
      }
    })
    send({type:'ready'})
    send({type:'height', height:1600})
  </script>`

async function studyPage(page: Page) {
  await page.route('**/learning-ops/api/*', route => route.fulfill({ json: [{ id: 1 }] }))
  await page.route('**/learning-ops/?*', route => route.fulfill({ contentType: 'text/html', body: embedded }))
  await page.goto('/trail?section=plan')
  const frame = page.locator('iframe[src^="/learning-ops/"]')
  await expect(frame).toHaveAttribute('title', 'Study plan')
  await expect(frame).toBeVisible()
  return frame
}

test.describe('study tabs', () => {
  test.use({ storageState: STUDENT_STATE })

  test('progress stays mounted while the lists load and each list controls its tab', { tag: '@imagepit' }, async ({ page }) => {
    let release!: () => void
    const waiting = new Promise<void>(resolve => { release = resolve })
    let plans = true
    let reports = false
    await page.route('**/learning-ops/api/plans', async route => {
      await waiting
      await route.fulfill({ json: plans ? [{ id: 1 }] : [] })
    })
    await page.route('**/learning-ops/api/reports', route => route.fulfill({ json: reports ? [{ path_uuid: 'path_demo' }] : [] }))
    const plan = page.getByRole('tab', { name: 'Study plan' })
    const report = page.getByRole('tab', { name: 'Learning results' })
    await page.goto('/trail')
    const heading = page.locator('h1').first()
    await expect(heading).toBeVisible()
    const original = await heading.elementHandle()
    await expect(plan).toHaveCount(0)
    release()
    await expect(plan).toBeVisible()
    await expect(page.getByRole('tab', { name: 'Progress', exact: true })).toHaveAttribute('aria-selected', 'true')
    expect(await original.evaluate(node => node.isConnected)).toBe(true)
    await expect(report).toHaveCount(0)
    plans = false
    reports = true
    await page.reload()
    await expect(report).toBeVisible()
    await expect(plan).toHaveCount(0)
    plans = true
    await page.reload()
    await expect(report).toBeVisible()
    await expect(plan).toBeVisible()
    await expect(page.locator('iframe[src^="/learning-ops/"]')).toHaveCount(0)
  })

  test('one frame keeps notes, saves before leaving and follows the selected section', { tag: '@imagepit' }, async ({ page }) => {
    const frame = await studyPage(page)
    await expect(frame).toHaveAttribute('src', '/learning-ops/?embed=1&lang=en-US&section=plan')
    const child = page.frameLocator('iframe[src^="/learning-ops/"]')
    const notes = child.getByRole('textbox')
    const output = child.locator('output')
    const report = page.getByRole('tab', { name: 'Learning results' })
    const progress = page.getByRole('tab', { name: 'Progress', exact: true })
    const plan = page.getByRole('tab', { name: 'Study plan' })
    await plan.focus()
    await page.keyboard.press('Tab')
    await expect(notes).toBeFocused()
    await page.keyboard.press('Shift+Tab')
    await expect(plan).toBeFocused()
    await notes.fill('unsaved')
    await report.click()
    await expect(output).toHaveAttribute('data-leave', '1')
    await expect(plan).toHaveAttribute('aria-selected', 'true')
    await expect(page).toHaveURL(/section=plan/)
    await notes.fill('saved')
    await report.click()
    await expect(output).toHaveText('report')
    await expect(page).toHaveURL(/section=report/)
    await child.getByRole('button').click()
    await expect(plan).toHaveAttribute('aria-selected', 'true')
    await expect(page).toHaveURL(/section=plan/)
    await expect(output).toHaveAttribute('data-received', 'report')
    await progress.click()
    await expect(frame).toBeHidden()
    await expect(page).toHaveURL(/\/trail$/)
    await report.click()
    await expect(output).toHaveText('report')
    await expect(notes).toHaveValue('saved')
    await notes.fill('silent')
    const start = Date.now()
    await progress.click()
    await expect(progress).toHaveAttribute('aria-selected', 'true')
    expect(Date.now() - start).toBeGreaterThanOrEqual(5000)
    await report.click()
    await expect(notes).toHaveValue('silent')
  })

  test('deep links respect availability and language changes save before reloading', { tag: '@imagepit' }, async ({ page }) => {
    await page.route('**/learning-ops/api/plans', route => route.fulfill({ json: [] }))
    await page.route('**/learning-ops/api/reports', route => route.fulfill({ json: [{ path_uuid: 'path_demo' }] }))
    await page.route('**/learning-ops/?*', route => route.fulfill({ contentType: 'text/html', body: embedded }))
    await page.goto('/trail?section=plan')
    await expect(page.getByRole('tab', { name: 'Progress', exact: true })).toHaveAttribute('aria-selected', 'true')
    await expect(page.locator('iframe[src^="/learning-ops/"]')).toHaveCount(0)
    await page.goto('/trail?section=report')
    const frame = page.locator('iframe[src^="/learning-ops/"]')
    await expect(frame).toHaveAttribute('src', '/learning-ops/?embed=1&lang=en-US&section=report')
    await expect(frame.contentFrame().locator('output')).toHaveText('report')
    await page.getByRole('button', { name: 'User Avatar' }).click()
    await page.getByRole('menuitem', { name: 'Language', exact: true }).hover()
    await page.getByRole('menuitem', { name: /日本語/ }).click()
    await expect(frame).toHaveAttribute('src', '/learning-ops/?embed=1&lang=ja&section=report')
    await expect(frame).toHaveAttribute('title', '学習成果レポート')
    await expect(frame.contentFrame().locator('output')).toHaveText('report')
    expect(await page.evaluate(() => sessionStorage.getItem('last-leave'))).toBe('1')
  })

  test('a language change keeps the draft when the frame does not answer', { tag: '@imagepit' }, async ({ page }) => {
    await page.clock.install()
    const frame = await studyPage(page)
    const notes = frame.contentFrame().getByRole('textbox')
    await notes.fill('silent')
    await page.getByRole('button', { name: 'User Avatar' }).click()
    await page.getByRole('menuitem', { name: 'Language', exact: true }).hover()
    await page.getByRole('menuitem', { name: /日本語/ }).click()
    await expect(frame.contentFrame().locator('output')).toHaveAttribute('data-leave', '1')
    await page.clock.fastForward(5100)
    await expect(frame).toHaveAttribute('src', '/learning-ops/?embed=1&lang=en-US&section=plan')
    await expect(notes).toHaveValue('silent')
  })

  test('the frame tracks the visible area below the header and ignores unrelated messages', { tag: '@imagepit' }, async ({ page }) => {
    const frame = await studyPage(page)
    const output = frame.contentFrame().locator('output')
    await expect(frame).toHaveCSS('height', '1600px')
    await expect(output).toHaveAttribute('data-top', '0')
    await expect(output).toHaveAttribute('data-width', String(await page.evaluate(() => innerWidth)))
    await frame.evaluate(el => {
      const source = (el as HTMLIFrameElement).contentWindow!
      const data = { source: 'learning-ops', type: 'height', height: 300 }
      for (const patch of [
        { origin: 'https://example.org' }, { source: window }, { data: { ...data, source: 'other' } },
        { data: { ...data, height: 1.2 } }, { data: { ...data, height: -1 } }, { data: { ...data, height: '100' } },
      ]) window.dispatchEvent(new MessageEvent<unknown>('message', { origin: location.origin, source, data, ...patch }))
      window.scrollBy(0, el.getBoundingClientRect().top + 120)
    })
    const visible = () => frame.evaluate(el => {
      const rect = el.getBoundingClientRect()
      const header = document.querySelector('.lh-header-inner')!.getBoundingClientRect()
      const footer = document.querySelector('nav.lh-bottom-bleed')?.getBoundingClientRect()
      return [header.bottom - rect.top, (footer?.height ? footer.top : innerHeight) - rect.top, innerWidth]
    })
    const received = () => output.evaluate(el => [Number(el.dataset.top), Number(el.dataset.bottom), Number(el.dataset.width)])
    await expect.poll(received).toEqual(await visible())
    await page.setViewportSize({ width: 1100, height: 620 })
    await expect.poll(received).toEqual(await visible())
    await page.setViewportSize({ width: 1150, height: 620 })
    await expect.poll(received).toEqual(await visible())
    await expect(frame).toHaveCSS('height', '1600px')
  })

  test('empty lists, HTML and an unavailable service leave just the dashboard', { tag: '@imagepit' }, async ({ page }) => {
    for (const reply of [
      { json: [] }, { status: 404, contentType: 'text/html', body: 'Not found' },
      { status: 200, contentType: 'text/html', body: '<html></html>' }, { status: 502 },
    ]) {
      await page.route('**/learning-ops/api/*', route => route.fulfill(reply))
      await Promise.all([
        page.waitForResponse('**/learning-ops/api/plans'),
        page.waitForResponse('**/learning-ops/api/reports'),
        page.goto('/trail'),
      ])
      await expect(page.locator('h1').first()).toBeVisible()
      await expect(page.locator('[id^="study-tab-"], iframe[src^="/learning-ops/"]')).toHaveCount(0)
      await page.unroute('**/learning-ops/api/*')
    }
  })

  test('returning to the dashboard after recovery restores tabs without replacing progress', { tag: '@imagepit' }, async ({ page }) => {
    let online = false
    await page.route('**/learning-ops/api/*', route => route.fulfill(online ? { json: [{ id: 1 }] } : { status: 502 }))
    await Promise.all([
      page.waitForResponse('**/learning-ops/api/plans'),
      page.waitForResponse('**/learning-ops/api/reports'),
      page.goto('/trail'),
    ])
    const heading = await page.locator('h1').first().elementHandle()
    const plan = page.getByRole('tab', { name: 'Study plan' })
    await expect(plan).toHaveCount(0)
    online = true
    await page.evaluate(() => window.dispatchEvent(new Event('visibilitychange')))
    await expect(plan).toBeVisible()
    expect(await heading.evaluate(node => node.isConnected)).toBe(true)
  })

  test('the reader records visible sections and completes the lesson even if recording fails', { tag: '@imagepit' }, async ({ page }) => {
    const admin = await api.login(ADMIN_EMAIL, ADMIN_PASSWORD)
    const org = await api.getOrg()
    const student = sharedStudent()
    const token = await api.login(student.email, student.password)
    const { course, chapterId } = await api.seedShortCourse(admin, org, { pages: 0 })
    const lesson = await api.createDynamicActivity(admin, org, chapterId, 'Reading', {
      type: 'doc',
      content: ['Prepare', 'Check'].flatMap(text => [
        { type: 'heading', attrs: { level: 2 }, content: [{ type: 'text', text }] },
        { type: 'paragraph', content: [{ type: 'text', text: 'Body of ' + text }] },
      ]),
    })
    const uuid = lesson.activity_uuid
    await api.req('PUT', `/activities/${uuid}`, admin, { extra_metadata: { reader_layout: 'sections' } })
    await api.enroll(token, course.course_uuid)
    const endpoint = '**/learning-ops/api/sections'
    await page.route(endpoint, route => route.fulfill({ status: 502 }))
    const visit = page.waitForRequest(endpoint)
    await page.goto(api.activityPath(course.course_uuid, uuid))
    const request = await visit
    expect(request.method()).toBe('POST')
    expect(request.headers()['content-type']).toBe('application/json')
    expect(request.postDataJSON()).toEqual({ activity_uuid: uuid, section_id: 'section-prepare', finished: false })
    const moved = page.waitForRequest(endpoint)
    await page.locator('.lesson-section-body').getByRole('link', { name: 'Check' }).click()
    expect((await moved).postDataJSON()).toEqual({ activity_uuid: uuid, section_id: 'section-prepare', finished: true })
    await expect(page.getByText('Body of Check')).toBeVisible()
    await page.getByRole('checkbox', { name: /mark as complete/i }).first().click()
    await expect.poll(async () => (await api.getRun(token, course.course_uuid)).status).toBe('STATUS_COMPLETED')
  })
})

test.describe('staff views', () => {
  test.use({ storageState: ADMIN_STATE })

  test('the schedule stays mounted and the learning record opens in a full dialog', { tag: '@imagepit' }, async ({ page }) => {
    const admin = await api.login(ADMIN_EMAIL, ADMIN_PASSWORD)
    const group = await api.createUsergroup(admin, await api.getOrg(), 'Study group')
    const learnerId = sharedStudent().id
    await api.addUsersToGroup(admin, group.id, [learnerId])
    await page.route('**/learning-ops/**', route => route.fulfill({ contentType: 'text/html', body: embedded }))
    const url = '/dash/users/settings/usergroups?group=' + group.id
    await page.goto(url + '&section=study-plan')
    const schedule = page.getByRole('tab', { name: 'Study schedule' })
    await expect(schedule).toHaveAttribute('aria-selected', 'true')
    const frame = page.locator('iframe[title="Study schedule"]')
    await expect(frame).toHaveAttribute('src', `/learning-ops/groups/${group.id}?embed=1&lang=en-US`)
    const notes = frame.contentFrame().getByRole('textbox')
    await notes.fill('draft')
    const progress = page.getByRole('tab', { name: 'Progress', exact: true })
    await progress.click()
    await schedule.click()
    await expect(page).toHaveURL(/section=study-plan/)
    await expect(notes).toHaveValue('draft')
    await progress.click()
    for (const from of ['group', 'member']) {
      if (from === 'member') await page.goto('/dash/users/settings/users?user=' + learnerId + '&utab=learning')
      await page.getByRole('button', { name: /^Open the learning record of/ }).click()
      const dialog = page.getByRole('dialog', { name: /^Learning record of/ })
      await expect(dialog).toBeVisible()
      const record = dialog.locator('iframe')
      await expect(record).toHaveAttribute('src', `/learning-ops/learners/${learnerId}?embed=1&lang=en-US`)
      await expect(record.contentFrame().locator('output')).toHaveText('loaded')
      expect(await dialog.evaluate(el => el.clientWidth / innerWidth)).toBeGreaterThan(0.75)
    }
    await page.route(`**/usergroups/${group.id}/detail?*`, async route => {
      const response = await route.fetch()
      const json = await response.json()
      json.capabilities.members = false
      await route.fulfill({ response, json })
    })
    await page.goto(url + '&section=study-plan')
    await expect(progress).toBeVisible()
    await expect(schedule).toHaveCount(0)
    await expect(frame).toHaveCount(0)
  })

  test('the gradebook can be retried in place while completion settings stay available', { tag: '@imagepit' }, async ({ page }) => {
    const admin = await api.login(ADMIN_EMAIL, ADMIN_PASSWORD)
    const course = await api.createCourse(admin, await api.getOrg())
    let offline = true
    await page.route('**/learning-ops/courses/**', route => route.fulfill(offline
      ? { status: 502 } : { contentType: 'text/html', body: embedded }))
    await page.goto('/dash/courses/course/' + course.course_uuid.replace(/^course_/, '') + '/gradebook')
    const settings = page.getByText('Completion requirements', { exact: true })
    await expect(settings).toBeVisible()
    const original = await settings.elementHandle()
    await expect(page.getByText('The learning service is currently unavailable.')).toBeVisible()
    offline = false
    await page.getByRole('button', { name: 'Reload', exact: true }).click()
    await expect(page.frameLocator('iframe[title="Gradebook"]').locator('output')).toHaveText('loaded')
    await expect(settings).toBeVisible()
    expect(await original.evaluate(node => node.isConnected)).toBe(true)
  })
})
