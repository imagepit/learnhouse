'use client'
import React, { useState } from 'react'
import dynamic from 'next/dynamic'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { ArrowRight, Info, Path as PathIcon, WarningCircle } from '@phosphor-icons/react'
import { Button, Chip, EmptyState, Panel, Skeleton, ToolbarSelect, tokens } from '@/design'
import { REPORT_KINDS, percentOf, todayResults, type ReportKind } from '@/lib/imagepitStudy'
import { readStudyReport, studyKeys, type StudyReport as Report, type StudyReportItem } from '@services/imagepitStudy'
import StudyCourses from './StudyCourses'

const StudyTrend = dynamic(() => import('./StudyTrend'), {
  ssr: false,
  loading: () => <Skeleton className="h-80 rounded-2xl" />,
})

// Each count keeps its color, in the bars and in the line.
const [sections, quizzes, exercises] = tokens.chartSeries
const COLORS: Record<ReportKind, string> = { sections, quizzes, exercises }

type Viewer = {
  orgslug: string
  accessToken?: string
  /** Set when someone else reads the learner's report. */
  learnerId?: number
  /** Opens a study plan. */
  onPlan: (_planId: number) => void
}

/** How far a learner is on a learning path, one path at a time, the latest first. */
export default function StudyReport({ reports, ...viewer }: { reports: StudyReportItem[] } & Viewer) {
  const { t } = useTranslation()
  const [chosen, setChosen] = useState<string | null>(null)
  const path = reports.find((item) => item.path_uuid === chosen) ?? reports[0]
  const { data: report, isError, refetch } = useQuery({
    queryKey: studyKeys.report(viewer.learnerId ?? 0, path.path_uuid),
    queryFn: () => readStudyReport(path.path_uuid, viewer.learnerId, viewer.accessToken),
    // Coming back from a lesson shows what was just finished.
    staleTime: 0,
  })

  return (
    <div className="space-y-5 pb-16">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="flex min-w-0 items-center gap-2 text-sm font-semibold text-neutral-700">
          <PathIcon size={16} className="shrink-0 text-neutral-400" />
          <span className="truncate" dir="auto">{path.name}</span>
        </h2>
        {reports.length > 1 && (
          <ToolbarSelect
            value={path.path_uuid}
            onChange={setChosen}
            options={reports.map((item) => ({ value: item.path_uuid, label: item.name }))}
            ariaLabel={t('imagepit.study.report.choosePath')}
          />
        )}
      </div>
      {report ? (
        <Results key={report.path_uuid} report={report} {...viewer} />
      ) : isError ? (
        <Panel>
          <EmptyState
            icon={<WarningCircle size={22} />}
            title={t('imagepit.study.report.loadError')}
            action={<Button onClick={() => void refetch()}>{t('imagepit.study.retry')}</Button>}
          />
        </Panel>
      ) : (
        <Skeleton className="h-96 rounded-2xl" />
      )}
    </div>
  )
}

function Results({ report, orgslug, learnerId, onPlan }: { report: Report } & Viewer) {
  const { t } = useTranslation()
  const [kind, setKind] = useState<ReportKind>('sections')
  return (
    <>
      {report.retaking > 0 && (
        <p className="flex items-start gap-2 rounded-xl bg-sky-50 px-3.5 py-3 text-sm text-sky-900">
          <Info size={18} className="mt-0.5 shrink-0" />
          {t('imagepit.study.report.retaking')}
        </p>
      )}
      <div className="grid gap-5 lg:grid-cols-[22rem_minmax(0,1fr)]">
        <Panel as="section" padded aria-labelledby="study-completion">
          <h3 id="study-completion" className="text-sm font-semibold text-neutral-900">{t('imagepit.study.report.completion')}</h3>
          <Ring percent={report.percent} label={t('imagepit.study.report.completion')} />
          <p className="text-center text-sm text-neutral-500">
            {t('imagepit.study.report.coursesDone', { done: report.courses_done, needed: report.courses_needed })}
          </p>
          <div className="mt-5 space-y-1.5">
            {REPORT_KINDS.map((key) => (
              <Metric key={key} kind={key} count={report.counts[key]} selected={key === kind} onSelect={() => setKind(key)} />
            ))}
          </div>
        </Panel>
        <StudyTrend days={report.days} kind={kind} color={COLORS[kind]} />
      </div>
      <Today report={report} onPlan={onPlan} />
      <StudyCourses courses={report.courses} orgslug={orgslug} canWork={!learnerId} />
    </>
  )
}

function Ring({ percent, label }: { percent: number; label: string }) {
  const circle = { cx: 60, cy: 60, r: 52, fill: 'none', stroke: 'currentColor', strokeWidth: 10 }
  return (
    <div className="relative mx-auto my-4 h-40 w-40">
      <svg viewBox="0 0 120 120" role="img" aria-label={`${label} ${percent}%`} className="h-full w-full -rotate-90">
        <circle {...circle} className="text-neutral-200" />
        {percent > 0 && (
          <circle {...circle} className="text-neutral-900 lh-t-accent" pathLength={100} strokeDasharray={`${percent} 100`} />
        )}
      </svg>
      <p aria-hidden="true" className="absolute inset-0 grid place-items-center text-4xl font-bold text-neutral-900">
        <span>{percent}<span className="ms-0.5 text-lg font-semibold text-neutral-500">%</span></span>
      </p>
    </div>
  )
}

function Metric({
  kind,
  count,
  selected,
  onSelect,
}: {
  kind: ReportKind
  count: Report['counts'][ReportKind]
  selected: boolean
  onSelect: () => void
}) {
  const { t } = useTranslation()
  const color = COLORS[kind]
  return (
    <button
      type="button"
      aria-pressed={selected}
      onClick={onSelect}
      data-testid={`study-metric-${kind}`}
      className={`block w-full rounded-xl px-3 py-2.5 text-start ring-inset transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-neutral-900/30 ${
        selected ? 'bg-neutral-50 ring-1 ring-neutral-300' : 'hover:bg-neutral-50'
      }`}
    >
      <span className="flex items-baseline justify-between gap-3 text-sm">
        <span className={selected ? 'font-semibold text-neutral-900' : 'text-neutral-700'}>{t(`imagepit.study.report.kinds.${kind}`)}</span>
        <span className="tabular-nums text-neutral-500">
          <span className="text-lg font-bold text-neutral-900">{count.done}</span> / {count.total}
        </span>
      </span>
      <span aria-hidden="true" className="mt-1.5 block h-2 overflow-hidden rounded-full" style={{ backgroundColor: `${color}26` }}>
        <span className="block h-full rounded-full" style={{ width: `${percentOf(count)}%`, backgroundColor: color }} />
      </span>
    </button>
  )
}

/** What was read or passed for the first time today. Nothing on other days. */
function Today({ report, onPlan }: { report: Report; onPlan: Viewer['onPlan'] }) {
  const { t } = useTranslation()
  const results = todayResults(report)
  const plan = report.plan_id
  if (!results.length) return null
  return (
    <Panel as="section" padded aria-labelledby="study-today">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 id="study-today" className="text-sm font-semibold text-neutral-900">{t('imagepit.study.report.today')}</h3>
        {plan !== null && (
          <Button variant="ghost" size="sm" onClick={() => onPlan(plan)}>
            {t('imagepit.study.report.openPlan')}
            <ArrowRight size={14} className="rtl:rotate-180" />
          </Button>
        )}
      </div>
      <ul className="mt-2 divide-y divide-neutral-100">
        {results.map(({ kind, activity_uuid, name, titles, course }) => (
          <li key={activity_uuid} className="flex items-start gap-3 py-2.5" data-testid="study-today">
            <Chip tone="emerald" className="mt-0.5 shrink-0">
              {t(`imagepit.study.report.kinds.${kind === 'text' ? 'sections' : kind === 'quiz' ? 'quizzes' : 'exercises'}`)}
            </Chip>
            <span className="min-w-0">
              <span className="block break-words text-sm text-neutral-800" dir="auto">{name}</span>
              <span className="block break-words text-xs text-neutral-500" dir="auto">{[course, ...titles].join(' · ')}</span>
            </span>
          </li>
        ))}
      </ul>
    </Panel>
  )
}
