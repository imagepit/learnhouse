'use client'
import React, { useState } from 'react'
import Link from 'next/link'
import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { CalendarBlank, Path as PathIcon, WarningCircle } from '@phosphor-icons/react'
import { Button, Chip, EmptyState, Panel, Skeleton, ToolbarSelect, buttonClass } from '@/design'
import { initialDay, initialPlan, monthOf, monthWeeks, withJournal } from '@/lib/imagepitStudy'
import { getUriWithOrg } from '@services/config/config'
import {
  readStudyLog, readStudyPlan, studyKeys,
  type StudyLog, type StudyLogDay, type StudyPlan as Schedule, type StudyPlanItem,
} from '@services/imagepitStudy'
import StudyCalendar from './StudyCalendar'
import StudyDayPanel from './StudyDay'
import type { LeaveGuard } from './StudyJournal'

type Viewer = { orgslug: string; accessToken?: string; learnerId?: number; guardRef?: LeaveGuard }

function useStudyMonth(item: StudyPlanItem, month: string, { accessToken, learnerId }: Viewer) {
  const weeks = monthWeeks(month)
  const start = weeks[0][0]
  const end = weeks[weeks.length - 1][6]
  // Moves "today" on when the training day changes while the page is open.
  const live = { refetchInterval: 60_000, placeholderData: keepPreviousData }
  const plan = useQuery({
    queryKey: studyKeys.month(item.id, start),
    queryFn: () => readStudyPlan(item.id, start, end, accessToken),
    enabled: !item.closed,
    ...live,
  })
  const log = useQuery({
    queryKey: studyKeys.log(learnerId ?? 0, item.id, start),
    queryFn: () => readStudyLog(item.id, start, end, learnerId, accessToken),
    // Coming back from a lesson shows what was just studied.
    staleTime: 0,
    ...live,
  })
  // Of a closed plan only the records are left.
  const closed: Schedule | undefined = item.closed
    ? { ...item, path_uuid: '', path_name: '', version: 0, start, end, course_uuids: [], holidays: [], days: [] }
    : undefined
  return { plan, log, schedule: closed ?? plan.data }
}

/**
 * The plans of a learner, one at a time, `initialId` or else the current one first.
 * With `learnerId`, as someone who follows them.
 */
export default function StudyPlan({ plans, initialId, ...viewer }: { plans: StudyPlanItem[]; initialId?: number } & Viewer) {
  const { t } = useTranslation()
  const [chosen, setChosen] = useState(initialId)
  const plan = plans.find((item) => item.id === chosen) ?? initialPlan(plans)
  if (!plan) return null
  const choose = async (id: number) => {
    if (await (viewer.guardRef?.current() ?? true)) setChosen(id)
  }

  return (
    <div className="space-y-5 pb-16">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="flex min-w-0 items-center gap-2 text-sm font-semibold text-neutral-700">
          <PathIcon size={16} className="shrink-0 text-neutral-400" />
          <span className="truncate" dir="auto">{plan.name}</span>
          {plan.closed && <Chip>{t('imagepit.study.closed')}</Chip>}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          {plan.edit_group_id && (
            <Link
              href={getUriWithOrg(viewer.orgslug, `/dash/my-groups?group=${plan.edit_group_id}&section=study-plan`)}
              className={buttonClass('secondary')}
            >
              <CalendarBlank size={14} />
              {t('imagepit.study.learner.schedule')}
            </Link>
          )}
          {plans.length > 1 && (
            <ToolbarSelect
              value={String(plan.id)}
              onChange={(value) => void choose(Number(value))}
              options={plans.map((item) => ({ value: String(item.id), label: item.name }))}
              ariaLabel={t('imagepit.study.choosePlan')}
            />
          )}
        </div>
      </div>
      <PlanMonth key={plan.id} item={plan} viewer={viewer} />
    </div>
  )
}

function PlanMonth({ item, viewer }: { item: StudyPlanItem; viewer: Viewer }) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const [day, setDay] = useState(() => initialDay(item))
  const [month, setMonth] = useState(() => monthOf(day))
  const shown = useStudyMonth(item, month, viewer)
  // The chosen day stays open while the calendar shows another month.
  const chosen = useStudyMonth(item, monthOf(day), viewer)
  const holds = (range?: { start: string; end: string }) => !!range && range.start <= day && day <= range.end
  const dayPlan = [shown.schedule, chosen.schedule].find(holds)
  const dayLog = [shown.log.data, chosen.log.data].find(holds)

  const select = (next: string) => {
    const go = () => {
      setDay(next)
      setMonth(monthOf(next))
    }
    if (next === day) return go()
    const free = viewer.guardRef?.current() ?? true
    // Without notes to save, the day changes right away.
    if (free === true) go()
    else void Promise.resolve(free).then((saved) => saved && go())
  }
  const logs = { queryKey: studyKeys.logs(viewer.learnerId ?? 0, item.id) }
  const setJournal = (date: string, journal: StudyLogDay['journal']) => {
    queryClient.setQueriesData<StudyLog>(logs, (log) => log && withJournal(log, date, journal))
    // The next study day shows the aim written here.
    void queryClient.invalidateQueries(logs)
  }

  if (shown.plan.isError && !shown.schedule) {
    return (
      <Panel>
        <EmptyState
          icon={<WarningCircle size={22} />}
          title={t('imagepit.study.loadError')}
          action={<Button onClick={() => void shown.plan.refetch()}>{t('imagepit.study.retry')}</Button>}
        />
      </Panel>
    )
  }
  return (
    <div className="grid items-start gap-5 lg:grid-cols-[24rem_minmax(0,1fr)]">
      {/* The calendar comes first on phones and sits at the end from lg up. */}
      {shown.schedule ? (
        <StudyCalendar plan={shown.schedule} log={shown.log.data} month={month} selected={day} onSelect={select} onMonth={setMonth} />
      ) : (
        <Skeleton className="h-[34rem] rounded-2xl lg:order-last" />
      )}
      {dayPlan ? (
        <StudyDayPanel
          {...viewer}
          item={item}
          plan={dayPlan}
          log={dayLog}
          day={day}
          loadError={chosen.log.isError}
          onSelect={select}
          onJournal={setJournal}
          onReload={() => queryClient.refetchQueries(logs)}
        />
      ) : (
        <Skeleton className="h-72 rounded-2xl" />
      )}
    </div>
  )
}
