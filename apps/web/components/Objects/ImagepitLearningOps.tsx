'use client'

import type { MouseEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { useQuery } from '@tanstack/react-query'
import { ArrowSquareOut, CalendarBlank, ChartLineUp } from '@phosphor-icons/react'
import toast from 'react-hot-toast'
import { buttonClass } from '@/design'
import { learningOpsInfo, studyLinks } from '@services/imagepitStudy'

export function StudyLinks({ userId }: { userId: number }) {
  const { t } = useTranslation()
  const { data, isError } = useQuery({
    queryKey: ['learning-ops', userId],
    queryFn: studyLinks,
    retry: false,
    gcTime: 0,
  })
  if (isError || (!data?.plan && !data?.report)) return null
  return (
    <div className="flex flex-wrap gap-2 pt-2 pb-5">
      {data.plan && (
        <a className={buttonClass()} href="/learning-ops/?section=plan">
          <CalendarBlank size={16} />{t('imagepit.learning.plan')}
        </a>
      )}
      {data.report && (
        <a className={buttonClass()} href="/learning-ops/?section=report">
          <ChartLineUp size={16} />{t('imagepit.learning.report')}
        </a>
      )}
    </div>
  )
}

type Destination =
  | { groupId: number }
  | { learnerId: number; name: string; compact?: boolean }
  | { courseUuid: string }

export function LearningOpsLink(props: Destination) {
  const { t } = useTranslation()
  const learner = 'learnerId' in props
  const path = learner ? `learners/${props.learnerId}`
    : 'groupId' in props ? `groups/${props.groupId}`
      : `courses/${encodeURIComponent(props.courseUuid)}/gradebook`
  const label = learner ? t('imagepit.learning.record')
    : 'groupId' in props ? t('imagepit.learning.schedule') : t('imagepit.learning.grades')

  async function open(event: MouseEvent<HTMLAnchorElement>) {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    event.preventDefault()
    const link = event.currentTarget
    try {
      await learningOpsInfo('session')
      if (link.isConnected) window.location.assign(link.href)
    } catch {
      toast.error(t('imagepit.learning.unavailable'))
    }
  }

  return (
    <a className={buttonClass('secondary', learner ? 'sm' : 'md')} href={`/learning-ops/${path}`} onClick={open}
      aria-label={learner ? t('imagepit.learning.openNamed', { name: props.name }) : undefined}>
      <ArrowSquareOut size={15} />
      <span className={learner && props.compact ? 'hidden md:inline' : undefined}>{label}</span>
    </a>
  )
}
