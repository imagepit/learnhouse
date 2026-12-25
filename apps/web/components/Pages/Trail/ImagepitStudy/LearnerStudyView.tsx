'use client'
import React, { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { CalendarBlank, ChartLineUp, NotePencil, WarningCircle } from '@phosphor-icons/react'
import { Button, EmptyState, Modal, Skeleton, SubTabs } from '@/design'
import { listLearnerStudyPlans, listStudyReports, studyKeys } from '@services/imagepitStudy'
import StudyPlan from './StudyPlan'
import StudyReport from './StudyReport'

type Learner = { learnerId: number; name: string; orgId?: number; orgslug: string; accessToken?: string }

/** Opens one learner's study plan, shared notes and learning results, for managers and admins. */
export default function LearnerStudyView({ compact = false, ...learner }: Learner & { compact?: boolean }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  return (
    <>
      <Button
        size="sm" icon={<NotePencil size={14} />} onClick={() => setOpen(true)}
        aria-label={t('imagepit.study.learner.openNamed', { name: learner.name })}
      >
        {compact ? <span className="hidden md:inline">{t('imagepit.study.learner.record')}</span> : t('imagepit.study.learner.open')}
      </Button>
      <Modal
        isDialogOpen={open}
        onOpenChange={setOpen}
        size="full"
        icon={<NotePencil size={16} />}
        dialogTitle={t('imagepit.study.learner.title', { name: learner.name })}
        dialogDescription={t('imagepit.study.learner.description')}
        dialogContent={<LearnerRecords {...learner} />}
      />
    </>
  )
}

type Tab = 'plan' | 'report'

function LearnerRecords(learner: Learner) {
  const { t } = useTranslation()
  const [tab, setTab] = useState<Tab>('plan')
  const [planId, setPlanId] = useState<number>()
  const select = (next: Tab, plan?: number) => {
    setPlanId(plan)
    setTab(next)
  }
  return (
    <>
      <SubTabs<Tab>
        items={[
          { key: 'plan', label: t('imagepit.study.title'), icon: <CalendarBlank size={15} /> },
          { key: 'report', label: t('imagepit.study.report.title'), icon: <ChartLineUp size={15} /> },
        ]}
        value={tab}
        onChange={select}
        ariaLabel={t('imagepit.study.learner.tabs')}
        idPrefix="learner-study"
        className="pb-5"
      />
      <div role="tabpanel" id={`learner-study-panel-${tab}`} aria-labelledby={`learner-study-tab-${tab}`}>
        {tab === 'plan' ? <LearnerPlans {...learner} initialId={planId} /> : <LearnerReports {...learner} onPlan={(plan) => select('plan', plan)} />}
      </div>
    </>
  )
}

function LearnerPlans({ learnerId, orgId, orgslug, accessToken, initialId }: Learner & { initialId?: number }) {
  const { t } = useTranslation()
  const { data: plans, isError, refetch } = useQuery({
    queryKey: studyKeys.learner(learnerId, orgId ?? 0),
    queryFn: () => listLearnerStudyPlans(learnerId, orgId as number, accessToken),
    enabled: !!orgId && !!accessToken,
    staleTime: 0,
  })
  if (plans?.length) {
    return <StudyPlan plans={plans} initialId={initialId} orgslug={orgslug} accessToken={accessToken} learnerId={learnerId} />
  }
  if (plans) return <None title={t('imagepit.study.learner.none')} hint={t('imagepit.study.learner.noneHint')} />
  return <Loading failed={isError} onRetry={() => void refetch()} />
}

function LearnerReports({ learnerId, orgId, orgslug, accessToken, onPlan }: Learner & { onPlan: (_planId: number) => void }) {
  const { t } = useTranslation()
  const { data: reports, isError, refetch } = useQuery({
    queryKey: studyKeys.reports(learnerId, orgId ?? 0),
    queryFn: () => listStudyReports(orgId as number, learnerId, accessToken),
    enabled: !!orgId && !!accessToken,
    staleTime: 0,
  })
  if (reports?.length) {
    return <StudyReport reports={reports} orgslug={orgslug} accessToken={accessToken} learnerId={learnerId} onPlan={onPlan} />
  }
  if (reports) return <None title={t('imagepit.study.report.none')} hint={t('imagepit.study.report.noneHint')} />
  return <Loading failed={isError} onRetry={() => void refetch()} />
}

function None({ title, hint }: { title: string; hint: string }) {
  return <EmptyState icon={<CalendarBlank size={22} />} title={title} description={hint} />
}

function Loading({ failed, onRetry }: { failed: boolean; onRetry: () => void }) {
  const { t } = useTranslation()
  if (!failed) return <Skeleton className="h-96 rounded-2xl" />
  return (
    <EmptyState
      icon={<WarningCircle size={22} />}
      title={t('imagepit.study.learner.loadError')}
      action={<Button onClick={onRetry}>{t('imagepit.study.retry')}</Button>}
    />
  )
}
