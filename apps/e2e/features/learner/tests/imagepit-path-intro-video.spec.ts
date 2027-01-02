/**
 * IMAGEPIT: an author adds an introduction video to a members-only learning
 * path on the dashboard, and learners play it with sound on the path's page.
 *
 * The tests build on each other: the first one adds the video.
 */
import type { Locator, Page } from '@playwright/test'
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
let plainPath: any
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
  const org = await api.getOrg()
  const course = await api.createCourse(admin, org, { name: `Intro course ${uniqueSuffix()}` })
  path = await api.createPath(admin, org, name, [course.course_uuid])
  plainPath = await api.createPath(admin, org, `Plain path ${uniqueSuffix()}`, [course.course_uuid])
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

  test.describe('on a phone held sideways', () => {
    test.use({ viewport: { width: 863, height: 360 }, hasTouch: true, isMobile: true })

    const startButton = (page: Page) => page.getByRole('button', { name: 'Start path' }).filter({ visible: true })

    test('the whole video and its controls are in reach without scrolling', async ({ page, guard }, testInfo) => {
      await page.goto(`/path/${api.stripPrefix(path.path_uuid)}`)
      const video = page.locator('video')
      await expect(video).toBeVisible()
      await expect.poll(() => video.evaluate((el: HTMLVideoElement) => el.readyState)).toBeGreaterThan(0)
      for (const [width, height] of [[863, 360], [667, 375], [568, 320]]) {
        await page.setViewportSize({ width, height })
        const frame = (await video.boundingBox())!
        expect(Math.abs(frame.height - (frame.width * 9) / 16)).toBeLessThan(1)
        expect(frame.width).toBeGreaterThan(300)
        // Nothing lies over any part of the video: not the menu, the CTA or the tab bar.
        const covered = () =>
          video.evaluate((el) => {
            const box = el.getBoundingClientRect()
            const over = new Set<string>()
            for (let x = 0.03; x < 1; x += 0.047)
              for (let y = 0.03; y < 1; y += 0.047) {
                const top = document.elementFromPoint(box.x + box.width * x, box.y + box.height * y)
                if (top !== el) over.add(top?.outerHTML.slice(0, 80) ?? 'outside the screen')
              }
            return [...over]
          })
        await expect.poll(covered).toEqual([])
        expect(await horizontalOverflow(page)).toBeLessThanOrEqual(1)
        await page.screenshot({ path: testInfo.outputPath(`path-sideways-${width}.png`) })

        await video.evaluate((el: HTMLVideoElement) => el.play())
        await expect.poll(covered).toEqual([])
        await video.evaluate((el: HTMLVideoElement) => { el.pause(); el.currentTime = 0 })
      }

      // The browser's own seek bar answers a tap in its middle.
      await page.setViewportSize({ width: 863, height: 360 })
      const duration = await video.evaluate((el: HTMLVideoElement) => el.duration)
      const frame = (await video.boundingBox())!
      await page.touchscreen.tap(frame.x + frame.width / 2, frame.y + frame.height - 22)
      await expect.poll(async () => Math.abs((await state(video)).time / duration - 0.5)).toBeLessThan(0.1)
      // And so does its full screen button.
      await page.touchscreen.tap(frame.x + frame.width - 80, frame.y + frame.height - 48)
      await expect.poll(() => page.evaluate(() => document.fullscreenElement?.tagName)).toBe('VIDEO')
      await page.evaluate(() => document.exitFullscreen())
      expect(await page.evaluate(() => window.scrollY)).toBe(0)

      // The floating CTA stepped aside; the one in the progress card starts the path.
      await expect(startButton(page)).toHaveCount(1)
      await startButton(page).tap()
      await expect(page.getByText('In progress', { exact: true })).toBeVisible()
      await guard.check()
    })

    test('a path without a video keeps its floating start button', async ({ page }) => {
      await page.goto(`/path/${api.stripPrefix(plainPath.path_uuid)}`)
      const title = page.getByRole('heading', { name: plainPath.name })
      await expect(title).toBeVisible()
      await expect(page.locator('video')).toHaveCount(0)
      await expect(startButton(page)).toHaveCount(2)
      await expect(startButton(page).last()).toBeInViewport({ ratio: 1 })
      const crumbs = (await page.getByRole('link', { name: 'Paths', exact: true }).filter({ visible: true }).first().boundingBox())!
      expect(crumbs.y).toBeLessThan((await title.boundingBox())!.y)
    })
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
