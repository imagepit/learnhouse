'use client'
import React, { useState } from 'react'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { Path as PathIcon, WarningCircle } from '@phosphor-icons/react'
import { Button, EmptyState, Panel, Skeleton, ToolbarSelect } from '@/design'
import { initialDay, initialPlan, monthOf, monthWeeks } from '@/lib/imagepitStudy'
import { readStudyPlan, studyKeys, type StudyPlanSummary } from '@services/imagepitStudy'
import StudyCalendar from './StudyCalendar'
import StudyDayPanel from './StudyDay'

function useStudyMonth(planId: number, month: string, accessToken?: string) {
  const weeks = monthWeeks(month)
  const start = weeks[0][0]
  return useQuery({
    queryKey: studyKeys.month(planId, start),
    queryFn: () => readStudyPlan(planId, start, weeks[weeks.length - 1][6], accessToken),
    // Moves "today" on when the training day changes while the page is open.
    refetchInterval: 60_000,
    placeholderData: keepPreviousData,
  })
}

/** The plans of the learner: one at a time, the current one first. */
export default function StudyPlan({
  plans,
  orgslug,
  accessToken,
}: {
  plans: StudyPlanSummary[]
  orgslug: string
  accessToken?: string
}) {
  const { t } = useTranslation()
  const [chosen, setChosen] = useState<number | null>(null)
  const plan = plans.find((item) => item.id === chosen) ?? initialPlan(plans)
  if (!plan) return null

  return (
    <div className="space-y-5 pb-16">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="flex min-w-0 items-center gap-2 text-sm font-semibold text-neutral-700">
          <PathIcon size={16} className="shrink-0 text-neutral-400" />
          <span className="truncate" dir="auto">{plan.name}</span>
        </p>
        {plans.length > 1 && (
          <ToolbarSelect
            value={String(plan.id)}
            onChange={(value) => setChosen(Number(value))}
            options={plans.map((item) => ({ value: String(item.id), label: item.name }))}
            ariaLabel={t('imagepit.study.choosePlan')}
          />
        )}
      </div>
      <PlanMonth key={plan.id} plan={plan} orgslug={orgslug} accessToken={accessToken} />
    </div>
  )
}

function PlanMonth({ plan, orgslug, accessToken }: { plan: StudyPlanSummary; orgslug: string; accessToken?: string }) {
  const { t } = useTranslation()
  const [day, setDay] = useState(() => initialDay(plan))
  const [month, setMonth] = useState(() => monthOf(day))
  const { data, isError, refetch } = useStudyMonth(plan.id, month, accessToken)
  // The chosen day stays open while the calendar shows another month.
  const { data: dayMonth } = useStudyMonth(plan.id, monthOf(day), accessToken)
  const dayPlan = [data, dayMonth].find((item) => item && item.start <= day && day <= item.end)
  const select = (next: string) => {
    setDay(next)
    setMonth(monthOf(next))
  }

  if (isError && !data) {
    return (
      <Panel>
        <EmptyState
          icon={<WarningCircle size={22} />}
          title={t('imagepit.study.loadError')}
          action={<Button onClick={() => void refetch()}>{t('imagepit.study.retry')}</Button>}
        />
      </Panel>
    )
  }
  return (
    <div className="grid items-start gap-5 lg:grid-cols-[22rem_minmax(0,1fr)]">
      {/* The calendar comes first on phones and sits at the end from lg up. */}
      {data ? (
        <StudyCalendar plan={data} month={month} selected={day} onSelect={select} onMonth={setMonth} />
      ) : (
        <Skeleton className="h-[34rem] rounded-2xl lg:order-last" />
      )}
      {dayPlan ? (
        <StudyDayPanel plan={dayPlan} day={day} orgslug={orgslug} onSelect={select} />
      ) : (
        <Skeleton className="h-72 rounded-2xl" />
      )}
    </div>
  )
}
