'use client'
import React, { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { CalendarBlank, NotePencil, WarningCircle } from '@phosphor-icons/react'
import { Button, EmptyState, Modal, Skeleton } from '@/design'
import { listLearnerStudyPlans, studyKeys } from '@services/imagepitStudy'
import StudyPlan from './StudyPlan'

type Learner = { learnerId: number; name: string; orgId?: number; orgslug: string; accessToken?: string }

/** Opens one learner's study plan and shared notes, for managers and admins. */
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
        dialogContent={<LearnerPlans {...learner} />}
      />
    </>
  )
}

function LearnerPlans({ learnerId, orgId, orgslug, accessToken }: Learner) {
  const { t } = useTranslation()
  const { data: plans, isError, refetch } = useQuery({
    queryKey: studyKeys.learner(learnerId, orgId ?? 0),
    queryFn: () => listLearnerStudyPlans(learnerId, orgId as number, accessToken),
    enabled: !!orgId && !!accessToken,
    staleTime: 0,
  })
  if (plans?.length) return <StudyPlan plans={plans} orgslug={orgslug} accessToken={accessToken} learnerId={learnerId} />
  if (plans) {
    return (
      <EmptyState
        icon={<CalendarBlank size={22} />}
        title={t('imagepit.study.learner.none')}
        description={t('imagepit.study.learner.noneHint')}
      />
    )
  }
  if (isError) {
    return (
      <EmptyState
        icon={<WarningCircle size={22} />}
        title={t('imagepit.study.learner.loadError')}
        action={<Button onClick={() => void refetch()}>{t('imagepit.study.retry')}</Button>}
      />
    )
  }
  return <Skeleton className="h-96 rounded-2xl" />
}
