'use client'

import { useEffect, useEffectEvent, useImperativeHandle, useLayoutEffect, useRef, useState, type Ref } from 'react'
import { useTranslation } from 'react-i18next'
import { Button, Skeleton } from '@/design'
import { studyFrameUrl, studyViewport, type StudyDestination, type StudySection } from '@services/imagepitStudy'

export type LearningFrameHandle = {
  leave: () => Promise<boolean>
  refresh: () => void
}

type Props = {
  ref?: Ref<LearningFrameHandle>
  destination: StudyDestination
  title: string
  onSection?: (_section: StudySection) => void
}

type Request =
  | { type: 'leave'; id: number }
  | { type: 'refresh' }
  | { type: 'section'; section: StudySection }
  | { type: 'viewport'; top: number; bottom: number; width: number }

function viewport(frame: HTMLIFrameElement) {
  const clips = [{ top: 0, bottom: window.innerHeight }]
  if (!frame.closest('[role="dialog"]')) {
    const header = document.querySelector('.lh-header-inner')?.getBoundingClientRect()
    const footer = document.querySelector('nav.lh-bottom-bleed')?.getBoundingClientRect()
    if (header) clips[0].top = header.bottom
    if (footer?.height) clips[0].bottom = footer.top
  }
  for (let node = frame.parentElement; node && node !== document.body; node = node.parentElement) {
    if (getComputedStyle(node).overflowY === 'visible') continue
    const top = node.getBoundingClientRect().top + node.clientTop
    clips.push({ top, bottom: top + node.clientHeight })
  }
  return studyViewport(frame.getBoundingClientRect(), clips, window.innerWidth)
}

export default function ImagepitLearningFrame(props: Props) {
  const { i18n } = useTranslation()
  const [attempt, retry] = useState(0)
  const lang = i18n.language || 'en'
  const { destination } = props
  const page = 'section' in destination ? 'trail' : studyFrameUrl(destination, '')
  return (
    <Frame key={`${page}-${attempt}`} {...props} lang={lang} onRetry={() => retry(n => n + 1)} />
  )
}

function Frame({ ref, title, destination, lang, onSection, onRetry }: Props & { lang: string; onRetry: () => void }) {
  const { t } = useTranslation()
  const frame = useRef<HTMLIFrameElement>(null)
  // 初回のURLを保ち、計画と成果の切り替えだけを枠に伝える。
  const [initial] = useState(() => ({ src: studyFrameUrl(destination, lang), lang }))
  const section = 'section' in destination ? destination.section : undefined
  const current = useRef(section)
  const [status, setStatus] = useState<'loading' | 'ready' | 'failed'>('loading')
  const [height, setHeight] = useState(150)
  const sequence = useRef(0)
  const pending = useRef<{ id: number; finish: (_ok: boolean) => void } | null>(null)
  const refreshPending = useRef(false)

  function send(request: Request) {
    frame.current?.contentWindow?.postMessage({ source: 'learnhouse', ...request }, location.origin)
  }

  function leave(action: 'switch' | 'reload') {
    if (status !== 'ready') return Promise.resolve(true)
    if (pending.current) return Promise.resolve(false)
    return new Promise<boolean>(resolve => {
      const id = ++sequence.current
      const timer = window.setTimeout(() => finish(action === 'switch'), 5000)
      function finish(ok: boolean) {
        window.clearTimeout(timer)
        pending.current = null
        resolve(ok)
      }
      pending.current = { id, finish }
      send({ type: 'leave', id })
    })
  }

  useImperativeHandle(ref, () => ({
    leave: () => leave('switch'),
    refresh() {
      if (status === 'ready') send({ type: 'refresh' })
      else refreshPending.current = true
    },
  }))

  const saveBeforeReload = useEffectEvent(() => leave('reload'))
  const reload = useEffectEvent(onRetry)
  useEffect(() => {
    if (lang === initial.lang) return
    let active = true
    void saveBeforeReload().then(ok => { if (active && ok) reload() })
    return () => { active = false }
  }, [lang, initial.lang])

  useLayoutEffect(() => {
    if (status === 'ready' && section && current.current !== section) {
      current.current = section
      send({ type: 'section', section })
    }
  }, [section, status])

  const handleMessage = useEffectEvent((data: MessageEvent['data']) => {
    if (data?.source !== 'learning-ops') return
    switch (data.type) {
      case 'ready':
        setStatus('ready')
        if (refreshPending.current) {
          refreshPending.current = false
          send({ type: 'refresh' })
        }
        break
      case 'height':
        if (Number.isSafeInteger(data.height) && data.height >= 0) setHeight(data.height)
        break
      case 'section':
        if (status === 'ready' && onSection && (data.section === 'plan' || data.section === 'report')) {
          current.current = data.section
          onSection(data.section)
        }
        break
      case 'left':
        if (pending.current && data.id === pending.current.id && typeof data.ok === 'boolean') {
          pending.current.finish(data.ok)
        }
    }
  })

  // 先に受信を開始し、外枠を取り付けた次の描画で iframe を置く。
  const [container, setContainer] = useState<HTMLDivElement | null>(null)
  useLayoutEffect(() => {
    function receive(event: MessageEvent) {
      const source = frame.current?.contentWindow
      if (!source || event.origin !== location.origin || event.source !== source) return
      handleMessage(event.data)
    }
    window.addEventListener('message', receive)
    return () => {
      pending.current?.finish(false)
      window.removeEventListener('message', receive)
    }
  }, [])

  useLayoutEffect(() => {
    if (!container) return
    if (status === 'loading') {
      const timeout = window.setTimeout(() => setStatus('failed'), 10000)
      return () => window.clearTimeout(timeout)
    }
    const element = frame.current!
    if (status !== 'ready') return
    function visibleRange() {
      if (element.getClientRects().length) send({ type: 'viewport', ...viewport(element) })
    }
    visibleRange()
    const observer = new ResizeObserver(visibleRange)
    for (let node: HTMLElement | null = element; node; node = node.parentElement) observer.observe(node)
    window.addEventListener('scroll', visibleRange, true)
    window.addEventListener('resize', visibleRange)
    return () => {
      observer.disconnect()
      window.removeEventListener('scroll', visibleRange, true)
      window.removeEventListener('resize', visibleRange)
    }
  }, [container, status])

  return (
    <div ref={setContainer} className="relative">
      {status === 'loading' && <Skeleton className="absolute inset-0 rounded-lh-card" />}
      {status === 'failed' && (
        <div role="alert" className="flex flex-wrap items-center gap-3 text-sm">
          {t('imagepit.learning.unavailable')}
          <Button onClick={onRetry}>{t('imagepit.learning.retry')}</Button>
        </div>
      )}
      {container && (
        <iframe
          ref={frame} title={title} src={initial.src} tabIndex={0}
          className={`block w-full border-0 ${status === 'ready' ? '' : 'invisible'}`}
          style={{ height: status === 'failed' ? 0 : height }}
        />
      )}
    </div>
  )
}
