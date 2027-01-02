import type { Page, TestInfo } from '@playwright/test'
import { test, expect } from '../fixtures'
import { ADMIN_EMAIL, ADMIN_PASSWORD } from '../../../core/instance'
import { ADMIN_STATE, STUDENT_STATE, sharedStudent } from '../../../core/sharedAuth'
import { saveTaskSubmission, submitAssignment, TaskContents } from '../../assignments/api'
import * as api from '../api'

test.describe.configure({ mode: 'serial' })

const titles = ['開発環境', '変数と型', '条件分岐', '繰り返し', '配列', 'メソッド']
const pages: string[] = []
let pathUuid: string
let courseUuid: string
let otherUuid: string
let otherPage: string
let quiz: { assignment: string; task: string }

async function shot(page: Page, info: TestInfo, name: string) {
  await page.mouse.move(1, 1)
  await page.screenshot({ path: info.outputPath(name + '-' + page.viewportSize()!.width + '.png'), animations: 'disabled' })
}

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('i18nextLng', 'ja')
    localStorage.setItem('i18nextLng_userPicked', '1')
  })
})

test.beforeAll(async () => {
  const admin = await api.login(ADMIN_EMAIL, ADMIN_PASSWORD)
  const org = await api.getOrg()
  const course = await api.createCourse(admin, org, { name: 'Java基礎', description: 'プログラムの基本を学びます。' })
  courseUuid = course.course_uuid
  const required = []
  for (const [index, title] of titles.entries()) {
    const chapter = await api.createChapter(admin, org, course.id, '第' + (index + 1) + '章　' + title)
    const lesson = await api.createDynamicActivity(admin, org, chapter.id, title + 'の基本', {
      type: 'doc', content: [{ type: 'blockRichMarkdown', attrs: {
        source: index === 2
          ? '## 条件によって処理を分ける\n\n条件式が真なら、if の中の処理を実行します。\n\n```java\nif (score >= 60) {\n    System.out.println("合格");\n}\n```\n\n## 条件を満たさない場合\n\n条件式が偽のときに実行する処理は、else に書きます。'
          : '## ' + title + 'の使い方\n\n例を見ながら、使い方を覚えましょう。',
      } }],
    })
    pages.push(lesson.activity_uuid)
    if (index !== 3 && index !== 5) continue
    const activity = await api.req('POST', '/activities/?coursechapter_id=' + chapter.id + '&org_id=' + org.id, admin, {
      name: title + 'の確認', chapter_id: chapter.id, activity_type: 'TYPE_ASSIGNMENT',
      activity_sub_type: 'SUBTYPE_ASSIGNMENT_ANY', published: true,
    })
    const work = await api.req('POST', '/assignments/', admin, {
      title: title + 'の確認', description: '言語名を記入してください。', due_date: '2099-12-31', published: true,
      grading_type: 'NUMERIC', auto_grading: true, org_id: org.id, course_id: course.id,
      chapter_id: chapter.id, activity_id: activity.id,
    })
    const task = await api.req('POST', '/assignments/' + work.assignment_uuid + '/tasks', admin, {
      title: '言語名', description: '学んだ言語の名前は何ですか。', hint: '', assignment_type: 'SHORT_ANSWER',
      max_grade_value: 100, contents: TaskContents.shortAnswer(['Java']),
    })
    await api.req('PUT', '/assignments/' + work.assignment_uuid, admin, { published: true })
    if (index === 3) required.push(work.assignment_uuid)
    else quiz = { assignment: work.assignment_uuid, task: task.assignment_task_uuid }
  }
  await api.req('PUT', '/courses/' + courseUuid + '/gradebook/completion', admin, { required_assignment_uuids: required })
  await api.createCertification(admin, course.id, 'Java基礎の修了証')
  const other = await api.seedShortCourse(admin, org, { name: '開発の進め方', pages: 1, description: '開発の手順を学びます。' })
  otherUuid = other.course.course_uuid
  otherPage = other.pages[0].activity_uuid
  const path = await api.createPath(admin, org, 'プログラミング入門', [courseUuid, otherUuid])
  pathUuid = path.path_uuid
  await api.req('PUT', '/paths/' + pathUuid, admin, {
    certificate_enabled: true, description: 'Javaの基礎と開発の進め方を身につける研修です。',
  })
})

test.describe('学習パスの編集', () => {
  test.use({ storageState: ADMIN_STATE })
  test('第4章を外して保存し、全章に戻せる', async ({ page, guard }, info) => {
    await page.goto('/dash/paths/path/' + api.stripPrefix(pathUuid) + '/courses')
    const choose = page.getByRole('button', { name: /全6章/ })
    const selected = page.getByRole('button', { name: /6章のうち5章/ })
    const dialog = page.getByRole('dialog')
    const fourth = dialog.getByRole('checkbox', { name: /繰り返し/ })
    const save = async () => {
      const response = page.waitForResponse(r => r.url().endsWith('/paths/' + pathUuid + '/courses') && r.request().method() === 'PUT')
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      expect((await response).ok()).toBeTruthy()
      await expect(dialog).toBeHidden()
    }
    await choose.click()
    await fourth.uncheck()
    await save()
    await selected.click()
    await dialog.getByRole('button', { name: 'すべて選ぶ' }).click()
    await save()
    await choose.click()
    await fourth.uncheck()
    await save()
    const row = page.getByRole('listitem').filter({ has: selected })
    for (const name of ['選択', '必修']) {
      const saved = page.waitForResponse(r => r.url().endsWith('/paths/' + pathUuid + '/courses') && r.request().method() === 'PUT')
      await row.getByRole('radio', { name, exact: true }).click()
      const response = await saved
      expect(response.ok()).toBeTruthy()
      expect(response.request().postDataJSON().courses[0]).not.toHaveProperty('chapter_uuids')
      await expect(selected).toBeEnabled()
    }
    await page.reload()
    await selected.click()
    await expect(fourth).not.toBeChecked()
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: 960 })
      await shot(page, info, 'edit')
    }
    await guard.check()
  })
})

test.describe('受講と修了証', () => {
  test.use({ storageState: STUDENT_STATE, viewport: { width: 1440, height: 960 } })
  test('第3章の次は第5章になり、選んだ章と全章のコースを終えると学習パスだけの修了証が出る', async ({ page, guard }, info) => {
    const shared = sharedStudent()
    const student = await api.login(shared.email, shared.password)
    await api.req('POST', '/paths/' + pathUuid + '/enroll', student, {})
    await api.enroll(student, courseUuid)
    await api.enroll(student, otherUuid)
    for (const id of pages.slice(0, 2)) await api.completeActivity(student, id)
    await page.goto(api.activityPath(courseUuid, pages[2]))
    const outline = page.locator('.imagepit-outline')
    await expect(outline.getByRole('button', { name: '05 配列' })).toBeVisible()
    const marker = page.getByRole('link', { name: /^チャプター 5: 配列/ })
    await expect(marker).toHaveText('5')
    await marker.hover()
    await expect(page.getByRole('tooltip')).toContainText('チャプター 5')
    await expect(outline).not.toContainText('繰り返し')
    await shot(page, info, 'outline')
    await page.setViewportSize({ width: 390, height: 960 })
    await expect(marker).toHaveText('5')
    await shot(page, info, 'outline')
    await page.getByRole('button', { name: 'すべてのアクティビティを表示' }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog.getByRole('button', { name: /^5 配列/ })).toBeVisible()
    await expect(dialog).not.toContainText('繰り返し')
    await shot(page, info, 'outline-list')
    await page.keyboard.press('Escape')
    await page.setViewportSize({ width: 1440, height: 960 })
    await page.getByTitle(/配列の基本/).first().click()
    await expect(page).toHaveURL(api.activityPath(courseUuid, pages[4]))
    await expect(page.getByText('チャプター 4 / 5', { exact: true })).toBeVisible()
    for (const id of [pages[2], pages[4], pages[5], otherPage]) await api.completeActivity(student, id)
    const read = () => api.req('GET', '/paths/' + pathUuid, student)
    expect((await read()).progress.completed).toBe(false)
    await saveTaskSubmission(student, quiz.assignment, quiz.task, { answer: 'Java' })
    await submitAssignment(student, quiz.assignment)
    const result = await read()
    expect(result.progress.certificate_uuid).toBeTruthy()
    expect(result.courses.map((c: { progress: number }) => c.progress)).toEqual([100, 100])
    const certs = await api.myCertificates(student, await api.getOrg())
    expect(certs.some(c => c.course.course_uuid === courseUuid)).toBe(false)
    await page.goto('/path/' + api.stripPrefix(pathUuid))
    await page.locator('a[href*="' + result.progress.certificate_uuid + '"]').first().click()
    await expect(page).toHaveURL('/paths/certificate/' + result.progress.certificate_uuid)
    await expect(page.getByText('開発の進め方', { exact: true }).first()).toBeVisible()
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: 960 })
      await shot(page, info, 'certificate')
    }
    await guard.check()
  })
})
