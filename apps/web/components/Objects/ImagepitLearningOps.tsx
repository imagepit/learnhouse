'use client'

import { useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { useQuery } from '@tanstack/react-query'
import { CalendarBlank, ChartBar, ChartLineUp, NotePencil } from '@phosphor-icons/react'
import { Button, Modal, SubTabs, useSubTab } from '@/design'
import { studyTabs, type StudySection } from '@services/imagepitStudy'
import ImagepitLearningFrame, { type LearningFrameHandle } from './ImagepitLearningFrame'

type Tab = 'progress' | StudySection

export function StudyTabs({ userId, children }: { userId?: number; children: ReactNode }) {
  const { t } = useTranslation()
  const [chosen, setTab] = useSubTab<Tab>('progress', ['progress', 'plan', 'report'])
  const { data } = useQuery({
    queryKey: ['learning-ops', userId],
    queryFn: studyTabs,
    enabled: !!userId,
    retry: false,
    gcTime: 0,
    staleTime: 30_000,
    refetchOnWindowFocus: query => query.state.data ? true : 'always',
  })
  const frame = useRef<LearningFrameHandle>(null)
  const tab = chosen !== 'progress' && data?.[chosen] ? chosen : 'progress'
  const tabbed = data?.plan || data?.report
  const [section, setSection] = useState<StudySection>()
  if (tab !== 'progress' && tab !== section) setSection(tab)

  async function select(next: Tab) {
    if (tab === next) return
    if (tab !== 'progress' && frame.current && !(await frame.current.leave())) return
    setTab(next)
  }

  return (
    <>
      {tabbed && (
        <SubTabs<Tab>
          items={[
            { key: 'progress', label: t('imagepit.learning.progress'), icon: <ChartBar size={15} /> },
            { key: 'plan', label: t('imagepit.learning.plan'), icon: <CalendarBlank size={15} />, hidden: !data?.plan },
            { key: 'report', label: t('imagepit.learning.report'), icon: <ChartLineUp size={15} />, hidden: !data?.report },
          ]}
          value={tab}
          onChange={next => void select(next)}
          ariaLabel={t('imagepit.learning.tabs')}
          idPrefix="study"
          className="pt-2 pb-5"
        />
      )}
      <div
        role={tabbed ? 'tabpanel' : undefined}
        id={tabbed ? 'study-panel-progress' : undefined}
        aria-labelledby={tabbed ? 'study-tab-progress' : undefined}
        hidden={tab !== 'progress'}
      >
        {children}
      </div>
      {section && tabbed && (
        <div role="tabpanel" id={`study-panel-${section}`} aria-labelledby={`study-tab-${section}`} hidden={tab === 'progress'}>
          <ImagepitLearningFrame
            key={userId}
            ref={frame}
            destination={{ section }}
            title={t(`imagepit.learning.${section}`)}
            onSection={next => { if (tab !== 'progress' && data?.[next]) setTab(next) }}
          />
        </div>
      )}
    </>
  )
}

export function LearnerStudyView({ learnerId, name, compact }: { learnerId: number; name: string; compact?: boolean }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  // 大画面では左右の余白を含め、記録を2列で表示できる幅を確保する。
  const title = t('imagepit.learning.title', { name })
  return (
    <>
      <Button
        size="sm" icon={<NotePencil size={14} />} onClick={() => setOpen(true)}
        aria-label={t('imagepit.learning.openNamed', { name })}
      >
        {compact ? <span className="hidden md:inline">{t('imagepit.learning.record')}</span> : t('imagepit.learning.open')}
      </Button>
      <Modal
        isDialogOpen={open}
        onOpenChange={setOpen}
        size="full"
        customWidth="lg:min-w-[min(90vw,66.5rem)]"
        icon={<NotePencil size={16} />}
        dialogTitle={title}
        dialogDescription={t('imagepit.learning.description')}
        dialogContent={<ImagepitLearningFrame destination={{ learnerId }} title={title} />}
      />
    </>
  )
}
