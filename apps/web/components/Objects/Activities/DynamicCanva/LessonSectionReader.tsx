'use client'

import { useCallback, useEffect, useRef, useState, type MouseEvent, type ReactNode } from 'react'
import { SectionTableOfContents } from './SectionTableOfContents'
import { readerHref, resolveReaderLocation, type LessonSection } from './lessonSections'
import { useLHSession } from '@components/Contexts/LHSessionContext'
import { STUDIED_AFTER, afterVisibleFor } from '@/lib/imagepitStudy'
import { recordStudySection } from '@services/imagepitStudy'

interface ReaderProps {
  sections: LessonSection[]
  chapterLabel?: string
  /** IMAGEPIT: the lesson to record study for. */
  studyActivity?: string
  renderSection: (section: LessonSection) => ReactNode
}

/** IMAGEPIT: tells the API what was studied. Reading goes on whatever comes of it. */
function useStudyRecord(activityUuid?: string) {
  const session = useLHSession() as any
  const token = useRef<string | undefined>(undefined)
  useEffect(() => {
    token.current = session?.data?.tokens?.access_token
  })
  return useCallback((sectionId: string, finished: boolean) => {
    const preview = new URLSearchParams(window.location.search).get('preview') === 'editor'
    if (!activityUuid || !token.current || preview) return
    recordStudySection({ activity_uuid: activityUuid, section_id: sectionId, finished }, token.current).catch(() => {})
  }, [activityUuid])
}

export default function LessonSectionReader({ sections, chapterLabel, studyActivity, renderSection }: ReaderProps) {
  const [hash, setHash] = useState('')
  const [ready, setReady] = useState(false)
  const reader = useRef<HTMLDivElement>(null)
  const body = useRef<HTMLDivElement>(null)
  const { sectionId, headingId } = resolveReaderLocation(sections, hash)
  const index = sections.findIndex(section => section.id === sectionId)
  const section = sections[index]
  const targetId = headingId ?? sectionId

  useEffect(() => {
    function sync() {
      setHash(window.location.hash)
      setReady(true)
    }
    sync()
    window.addEventListener('hashchange', sync)
    window.addEventListener('popstate', sync)
    return () => {
      window.removeEventListener('hashchange', sync)
      window.removeEventListener('popstate', sync)
    }
  }, [])

  useEffect(() => {
    if (!ready || !hash || !targetId || !body.current) return
    const root = body.current
    const anchor = targetId
    const observer = new MutationObserver(reveal)
    let frame = 0

    function reveal() {
      const target = root.querySelector<HTMLElement>('#' + CSS.escape(anchor))
      if (!target) return
      observer.disconnect()
      frame = requestAnimationFrame(() => {
        target.focus({ preventScroll: true })
        const scrollTarget = headingId ? target : reader.current
        scrollTarget?.scrollIntoView({ block: 'start' })
      })
    }

    observer.observe(root, { childList: true, subtree: true })
    reveal()
    return () => {
      observer.disconnect()
      cancelAnimationFrame(frame)
    }
  }, [hash, headingId, ready, targetId])

  const record = useStudyRecord(studyActivity)
  useEffect(() => {
    if (!ready || !sectionId) return
    return afterVisibleFor(STUDIED_AFTER, () => record(sectionId, false))
  }, [ready, record, sectionId])

  if (!section) return null

  function navigate(event: MouseEvent<HTMLAnchorElement>) {
    if (event.button || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey || event.defaultPrevented) return
    event.preventDefault()
    const nextHash = event.currentTarget.getAttribute('href')
    if (!nextHash) return
    if (window.location.hash !== nextHash) {
      window.history.pushState(null, '', nextHash)
      setHash(nextHash)
      return
    }
    const target = targetId && body.current?.querySelector<HTMLElement>('#' + CSS.escape(targetId))
    if (target) {
      target.focus({ preventScroll: true })
      const scrollTarget = headingId ? target : reader.current
      scrollTarget?.scrollIntoView({ block: 'start' })
    }
  }

  const previous = sections[index - 1]
  const next = sections[index + 1]
  return <div className="lesson-section-reader" ref={reader}>
    <SectionTableOfContents sections={sections} chapterLabel={chapterLabel} current={section} body={body} onNavigate={navigate} />
    <div className="lesson-section-body" ref={body}>
      {renderSection(section)}
      {(previous || next) && <nav className="lesson-section-nav" aria-label="セクション移動">
        {previous && <a href={readerHref(previous.id)} onClick={navigate}>
          <span>← 前のセクション</span><strong>{previous.title}</strong>
        </a>}
        {next && <a href={readerHref(next.id)} className="lesson-section-next" onClick={event => {
          navigate(event)
          // Opening it in another tab leaves this section on screen.
          if (event.defaultPrevented) record(section.id, true)
        }}>
          <span>次のセクション →</span><strong>{next.title}</strong>
        </a>}
      </nav>}
    </div>
  </div>
}
