import type { JSONContent } from '@tiptap/core'
import { computeHeadingIds, type HeadingEntry } from '@components/Objects/Activities/DynamicCanva/headingIds'

const chapterPrefix = /^第(\d+)章\s*/

export function chapterLabels(chapters: { name: string }[]) {
  let previous = 0
  return chapters.map(({ name }) => {
    const prefix = chapterPrefix.exec(name)
    const displayNumber = prefix ? Number(prefix[1]) : previous + 1
    previous = displayNumber
    return { displayNumber, displayTitle: prefix ? name.slice(prefix[0].length) : name }
  })
}

export function chapterLabel(name: string, position: number) {
  const prefix = chapterPrefix.exec(name)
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

type ScrollArea = Pick<Element, 'scrollTop' | 'clientHeight' | 'scrollHeight'>

export function currentHeading(headings: OutlineHeading[], offset: number, area: ScrollArea, destination?: string) {
  const target = destination && headings.find(h => h.id === destination)
  if (target) return target
  const max = area.scrollHeight - area.clientHeight
  if (area.scrollTop <= 0 || max <= 0) return headings[0]
  if (max - area.scrollTop < 1) return headings.at(-1)
  return headings.findLast(h => h.element.getBoundingClientRect().top <= offset) ?? headings[0]
}

export function followLesson(root: HTMLElement, activity: OutlineLesson | null,
  update: (_items: OutlineHeading[], _current?: OutlineHeading) => void) {
  if (!usesMarkdownOutline(activity)) {
    update([])
    return
  }
  const shell = root.closest<HTMLElement>('.lh-focus')
  const scroller = shell ?? document
  const area = shell ?? document.scrollingElement ?? document.documentElement
  let destination: { id: string; top: number; moving?: boolean } | undefined
  let items: OutlineHeading[] = []
  let frame = 0
  let pendingHash = location.hash
  const measure = () => {
    frame = 0
    update(items, currentHeading(items, shell ? 100 : 154, area, destination?.id))
  }
  const schedule = () => {
    if (!frame) frame = requestAnimationFrame(measure)
  }
  const jump = (heading: OutlineHeading) => {
    heading.element.scrollIntoView({ block: 'start', behavior: 'instant' })
    destination = { id: heading.id, top: area.scrollTop }
    schedule()
  }
  const followHash = () => {
    const target = items.find(h => '#' + encodeURIComponent(h.id) === pendingHash)
    if (target) {
      pendingHash = ''
      jump(target)
    }
  }
  const hashChanged = () => {
    pendingHash = location.hash
    followHash()
  }
  // Notes mark the heading just after starting a possibly smooth scroll.
  const notes = new MutationObserver(records => {
    for (const { target } of records) {
      const heading = items.find(h => h.element === target)
      if (!heading?.element.classList.contains('lh-note-target')) continue
      const margin = parseFloat(getComputedStyle(heading.element).scrollMarginTop)
      const start = area.scrollTop + heading.element.getBoundingClientRect().top - margin
      const top = Math.max(0, Math.min(start, area.scrollHeight - area.clientHeight))
      destination = Math.abs(area.scrollTop - top) <= 1
        ? { id: heading.id, top: area.scrollTop }
        : { id: heading.id, top, moving: true }
      schedule()
    }
  })
  const scrolled = (event: Event) => {
    if (destination?.moving) {
      // A smooth scroll can end early if the reader interrupts it.
      const arrived = Math.abs(area.scrollTop - destination.top) <= 1
      if (event.type === 'scrollend' || (!('onscrollend' in scroller) && arrived)) {
        destination = arrived ? { id: destination.id, top: area.scrollTop } : undefined
      }
    } else if (destination && area.scrollTop !== destination.top) {
      destination = undefined
    }
    schedule()
  }
  const collect = () => {
    items = collectHeadings(root)
    notes.disconnect()
    for (const { element } of items) notes.observe(element, { attributeFilter: ['class'] })
    followHash()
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
  scroller.addEventListener('scrollend', scrolled)
  scroller.addEventListener('scroll', scrolled, { passive: true })
  window.addEventListener('hashchange', hashChanged)
  window.addEventListener('resize', schedule)
  collect()
  const disconnect = () => {
    notes.disconnect()
    mutations.disconnect()
    resize.disconnect()
    scroller.removeEventListener('scrollend', scrolled)
    scroller.removeEventListener('scroll', scrolled)
    window.removeEventListener('hashchange', hashChanged)
    window.removeEventListener('resize', schedule)
    cancelAnimationFrame(frame)
    for (const { element, id } of items) {
      if (element.id === id) element.removeAttribute('id')
    }
  }
  return { jump, disconnect }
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
