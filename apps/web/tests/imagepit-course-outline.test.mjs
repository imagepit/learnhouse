import { expect, test } from 'bun:test'
import { Window } from 'happy-dom'
import {
  chapterLabel, chapterLabels, collapseKey, collectHeadings, currentHeading, followLesson,
  isCollapsed, openChapters, outlineMemory, rememberCollapsed,
} from '../components/Pages/Activity/imagepitCourseOutline.ts'

const browser = new Window()
const block = html => `<div class="node-blockRichMarkdown"><div class="lh-rich-markdown">${html}</div></div>`
function lesson() {
  const root = browser.document.createElement('div')
  root.innerHTML = `
    ${block('<h2>Outside</h2>')}
    <div data-lesson-content>
      ${block('<h1>Title</h1><h2>準備</h2><h3>確認</h3><div><h3>Step</h3></div>')}
      <div class="lh-rich-markdown"><h2>Quiz</h2></div>
      ${block('<h2>確認</h2><h3>確認 2</h3><aside><h2>Hint</h2></aside><h4>Detail</h4>')}
    </div>`
  return root
}

test('one sequence of unique ids covers only direct markdown headings across blocks', () => {
  const root = lesson()
  const items = collectHeadings(root)
  expect(items.map(h => h.text)).toEqual(['準備', '確認', '確認', '確認 2'])
  expect(items.map(h => h.element.id)).toEqual(['heading-準備', 'heading-確認', 'heading-確認-2', 'heading-確認-2-2'])
  expect(items[1].parentId).toBe(items[0].id)
  expect(items[3].parentId).toBe(items[2].id)
  expect(root.querySelectorAll('[id]')).toHaveLength(4)
})

test('section reader and mixed native headings keep ownership of their ids', () => {
  const root = lesson()
  const mixed = { type: 'doc', content: [{ type: 'blockRichMarkdown' }, { type: 'blockquote', content: [{ type: 'heading' }] }] }
  for (const data of [
    { content: mixed }, { content: JSON.stringify(mixed) },
    { content: {}, extra_metadata: { reader_layout: 'sections' } },
    { content: {}, activity_sub_type: 'SUBTYPE_ASSIGNMENT_ANY' },
  ]) {
    let items
    followLesson(root, { activity_sub_type: 'SUBTYPE_DYNAMIC_PAGE', ...data }, result => { items = result })
    expect(items).toEqual([])
    expect(root.querySelectorAll('[id]')).toHaveLength(0)
  }
})

test('the reading line selects a heading until the scroll area reaches its bottom', () => {
  const items = collectHeadings(lesson())
  items.forEach(({ element }, i) => { element.getBoundingClientRect = () => ({ top: 100 + i * 50 }) })
  const area = { scrollTop: 400, scrollHeight: 1400, clientHeight: 952 }
  expect(currentHeading(items, 50, area)).toBe(items[0])
  expect(currentHeading(items, 150, area)).toBe(items[1])
  area.scrollTop = 447
  expect(currentHeading(items, 150, area)).toBe(items[1])
  area.scrollTop = 447.75
  expect(currentHeading(items, 150, area)).toBe(items[3])
  expect(currentHeading([], 150, area)).toBeUndefined()
})

test('a short lesson or a lesson at the top starts on its first heading', () => {
  const items = collectHeadings(lesson())
  const area = { scrollTop: 0, scrollHeight: 952, clientHeight: 952 }
  expect(currentHeading(items, 154, area)).toBe(items[0])
  expect(currentHeading(items, 100, { ...area, scrollHeight: 2000 })).toBe(items[0])
})

test('an explicit heading wins at the bottom in normal and focus mode', () => {
  const items = collectHeadings(lesson())
  const area = { scrollTop: 448, scrollHeight: 1400, clientHeight: 952 }
  for (const offset of [154, 100]) {
    expect(currentHeading(items, offset, area, items[2].id)).toBe(items[2])
    expect(currentHeading(items, offset, area)).toBe(items[3])
  }
})

test('章を外しても章名の番号を使い、番号のない章は直前の続きにする', () => {
  const chapters = ['導入', '第2章　変数', '条件分岐', '第5章　配列', 'メソッド', 'まとめ'].map(name => ({ name }))
  const labels = chapterLabels(chapters)
  expect(labels.map(ch => ch.displayNumber)).toEqual([1, 2, 3, 5, 6, 7])
  expect(labels[3].displayTitle).toBe('配列')
  expect(labels[4].displayTitle).toBe('メソッド')
  expect(chapterLabels([{ name: '第10章 入門' }])[0]).toEqual({ displayNumber: 10, displayTitle: '入門' })
})

test('only a matching chapter prefix is removed', () => {
  expect(chapterLabel('第1章　Java概要', 1)).toEqual({ number: '01', title: 'Java概要' })
  expect(chapterLabel('第2章　Java概要', 1).title).toBe('第2章　Java概要')
  expect(chapterLabel('まとめ', 12)).toEqual({ number: '12', title: 'まとめ' })
})

test('collapse is remembered per learner and mode even when storage fails', () => {
  const original = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
  const key = collapseKey('learner', true)
  try {
    Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: browser.localStorage })
    rememberCollapsed(key, true)
    expect(browser.localStorage.getItem(key)).toBe('1')
    expect(isCollapsed(key)).toBe(true)
    expect(isCollapsed(collapseKey('learner', false))).toBe(false)
    expect(isCollapsed(collapseKey('other', true))).toBe(false)
    Object.defineProperty(globalThis, 'localStorage', { get() { throw new Error('storage disabled') } })
    rememberCollapsed(key, true)
    expect(isCollapsed(key)).toBe(true)
    rememberCollapsed(key, false)
    expect(isCollapsed(key)).toBe(false)
  } finally {
    if (original) Object.defineProperty(globalThis, 'localStorage', original)
    else delete globalThis.localStorage
  }
})

test('the new chapter opens alongside manually expanded chapters in this course', () => {
  const memory = outlineMemory('course')
  memory.expanded.add(3)
  memory.scrollTop = 236
  expect(openChapters('course', 0)).toEqual(new Set([3, 0]))
  expect(openChapters('course', 1)).toEqual(new Set([3, 1]))
  expect(outlineMemory('course').scrollTop).toBe(236)
  expect(openChapters('other', 1)).toEqual(new Set([1]))
})
