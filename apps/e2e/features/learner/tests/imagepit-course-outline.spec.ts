import type { Locator, Page, TestInfo } from '@playwright/test'
import { expect, test } from '../fixtures'
import { ADMIN_EMAIL, ADMIN_PASSWORD } from '../../../core/instance'
import { STUDENT_STATE, sharedStudent } from '../../../core/sharedAuth'
import { TaskContents } from '../../assignments/api'
import * as api from '../api'

test.use({ storageState: STUDENT_STATE, viewport: { width: 1587, height: 952 }, reducedMotion: 'reduce' })

const markdown = (source: string) => ({ type: 'blockRichMarkdown', attrs: { source } })
const heading = (text: string) => ({ type: 'heading', attrs: { level: 2 }, content: [{ type: 'text', text }] })
const paragraph = 'ソースファイルを保存してから、ターミナルでコンパイルします。生成されたクラスファイルを確認しましょう。'
const details = [
  '作業用のフォルダーを作り、ターミナルで開きます。',
  'java -version で実行環境を確認します。',
  'javac -version でコンパイラのバージョンを調べます。',
  'Main.java という名前のファイルを作ります。',
  'Main クラスに main メソッドを定義します。',
  'System.out.println で表示する文字列を指定します。',
  'ファイルを保存して javac Main.java を実行します。',
  'Main.class が生成されたことを確認します。',
  'java Main でプログラムを実行します。',
  'ターミナルに表示された文字列を確かめます。',
].map(step => '1. ' + step).join('\n')
const lesson = [
  markdown(`## この章で学ぶこと

Javaがどのような言語かを知り、自分のPCで最初のプログラムを動かします。

:::note 学習目標
- Javaの特徴と用途を説明する
- JDKとJVMの役割を区別する
- はじめてのプログラムを実行する
:::

## Javaの特徴と用途

Javaではソースコードをバイトコードに変換してから実行します。

| 段階 | 使うもの | 結果 |
| --- | --- | --- |
| 作成 | エディター | ソースファイル |
| コンパイル | javac | クラスファイル |
| 実行 | java | プログラムの出力 |

同じバイトコードでも、実行するOSに合わせたJava仮想マシンが必要です。

### クラスによる整理

同じ種類のデータと操作をクラスにまとめます。

${details}

### Javaの用途

Javaは多くの人が長く使う業務システムで利用されています。

| 使われている場所 | 扱うデータの例 |
| --- | --- |
| 銀行 | 口座、残高、入出金の履歴 |
| ネットショップ | 商品、注文、配送先 |
| 物流センター | 倉庫、在庫、出荷予定 |`),
  markdown(`## JDK・JRE・JVM

**JDKは開発に使う道具一式、JREは実行環境、JVMはバイトコードを実行する仮想マシンです。**

| 略称 | 正式名称 | 役割 |
| --- | --- | --- |
| JDK | Java Development Kit | プログラムを作り、実行する |
| JRE | Java Runtime Environment | 実行に必要なライブラリとJVMを提供する |
| JVM | Java Virtual Machine | バイトコードを読み取って実行する |

開発するときは、コンパイラを含むJDKを用意します。

### JVMとOSの関係

${details}

## コンパイルと実行

${details}

## まとめ

${paragraph}`),
]

let introUuid: string
let first: string
let second: string
let mixed: string
let sections: string
let quiz: string
let practice: string
const outline = (page: Page) => page.locator('.imagepit-outline')
const active = (page: Page) => outline(page).locator('[aria-current="location"]')
const current = (page: Page) => outline(page).locator('[aria-current="page"]')
const top = (locator: Locator) => locator.evaluate(el => Math.round(el.getBoundingClientRect().top))
const shot = async (page: Page, info: TestInfo, name: string) => {
  await expect(page.locator('.imagepit-outline')).toHaveAttribute('aria-label', 'コースの目次')
  await page.mouse.move(1, 1)
  await page.screenshot({ path: info.outputPath(name + '.png'), animations: 'disabled' })
}
const width = (page: Page, width: number) => page.setViewportSize({ width, height: 952 })

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('i18nextLng', 'ja')
    localStorage.setItem('i18nextLng_userPicked', '1')
  })
})

test.beforeAll(async () => {
  const token = await api.login(ADMIN_EMAIL, ADMIN_PASSWORD)
  const org = await api.getOrg()
  const course = await api.createCourse(token, org, { name: 'Java基礎' })
  const path = (a: { activity_uuid: string }) => api.activityPath(course.course_uuid, a.activity_uuid)
  const chapter = (name: string) => api.createChapter(token, org, course.id, name)
  const add = (id: number, name: string, content: unknown[]) =>
    api.createDynamicActivity(token, org, id, name, { type: 'doc', content })
  const one = await chapter('第1章　Java概要')
  const intro = await add(one.id, 'Javaの特徴と開発・実行の仕組み', lesson)
  introUuid = intro.activity_uuid
  first = path(intro)
  second = path(await add(one.id, '開発環境とIDE', [markdown(`## 環境の準備

JDKをインストールします。

## IDEの設定

IDEで使用するJDKを指定します。`)]))

  async function assignment(name: string, type: 'QUIZ' | 'SHORT_ANSWER') {
    const activity = await api.req('POST', `/activities/?coursechapter_id=${one.id}&org_id=${org.id}`, token, {
      name, chapter_id: one.id, activity_type: 'TYPE_ASSIGNMENT', activity_sub_type: 'SUBTYPE_ASSIGNMENT_ANY', published: true,
    })
    const work = await api.req('POST', '/assignments/', token, {
      title: name, description: '## 解答方法\n\n問題を読んでください。', description_format: 'markdown',
      due_date: '2099-12-31', published: true, grading_type: 'NUMERIC',
      org_id: org.id, course_id: course.id, chapter_id: one.id, activity_id: activity.id,
    })
    await api.req('POST', `/assignments/${work.assignment_uuid}/tasks`, token, {
      title: name, description: '設問', hint: '', assignment_type: type, max_grade_value: 100,
      contents: type === 'QUIZ' ? TaskContents.quiz('a') : TaskContents.shortAnswer(['Java']),
    })
    await api.req('PUT', `/assignments/${work.assignment_uuid}`, token, { published: true })
    return path(activity)
  }
  quiz = await assignment('確認クイズ：Javaの仕組みと実行', 'QUIZ')
  practice = await assignment('演習：言語名の入力', 'SHORT_ANSWER')
  const two = await chapter('第2章　変数・データ型・演算子')
  const native = [heading('宣言'), heading('初期化')]
  mixed = path(await add(two.id, '変数の宣言', [...native, markdown('## 宣言')]))
  const reader = await add(two.id, '変数の初期化', native)
  sections = path(reader)
  await api.req('PUT', '/activities/' + reader.activity_uuid, token, { extra_metadata: { reader_layout: 'sections' } })
  const locked = await chapter('制御構文と配列')
  await add(locked.id, '配列の基本', [markdown('## 配列')])
  for (const name of ['標準API', 'オブジェクト指向入門', 'オブジェクト指向実践', 'コレクション',
    '例外と入出力', 'ラムダとStream', '並行性', 'テストと品質', 'デバッグ', 'ビルドツール', '総合演習', '復習']) {
    const ch = await chapter(name)
    await add(ch.id, name + 'の基礎', [markdown('## はじめに')])
  }
  await api.setDrip(token, course.course_uuid, locked.chapter_uuid)
  const shared = sharedStudent()
  const student = await api.login(shared.email, shared.password)
  await api.enroll(student, course.course_uuid)
})

async function centered(page: Page) {
  await expect(page.locator('.lh-activity-nav')).toBeVisible()
  await expect.poll(() => page.evaluate(() => {
    const center = (selector: string) => {
      const box = document.querySelector(selector)!.getBoundingClientRect()
      return box.left + box.width / 2
    }
    return Math.abs(center('.lh-activity-nav') - center('.lh-vt-stage'))
  })).toBeLessThan(2)
}

test('the outline follows both scroll containers and centers the controls', async ({ page }, info) => {
  await page.goto(first)
  const nav = outline(page)
  const target = page.locator('#heading-クラスによる整理')
  for (const focus of [false, true]) {
    const mode = focus ? '集中' : '通常'
    if (focus) await page.getByRole('button', { name: '集中モード', exact: true }).click()
    await expect(active(page)).toHaveText('この章で学ぶこと')
    await expect.poll(async () => Math.abs(await top(nav) - await top(page.locator('.lh-vt-stage')))).toBeLessThan(2)
    await expect(nav.locator('[data-level="3"]')).toHaveCount(0)
    await shot(page, info, '1587-' + mode + '-先頭')
    await target.evaluate(el => el.scrollIntoView())
    await expect(active(page)).toHaveText('クラスによる整理')
    await expect(active(page)).toHaveCSS('font-weight', '600')
    await expect(nav.locator('[data-level="3"]')).toHaveCount(2)
    await expect.poll(() => top(nav)).toBe(focus ? 80 : 140)
    await shot(page, info, '1587-' + mode + '-スクロール')
    await nav.getByText('JDK・JRE・JVM').click()
    await expect(active(page)).toHaveText('JDK・JRE・JVM')
    const bar = page.locator(focus ? '.lh-focus-topbar' : '[data-fixed-activity-bar]')
    await expect(bar).toBeVisible()
    await expect.poll(async () => await top(page.locator('#heading-jdkjrejvm')) -
      await bar.evaluate(el => el.getBoundingClientRect().bottom)).toBeGreaterThan(0)
    await shot(page, info, '1587-' + mode + '-見出し')
    await page.evaluate(() => {
      const area = document.querySelector('.lh-focus') ?? document.scrollingElement!
      area.scrollTop = area.scrollHeight
    })
    await expect(active(page)).toHaveText('まとめ')
    await centered(page)
    if (!focus) {
      await expect.poll(() => top(nav)).toBe(140)
      await expect(active(page)).toBeInViewport()
    }
    await shot(page, info, '1587-' + mode + '-展開')
    await nav.getByRole('button', { name: '目次をたたむ' }).click()
    await centered(page)
    await shot(page, info, '1587-' + mode + '-折りたたみ')
    await page.reload()
    await expect(nav.getByRole('button', { name: '目次を開く' })).toBeVisible()
    if (!focus) await page.goto(first)
  }
  await page.getByRole('button', { name: '目次を開く' }).click()
  await page.getByRole('button', { name: '集中モードを終了' }).click()
  await expect(nav.getByRole('button', { name: '目次を開く' })).toBeVisible()
})

test('near-end jumps stay selected until the reader scrolls in either mode', async ({ page }, info) => {
  const name = 'コンパイルと実行'
  await page.goto(first)
  for (const focus of [false, true]) {
    if (focus) await page.getByRole('button', { name: '集中モード', exact: true }).click()
    await outline(page).getByText(name, { exact: true }).click()
    await expect(active(page)).toHaveText(name)
    await expect(page.locator('#heading-まとめ')).toBeInViewport()
    await shot(page, info, '1587-' + (focus ? '集中' : '通常') + '-末尾付近')
    await page.reload()
    await expect(active(page)).toHaveText(name)
    await page.mouse.move(750, 500)
    await page.mouse.wheel(0, -400)
    await expect(active(page)).not.toHaveText(name)
    await page.mouse.wheel(0, 5000)
    await expect(active(page)).toHaveText('まとめ')
    await page.mouse.wheel(0, -1)
    await expect(active(page)).toHaveText(focus ? 'JVMとOSの関係' : name)
    await page.mouse.wheel(0, 1)
    await expect(active(page)).toHaveText('まとめ')
    await outline(page).getByText(name, { exact: true }).click()
    await expect(active(page)).toHaveText(name)
  }
})

test('a one-screen lesson starts on its first heading in either mode', async ({ page }, info) => {
  await page.goto(second)
  for (const focus of [false, true]) {
    if (focus) await page.getByRole('button', { name: '集中モード', exact: true }).click()
    await expect(page.locator('#heading-環境の準備')).toBeInViewport()
    await expect(page.locator('#heading-ideの設定')).toBeInViewport()
    await expect(active(page)).toHaveText('環境の準備')
    await shot(page, info, '1587-' + (focus ? '集中' : '通常') + '-短いレッスン')
    await outline(page).getByText('IDEの設定').click()
    await expect(active(page)).toHaveText('IDEの設定')
    await page.goto(second + '#heading-環境の準備')
    await expect(active(page)).toHaveText('環境の準備')
  }
})

test('heading links survive direct visits and reload without adding history', async ({ page }) => {
  await page.goto(second)
  await expect(current(page)).toHaveText('開発環境とIDE')
  await page.goto(first)
  await outline(page).getByText('Javaの特徴と用途', { exact: true }).click()
  await outline(page).getByText('クラスによる整理').click()
  const url = page.url()
  expect(decodeURIComponent(new URL(url).hash)).toBe('#heading-クラスによる整理')
  await page.goBack()
  await expect(page).toHaveURL(second)
  await page.goto(url)
  for (const reload of [false, true]) {
    if (reload) await page.reload()
    await expect(active(page)).toHaveText('クラスによる整理')
    await expect.poll(() => top(page.locator('#heading-クラスによる整理'))).toBe(150)
  }
})

test('the existing outlines retain their headings and assignments have none', async ({ page }, info) => {
  for (const url of [mixed, sections]) {
    await page.goto(url)
    await expect(outline(page)).toBeVisible()
    const toc = page.locator(url === mixed ? '.lh-toc' : '.lesson-section-toc-desktop')
    await expect(toc.getByRole('link', { name: '宣言' })).toBeVisible()
    await expect(page.locator(url === mixed ? '#heading-宣言' : '#section-宣言')).toHaveCount(1)
    await expect(outline(page).locator('.imagepit-heading')).toHaveCount(0)
    await shot(page, info, url === mixed ? '1587-標準目次' : '1587-章リーダー')
  }
  for (const url of [quiz, practice]) {
    await page.goto(url)
    await expect(page.locator('.lh-rich-markdown h2').getByText('解答方法')).toBeVisible()
    await expect(page.locator('.lh-rich-markdown h2[id]')).toHaveCount(0)
    await expect(outline(page).locator('.imagepit-heading')).toHaveCount(0)
    await expect(current(page)).toBeVisible()
    await shot(page, info, url === quiz ? '1587-クイズ' : '1587-演習')
  }
})

test('the existing chapter picker navigates below 1280 and panels share the 1536 breakpoint', async ({ page }, info) => {
  await page.goto(first)
  const nav = outline(page)
  await expect(nav).toBeVisible()
  await width(page, 1280)
  await expect(nav).toBeVisible()
  await shot(page, info, '1280-目次')
  for (const size of [1279, 390]) {
    await width(page, size)
    await expect(nav).toBeHidden()
    await expect(page.locator('#heading-クラスによる整理')).toHaveCount(1)
    const button = page.getByRole('button', { name: size === 390 ? 'すべてのアクティビティを表示' : 'すべてのチャプター' })
    await expect(button).toBeVisible()
    await shot(page, info, size + '-目次なし')
    await button.click()
    const destination = page.getByRole('dialog').getByRole('link', { name: /開発環境とIDE/ })
    await expect(destination).toBeVisible()
    await shot(page, info, size + '-章一覧')
    await destination.click()
    await expect(page).toHaveURL(second)
    await page.goto(first)
  }
  await width(page, 1535)
  await expect(nav).toBeVisible()
  for (const panel of ['ノート', 'AI']) {
    const notes = page.getByRole('button', { name: /^ノート/ }).first()
    const ai = page.getByTestId('ask-ai-button')
    if (panel === 'AI' && !(await ai.isVisible())) {
      info.annotations.push({ type: 'unavailable', description: 'The AI panel is disabled' })
      continue
    }
    await (panel === 'AI' ? ai : notes).click()
    const close = panel === 'AI' ? page.locator('.lh-vt-stage + div').getByRole('button', { name: '閉じる' }) : notes
    await expect(close).toBeVisible()
    await expect(nav).toBeHidden()
    await shot(page, info, '1535-' + panel)
    await width(page, 1536)
    await expect(nav).toBeVisible()
    await shot(page, info, '1536-' + panel)
    await width(page, 1535)
    await close.click()
    await expect(nav).toBeVisible()
  }
})

test('selected text links notes back to markdown headings with or without the outline', async ({ page }, info) => {
  for (const [size, name] of [[1587, 'クラスによる整理'], [1279, 'Javaの特徴と用途'], [1587, 'コンパイルと実行']] as const) {
    const nearEnd = name === 'コンパイルと実行'
    await page.setViewportSize({ width: size, height: nearEnd ? 1400 : 952 })
    if (nearEnd) await page.emulateMedia({ reducedMotion: 'no-preference' })
    await page.goto(first)
    const heading = page.locator('#heading-' + name.toLowerCase())
    await heading.evaluate(el => {
      el.scrollIntoView()
      const range = document.createRange()
      const next = el.nextElementSibling!
      range.selectNodeContents(next.querySelector('li') ?? next)
      window.getSelection()!.removeAllRanges()
      window.getSelection()!.addRange(range)
    })
    const saved = page.waitForResponse(r => r.url().includes('/notes/activity/') && r.request().method() === 'POST')
    await page.locator('[data-notes-capture]').click()
    const response = await saved
    expect(response.ok()).toBe(true)
    expect((await response.json()).anchor).toMatchObject({ kind: 'heading', ref: 'heading-' + name.toLowerCase() })
    await page.evaluate(() => window.scrollTo(0, 0))
    await expect(active(page)).toHaveText('この章で学ぶこと')
    await page.locator('[data-notes-panel]').getByRole('button', { name, exact: true }).first().click()
    if (nearEnd) {
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollHeight - innerHeight - scrollY)).toBe(0)
      await expect(heading).not.toHaveClass(/lh-note-target/)
    } else {
      await expect.poll(() => top(heading)).toBe(150)
    }
    await expect(active(page)).toHaveText(name)
    await shot(page, info, size + (nearEnd ? '-末尾付近' : '') + '-ノートから復帰')
  }
})

test('expanded chapters and scroll survive warm and cold lesson navigation', async ({ page }, info) => {
  const shared = sharedStudent()
  await api.completeActivity(await api.login(shared.email, shared.password), introUuid)
  const prefetched = process.env.E2E_OUTLINE_PRODUCTION && page.waitForResponse(response =>
    new URL(response.url()).pathname === second && response.request().headers().rsc === '1' && response.ok())
  await page.goto(first)
  const nav = outline(page)
  const list = nav.locator('.imagepit-outline-list')
  await expect(current(page)).toContainText('完了')
  await nav.getByText('制御構文と配列').click()
  await expect(nav.getByRole('link', { name: /ロック中.*配列の基本/ })).toBeVisible()
  await shot(page, info, '1587-完了とロック')
  await list.evaluate(el => { el.scrollTop = 24 })
  const next = nav.getByRole('link', { name: '開発環境とIDE' })
  await next.focus()
  await next.hover()
  if (prefetched) await (await prefetched).finished()
  const scroll = await list.evaluate(el => el.scrollTop)
  expect(scroll).toBeGreaterThan(0)
  const frames = await page.evaluateHandle(() => {
    const state = { missing: 0, total: 0, stop: false }
    function sample() {
      state.total++
      if (!document.querySelector('.imagepit-outline')?.getClientRects().length) state.missing++
      if (!state.stop) requestAnimationFrame(sample)
    }
    sample()
    return state
  })
  await next.click()
  await expect(current(page)).toHaveText('開発環境とIDE')
  await expect(page.locator('#heading-環境の準備')).toBeVisible()
  const result = await frames.evaluate(state => {
    state.stop = true
    return state
  })
  if (process.env.E2E_OUTLINE_PRODUCTION) {
    expect(result.total).toBeGreaterThan(1)
    expect(result.missing).toBe(0)
  }
  await info.attach('frames', { body: JSON.stringify(result), contentType: 'application/json' })
  await expect.poll(() => list.evaluate(el => el.scrollTop)).toBe(scroll)
  await expect(nav.getByText('配列の基本')).toBeVisible()
  await nav.getByText('変数・データ型・演算子').click()
  // No hover or focus. Click before Next can prefetch the destination.
  await nav.getByText('変数の宣言').evaluate(el => (el as HTMLElement).click())
  await expect(current(page)).toHaveText('変数の宣言')
  await expect(current(page)).toBeInViewport()
  await expect(nav.getByText('配列の基本')).toBeVisible()
  await shot(page, info, '1587-別の章')
  await page.reload()
  await expect(current(page)).toHaveText('変数の宣言')
  await expect(nav.getByText('配列の基本')).toHaveCount(0)
})

test('the current lesson is visible in courses with 67 chapters or 279 activities', async ({ page }, info) => {
  test.setTimeout(240_000)
  const token = await api.login(ADMIN_EMAIL, ADMIN_PASSWORD)
  const org = await api.getOrg()
  for (const count of [67, 279]) {
    const course = await api.createCourse(token, org, { name: count === 67 ? '全67章' : '全279レッスン' })
    let chapter
    let last
    for (let i = 1; i <= count; i++) {
      if (count === 67 || i === 1) chapter = await api.createChapter(token, org, course.id, '単元 ' + i)
      last = await api.req('POST', `/activities/?coursechapter_id=${chapter.id}&org_id=${org.id}`, token, {
        name: 'レッスン ' + i, chapter_id: chapter.id, activity_type: 'TYPE_DYNAMIC',
        activity_sub_type: 'SUBTYPE_DYNAMIC_PAGE', published: true, content: { type: 'doc', content: lesson },
      })
    }
    await page.goto(api.activityPath(course.course_uuid, last.activity_uuid))
    await expect(page.locator('#heading-クラスによる整理')).toHaveCount(1)
    await expect(current(page)).toHaveText('レッスン ' + count)
    await expect(current(page)).toBeInViewport({ ratio: 1 })
    await expect(outline(page).locator(count === 67 ? '.imagepit-chapter' : '.imagepit-lesson')).toHaveCount(count)
    await shot(page, info, '1587-' + count + (count === 67 ? '章' : '件'))
  }
})
