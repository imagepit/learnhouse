import { expect, test } from '../fixtures'
import { ADMIN_EMAIL, ADMIN_PASSWORD } from '../../../core/instance'
import { ADMIN_STATE, STUDENT_STATE, sharedStudent } from '../../../core/sharedAuth'
import * as api from '../api'

test.describe('learning links', () => {
  test.use({ storageState: STUDENT_STATE })

  test('progress loads before the study links and each list controls its own link', { tag: '@imagepit' }, async ({ page }) => {
    let release!: () => void
    const waiting = new Promise<void>(resolve => { release = resolve })
    let plans = true
    let reports = false
    await page.route('**/learning-ops/api/plans', async route => {
      await waiting
      await route.fulfill({ json: plans ? [{ id: 1 }] : [] })
    })
    await page.route('**/learning-ops/api/reports', route => route.fulfill({ json: reports ? [{ path_uuid: 'path_demo' }] : [] }))
    const plan = page.getByRole('link', { name: 'Study plan and reflection' })
    const report = page.getByRole('link', { name: 'Learning results' })
    await page.goto('/trail')
    await expect(page.locator('h1').first()).toBeVisible()
    await expect(plan).toHaveCount(0)
    release()
    await expect(plan).toHaveAttribute('href', '/learning-ops/?section=plan')
    await expect(report).toHaveCount(0)
    plans = false
    reports = true
    await page.reload()
    await expect(report).toHaveAttribute('href', '/learning-ops/?section=report')
    await expect(plan).toHaveCount(0)
    plans = true
    await page.reload()
    await expect(report).toBeVisible()
    await expect(plan).toBeVisible()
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
      await expect(page.locator('a[href^="/learning-ops/"]')).toHaveCount(0)
      await page.unroute('**/learning-ops/api/*')
    }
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

test.describe('staff links', () => {
  test.use({ storageState: ADMIN_STATE })

  test('the gradebook link explains an outage without leaving completion settings', { tag: '@imagepit' }, async ({ page }) => {
    const admin = await api.login(ADMIN_EMAIL, ADMIN_PASSWORD)
    const course = await api.createCourse(admin, await api.getOrg())
    await page.route('**/learning-ops/api/session', route => route.fulfill({ status: 502 }))
    await page.goto('/dash/courses/course/' + course.course_uuid.replace(/^course_/, '') + '/gradebook')
    await page.getByRole('link', { name: 'Open gradebook' }).click()
    await expect(page.getByText('The learning service is currently unavailable.')).toBeVisible()
    await expect(page.getByText('Completion requirements', { exact: true })).toBeVisible()
  })
})
