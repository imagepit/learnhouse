/**
 * IMAGEPIT: an author adds an introduction video to a members-only learning
 * path on the dashboard, and learners play it with sound on the path's page.
 *
 * The tests build on each other: the first one adds the video.
 */
import type { Locator } from '@playwright/test'
import { test, expect } from '../fixtures'
import { expectNoRawI18nKeys, horizontalOverflow } from '../../../core/guard'
import { req } from '../../../core/client'
import { ADMIN_EMAIL, ADMIN_PASSWORD, uniqueSuffix } from '../../../core/instance'
import { ADMIN_STATE, STUDENT_STATE } from '../../../core/sharedAuth'
import * as api from '../api'

test.describe.configure({ mode: 'serial' })

const name = `Intro path ${uniqueSuffix()}`
const captions = {
  name: 'ja.vtt',
  mimeType: 'text/vtt',
  buffer: Buffer.from('WEBVTT\n\n00:00.000 --> 00:04.000\nようこそ\n'),
}
let path: any
let videoUrl: string

const state = (video: Locator) =>
  video.evaluate((el: HTMLVideoElement) => ({
    paused: el.paused,
    muted: el.muted,
    autoplay: el.autoplay,
    controls: el.controls,
    playsInline: el.playsInline,
    time: el.currentTime,
  }))

test.beforeAll(async () => {
  const admin = await api.login(ADMIN_EMAIL, ADMIN_PASSWORD)
  path = await api.createPath(admin, await api.getOrg(), name, [])
  await req('PUT', `/paths/${path.path_uuid}`, admin, { public: false })
})

test.describe('as an author', { tag: '@imagepit' }, () => {
  test.use({ storageState: ADMIN_STATE })

  test('the introduction video and captions are added on the dashboard', async ({ page, guard }) => {
    // A new academy celebrates its first course once, over whatever page is open.
    await page.addLocatorHandler(page.getByRole('heading', { name: 'Your first course is live' }), () =>
      page.getByRole('button', { name: 'Close dialog' }).click()
    )
    await page.goto(`/dash/paths/path/${api.stripPrefix(path.path_uuid)}/general`)
    await page.getByLabel('Introduction video', { exact: true }).setInputFiles({
      name: 'intro.webm', mimeType: 'video/webm', buffer: Buffer.from('x'),
    })
    await expect(page.getByText(/This file can't be used/)).toBeVisible()
    await expect(page.locator('video')).toHaveCount(0)

    // Saving the video must not touch what is being typed in the form.
    await page.getByRole('textbox', { name: 'About' }).fill('Unsaved text')
    await page.getByLabel('Introduction video', { exact: true }).setInputFiles(api.fixture('sample.mp4'))
    await expect(page.getByRole('button', { name: 'Replace video' })).toBeVisible()
    await expect(page.getByRole('textbox', { name: 'About' })).toHaveValue('Unsaved text')
    await page.getByLabel('Japanese captions', { exact: true }).setInputFiles(captions)
    await expect(page.getByRole('button', { name: 'Replace captions' })).toBeVisible()
    await expect(page.locator('video track')).toHaveCount(1)
    await expectNoRawI18nKeys(page, 'path editor')
    await guard.check()
  })
})

test.describe('as a learner', { tag: '@imagepit' }, () => {
  test.use({ storageState: STUDENT_STATE })

  test('the video plays with sound, uncropped at all widths', async ({ page, guard }, testInfo) => {
    await page.goto(`/path/${api.stripPrefix(path.path_uuid)}`)
    const video = page.locator('video')
    await expect(video).toBeVisible()
    videoUrl = (await video.getAttribute('src'))!
    expect(await state(video)).toEqual({
      paused: true, muted: false, autoplay: false, controls: true, playsInline: true, time: 0,
    })
    for (const width of [390, 768, 1488]) {
      await page.setViewportSize({ width, height: 1000 })
      await expect(video).toHaveCSS('object-fit', 'contain')
      const frame = (await video.boundingBox())!
      expect(Math.abs(frame.height - (frame.width * 9) / 16)).toBeLessThan(1)
      expect(frame.x).toBeGreaterThanOrEqual(0)
      expect(frame.x + frame.width).toBeLessThanOrEqual(width)
      expect(await horizontalOverflow(page)).toBeLessThanOrEqual(1)
      await page.screenshot({ path: testInfo.outputPath(`path-${width}.png`) })
    }

    await video.evaluate((el: HTMLVideoElement) => el.play())
    await expect.poll(async () => (await state(video)).time).toBeGreaterThan(0.3)
    expect((await state(video)).muted).toBe(false)
    await expect
      .poll(() => video.evaluate((el: HTMLVideoElement) => [el.textTracks[0]?.mode, (el.textTracks[0]?.activeCues?.[0] as VTTCue)?.text]))
      .toEqual(['showing', 'ようこそ'])
    await video.evaluate((el: HTMLVideoElement) => { el.pause(); el.currentTime = 3 })
    await expect.poll(async () => (await state(video)).time).toBeCloseTo(3, 1)
    await guard.check()
  })

  test('the list of paths stays a still image', async ({ page }) => {
    const requested: string[] = []
    page.on('request', (request) => requested.push(request.url()))
    await page.goto('/paths')
    await expect(page.getByText(name).filter({ visible: true }).first()).toBeVisible()
    await expect(page.locator('video')).toHaveCount(0)
    expect(requested.filter((url) => url.includes('/intro_video/'))).toEqual([])
  })
})

test('a visitor without an account cannot fetch the video of a members-only path', { tag: '@imagepit' }, async ({ request }) => {
  expect((await request.get(videoUrl)).status()).toBe(404)
})

test.describe('as an author again', { tag: '@imagepit' }, () => {
  test.use({ storageState: ADMIN_STATE })

  test('removing the video brings the cover back', async ({ page }) => {
    await page.goto(`/dash/paths/path/${api.stripPrefix(path.path_uuid)}/general`)
    await page.getByRole('button', { name: 'Remove video' }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Remove video' }).click()
    await expect(page.getByRole('button', { name: 'Add video' })).toBeVisible()
    expect((await page.request.get(videoUrl)).status()).toBe(404)
    await page.goto(`/path/${api.stripPrefix(path.path_uuid)}`)
    await expect(page.getByRole('heading', { name })).toBeVisible()
    await expect(page.locator('video')).toHaveCount(0)
  })
})
