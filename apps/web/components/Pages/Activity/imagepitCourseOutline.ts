import type { JSONContent } from '@tiptap/core'
import { computeHeadingIds, type HeadingEntry } from '@components/Objects/Activities/DynamicCanva/headingIds'

export function chapterLabel(name: string, position: number) {
  const prefix = /^第(\d+)章\s*/.exec(name)
  const title = prefix && Number(prefix[1]) === position ? name.slice(prefix[0].length) : name
  return { number: String(position).padStart(2, '0'), title: title || name }
}

export type OutlineLesson = {
  activity_sub_type: string
  extra_metadata?: { reader_layout?: string }
  content: JSONContent | string
}

function hasHeading(node: JSONContent): boolean {
  return node.type === 'heading' || !!node.content?.some(hasHeading)
}

function usesMarkdownOutline(activity?: OutlineLesson | null) {
  if (activity?.activity_sub_type !== 'SUBTYPE_DYNAMIC_PAGE' ||
      activity.extra_metadata?.reader_layout === 'sections') return false
  const { content } = activity
  try {
    return !hasHeading(typeof content === 'string' ? JSON.parse(content) : content)
  } catch {
    return false
  }
}

export type OutlineHeading = HeadingEntry & { element: HTMLElement; parentId?: string }

export function collectHeadings(root: HTMLElement): OutlineHeading[] {
  const elements = root.querySelectorAll<HTMLElement>(
    '[data-lesson-content] .node-blockRichMarkdown .lh-rich-markdown > :is(h2, h3)'
  )
  // One document for the whole lesson, including repeated names across blocks.
  const headings = computeHeadingIds({
    descendants(visit) {
      elements.forEach(({ tagName, textContent }, pos) => {
        visit({ type: { name: 'heading' }, attrs: { level: tagName.slice(1) }, textContent }, pos)
      })
    },
  })
  let parentId: string | undefined
  return headings.map(heading => {
    const element = elements[heading.pos]
    if (element.id !== heading.id) element.id = heading.id
    if (heading.level === 2) parentId = heading.id
    return { ...heading, element, parentId }
  })
}

export function currentHeading(headings: OutlineHeading[], offset: number, atEnd: boolean) {
  if (atEnd) return headings.at(-1)
  return headings.findLast(h => h.element.getBoundingClientRect().top <= offset) ?? headings[0]
}

export function followLesson(root: HTMLElement, activity: OutlineLesson | null,
  update: (_items: OutlineHeading[], _current?: OutlineHeading) => void) {
  if (!usesMarkdownOutline(activity)) {
    update([])
    return
  }
  const shell = root.closest<HTMLElement>('.lh-focus')
  const scroller = shell ?? window
  let items: OutlineHeading[] = []
  let frame = 0
  let pendingHash = location.hash
  const measure = () => {
    frame = 0
    const end = root.getBoundingClientRect().bottom <= window.innerHeight + 2
    update(items, currentHeading(items, shell ? 100 : 154, end))
  }
  const schedule = () => {
    if (!frame) frame = requestAnimationFrame(measure)
  }
  const collect = () => {
    items = collectHeadings(root)
    const target = items.find(h => '#' + encodeURIComponent(h.id) === pendingHash)
    if (target) {
      pendingHash = ''
      target.element.scrollIntoView({ block: 'start' })
    }
    schedule()
  }
  const mutations = new MutationObserver(records => {
    // Notes and AI update alongside the lesson, sometimes on each keystroke.
    const stage = root.querySelector('.lh-vt-stage')
    if (records.some(({ target }) => !stage || stage.contains(target) || target.contains(stage))) {
      collect()
    }
  })
  mutations.observe(root, { childList: true, subtree: true, characterData: true })
  const resize = new ResizeObserver(schedule)
  resize.observe(root)
  scroller.addEventListener('scroll', schedule, { passive: true })
  window.addEventListener('resize', schedule)
  collect()
  return () => {
    mutations.disconnect()
    resize.disconnect()
    scroller.removeEventListener('scroll', schedule)
    window.removeEventListener('resize', schedule)
    cancelAnimationFrame(frame)
    for (const { element, id } of items) {
      if (element.id === id) element.removeAttribute('id')
    }
  }
}

export function collapseKey(user: string | undefined, focus: boolean) {
  return `imagepit:course-outline:${user || 'anon'}:${focus ? 'focus' : 'normal'}`
}

const temporary = new Map<string, boolean>()

export function isCollapsed(key: string) {
  try {
    return temporary.get(key) ?? localStorage.getItem(key) === '1'
  } catch {
    return false
  }
}

export function rememberCollapsed(key: string, value: boolean) {
  try {
    localStorage.setItem(key, value ? '1' : '0')
    temporary.delete(key)
  } catch {
    temporary.set(key, value)
  }
}

// Only manual expansion is remembered. The current chapter is always open.
const courses = new Map<string, { expanded: Set<number>; scrollTop: number }>()

export function outlineMemory(course: string) {
  let memory = courses.get(course)
  if (!memory) {
    memory = { expanded: new Set(), scrollTop: 0 }
    courses.set(course, memory)
  }
  return memory
}

export function openChapters(course: string, current: number) {
  return new Set([...outlineMemory(course).expanded, current])
}
