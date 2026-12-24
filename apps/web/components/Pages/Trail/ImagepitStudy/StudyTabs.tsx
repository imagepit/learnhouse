'use client'
import React, { useRef } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { CalendarBlank, ChartBar } from '@phosphor-icons/react'
import { SubTabs, useSubTab } from '@/design'
import { listMyStudyPlans, studyKeys } from '@services/imagepitStudy'
import type { LeaveGuard } from './StudyJournal'
import StudyPlan from './StudyPlan'

const TABS = ['progress', 'plan'] as const
type Tab = (typeof TABS)[number]

/**
 * Puts the dashboard under a "Progress" tab next to "Study plan". Without a
 * plan to show, the dashboard renders alone, exactly as it did before.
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
  const [tab, setTab] = useSubTab<Tab>('progress', TABS)
  const { data: plans } = useQuery({
    queryKey: studyKeys.mine(orgId ?? 0),
    queryFn: () => listMyStudyPlans(orgId as number, accessToken),
    enabled: !!orgId && !!accessToken,
    staleTime: 30_000,
  })
  const tabbed = !!plans?.length
  // Unsaved notes are saved before the tab with them closes.
  const guardRef: LeaveGuard = useRef(() => true)
  const select = async (next: Tab) => {
    if (await guardRef.current()) setTab(next)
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
            { key: 'plan', label: t('imagepit.study.title'), icon: <CalendarBlank size={15} /> },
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
      {tabbed && (
        <div {...panel('plan')}>
          {tab === 'plan' && <StudyPlan plans={plans} orgslug={orgslug} accessToken={accessToken} guardRef={guardRef} />}
        </div>
      )}
    </>
  )
}
