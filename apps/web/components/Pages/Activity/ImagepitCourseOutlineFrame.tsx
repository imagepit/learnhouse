'use client'

import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { LockSimple, SidebarSimple } from '@phosphor-icons/react'
import { Button } from '@/design'
import { useLHSession } from '@components/Contexts/LHSessionContext'
import { useAIChatBot, type AIChatBotStateTypes } from '@components/Contexts/AI/AIChatBotContext'
import { useCourseProgress, type CourseProgressModel, type ProgressActivity } from '@components/Pages/Courses/courseProgress'
import { prefetchRouteFull } from '@/lib/navigation/prefetchRoute'
import { useNotesState } from '@/lib/notes/notesBus'
import {
  chapterLabel, collapseKey, followLesson, isCollapsed, openChapters,
  outlineMemory, rememberCollapsed, type OutlineHeading, type OutlineLesson,
} from './imagepitCourseOutline'
import './imagepitCourseOutline.css'

type FrameProps = {
  course: { course_uuid: string }
  activity: OutlineLesson | null
  activityId: string
  orgslug: string
  trailData: unknown
  isFocusMode: boolean
  children: ReactNode
}

export default function ImagepitCourseOutlineFrame(props: FrameProps) {
  const { course, activityId, orgslug, trailData, children } = props
  const model = useCourseProgress({ course, currentActivityId: activityId, orgslug, trailData })
  if (model.flat[model.currentIndex]?.activity.activity_type === 'TYPE_VIDEO') return children
  return <OutlineFrame {...props} model={model} />
}

function OutlineFrame({ course, activity, activityId, isFocusMode, children, model }: FrameProps & { model: CourseProgressModel }) {
  const { t } = useTranslation()
  const notes = useNotesState()
  const ai = useAIChatBot() as AIChatBotStateTypes
  const session = useLHSession()
  const key = collapseKey(session?.data?.user?.user_uuid, isFocusMode)
  const [pref, setPref] = useState(() => ({ key, collapsed: isCollapsed(key) }))
  if (pref.key !== key) setPref({ key, collapsed: isCollapsed(key) })
  const { collapsed } = pref
  const { chapters, focusChapterIndex } = model
  const courseId = course.course_uuid
  const [expanded, setExpanded] = useState(() => openChapters(courseId, focusChapterIndex))
  const list = useRef<HTMLDivElement>(null)
  const body = useRef<HTMLDivElement>(null)
  const tracker = useRef<ReturnType<typeof followLesson>>(undefined)
  const [items, setItems] = useState<OutlineHeading[]>([])
  const [current, setCurrent] = useState<OutlineHeading>()

  useEffect(() => {
    if (!body.current) return
    const lesson = followLesson(body.current, activity, (headings, active) => {
      setItems(headings)
      setCurrent(active)
    })
    tracker.current = lesson
    return lesson?.disconnect
  }, [activity, isFocusMode])

  useLayoutEffect(() => {
    const node = list.current
    if (!node || collapsed) return
    const nav = node.parentElement!
    const scroller = node.closest('.lh-focus') ?? window
    // Limit the sticky list to the visible part of the lesson. The course
    // header takes space at the start, the controls and footer at the end.
    const frame = nav.parentElement!
    const fit = () => {
      const { top, bottom } = frame.getBoundingClientRect()
      nav.style.setProperty('--outline-visible-top', Math.max(0, top) + 'px')
      nav.style.setProperty('--outline-bottom', Math.min(window.innerHeight, bottom) + 'px')
    }
    const restore = () => {
      fit()
      const link = node.querySelector('[aria-current="page"]')
      if (!link || !node.clientHeight) return
      node.scrollTop = outlineMemory(courseId).scrollTop
      const bounds = node.getBoundingClientRect()
      const rect = link.getBoundingClientRect()
      if (rect.top < bounds.top || rect.bottom > bounds.bottom) {
        node.scrollTop += rect.top - bounds.top - (bounds.height - rect.height) / 2
      }
    }
    restore()
    const resize = new ResizeObserver(restore)
    resize.observe(node)
    resize.observe(frame)
    scroller.addEventListener('scroll', fit, { passive: true })
    return () => {
      resize.disconnect()
      scroller.removeEventListener('scroll', fit)
    }
  }, [courseId, activityId, collapsed, isFocusMode, items.length])

  function toggleChapter(index: number) {
    const { expanded: manual } = outlineMemory(courseId)
    if (manual.has(index)) manual.delete(index)
    else manual.add(index)
    setExpanded(openChapters(courseId, focusChapterIndex))
  }

  const title = t('imagepit.course_outline.title')
  return (
    <div className="imagepit-outline-frame" data-outline={collapsed ? 'collapsed' : 'expanded'}
      data-panel={notes.open || ai?.isSidePanelOpen}>
      <nav className="imagepit-outline" aria-label={title}>
        <div className="flex items-center justify-between ps-1 mb-2 text-xs font-semibold">
          {!collapsed && title}
          <Button variant="ghost" size="icon" aria-expanded={!collapsed}
            aria-label={t(collapsed ? 'imagepit.course_outline.expand' : 'imagepit.course_outline.collapse')}
            onClick={() => {
              rememberCollapsed(key, !collapsed)
              setPref({ key, collapsed: !collapsed })
            }}>
            <SidebarSimple size={16} />
          </Button>
        </div>
        {!collapsed && (
          <div ref={list} className="imagepit-outline-list"
            onScroll={event => { outlineMemory(courseId).scrollTop = event.currentTarget.scrollTop }}>
            {chapters.map(ch => {
              const label = chapterLabel(ch.chapter.name, ch.index + 1)
              const open = expanded.has(ch.index)
              const name = <><span>{label.number}</span><span>{label.title}</span></>
              return (
                <div key={ch.chapter.id}>
                  {ch.current ? <div className="imagepit-chapter text-neutral-950">{name}</div> : (
                    <button className="imagepit-chapter" type="button" aria-expanded={open}
                      onClick={() => toggleChapter(ch.index)}>{name}</button>
                  )}
                  {open && <ul className="imagepit-lessons">
                    {ch.activities.map(item => (
                      <li key={item.activity.activity_uuid}>
                        <LessonLink item={item} />
                        {item.current && <HeadingLinks items={items} current={current} onJump={h => tracker.current?.jump(h)} />}
                      </li>
                    ))}
                  </ul>}
                </div>
              )
            })}
          </div>
        )}
      </nav>
      <div className="min-w-0" ref={body}>{children}</div>
    </div>
  )
}

function LessonLink({ item }: { item: ProgressActivity }) {
  const { t } = useTranslation()
  const router = useRouter()
  const prefetch = () => prefetchRouteFull(router, item.href)
  return (
    <Link href={item.href} prefetch={false} onMouseEnter={prefetch} onFocus={prefetch}
      className="imagepit-lesson" aria-current={item.current ? 'page' : undefined}>
      {item.locked ? (
        <LockSimple className="imagepit-marker" size={14} aria-hidden />
      ) : (
        <span className={`imagepit-marker imagepit-dot ${item.done ? 'lh-t-progress bg-teal-500' : ''}`} />
      )}
      {item.locked && <span className="sr-only">{t('imagepit.course_outline.locked')}</span>}
      {item.done && <span className="sr-only">{t('imagepit.course_outline.completed')}</span>}
      {item.activity.name}
    </Link>
  )
}

function HeadingLinks({ items, current, onJump }: {
  items: OutlineHeading[]
  current?: OutlineHeading
  onJump: (_heading: OutlineHeading) => void
}) {
  return items.map(h => {
    if (h.level === 3 && (!h.parentId || h.parentId !== current?.parentId)) return null
    return (
      <a key={h.id} className="imagepit-heading" data-level={h.level}
        aria-current={current?.id === h.id ? 'location' : undefined}
        href={'#' + encodeURIComponent(h.id)}
        onClick={event => {
          if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
          event.preventDefault()
          history.replaceState(history.state, '', event.currentTarget.href)
          onJump(h)
        }}>
        {h.text}
      </a>
    )
  })
}
