'use client'
import React, { useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { CalendarBlank, ChartBar, ChartLineUp } from '@phosphor-icons/react'
import { SubTabs, useSubTab } from '@/design'
import { listMyStudyPlans, listStudyReports, studyKeys } from '@services/imagepitStudy'
import type { LeaveGuard } from './StudyJournal'
import StudyPlan from './StudyPlan'
import StudyReport from './StudyReport'

const TABS = ['progress', 'plan', 'report'] as const
type Tab = (typeof TABS)[number]

/**
 * Puts the dashboard under a "Progress" tab, next to "Study plan" for learners
 * with a plan and "Learning results" for those on a learning path. Without
 * either, the dashboard renders alone, exactly as it did before.
 */
export default function StudyTabs({
  orgslug,
  orgId,
  accessToken,
  children,
}: {
  orgslug: string
  orgId?: number
  accessToken?: string
  children: React.ReactNode
}) {
  const { t } = useTranslation()
  const [chosen, setTab] = useSubTab<Tab>('progress', TABS)
  const [planId, setPlanId] = useState<number>()
  const query = { enabled: !!orgId && !!accessToken, staleTime: 30_000 }
  const { data: plans } = useQuery({
    queryKey: studyKeys.mine(orgId ?? 0),
    queryFn: () => listMyStudyPlans(orgId as number, accessToken),
    ...query,
  })
  const { data: reports } = useQuery({
    queryKey: studyKeys.reports(0, orgId ?? 0),
    queryFn: () => listStudyReports(orgId as number, undefined, accessToken),
    ...query,
  })
  const shown = { progress: true, plan: !!plans?.length, report: !!reports?.length }
  const tabbed = shown.plan || shown.report
  // A link or an earlier visit may ask for a tab this learner does not have.
  const tab = shown[chosen] ? chosen : 'progress'
  // Unsaved notes are saved before the tab with them closes.
  const guardRef: LeaveGuard = useRef(() => true)
  const select = async (next: Tab, plan?: number) => {
    if (!(await guardRef.current())) return
    setPlanId(plan)
    setTab(next)
  }
  const panel = (key: Tab) => ({
    role: 'tabpanel',
    id: `study-panel-${key}`,
    'aria-labelledby': `study-tab-${key}`,
    hidden: tab !== key,
  })

  return (
    <>
      {tabbed && (
        <SubTabs
          items={[
            { key: 'progress', label: t('imagepit.study.progress'), icon: <ChartBar size={15} /> },
            { key: 'plan', label: t('imagepit.study.title'), icon: <CalendarBlank size={15} />, hidden: !shown.plan },
            { key: 'report', label: t('imagepit.study.report.title'), icon: <ChartLineUp size={15} />, hidden: !shown.report },
          ]}
          value={tab}
          onChange={(next) => void select(next)}
          ariaLabel={t('imagepit.study.tabs')}
          idPrefix="study"
          className="pt-2 pb-5"
        />
      )}
      {/* The same element with and without tabs, so the dashboard keeps its state. */}
      <div {...(tabbed ? panel('progress') : {})}>{children}</div>
      {!!plans?.length && (
        <div {...panel('plan')}>
          {tab === 'plan' && (
            <StudyPlan plans={plans} initialId={planId} orgslug={orgslug} accessToken={accessToken} guardRef={guardRef} />
          )}
        </div>
      )}
      {!!reports?.length && (
        <div {...panel('report')}>
          {tab === 'report' && (
            <StudyReport
              reports={reports} orgslug={orgslug} accessToken={accessToken} onPlan={(plan) => void select('plan', plan)}
            />
          )}
        </div>
      )}
    </>
  )
}
