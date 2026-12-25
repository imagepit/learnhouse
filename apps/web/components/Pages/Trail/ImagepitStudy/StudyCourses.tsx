'use client'
import React, { useId, useState } from 'react'
import Link from 'next/link'
import { useTranslation } from 'react-i18next'
import { CaretDown, CheckCircle, Circle, CircleHalf, LockSimple } from '@phosphor-icons/react'
import { Chip, Panel, SegmentedControl, StatusPill, buttonClass, type Status } from '@/design'
import { REPORT_KINDS, lessonPath, needsWork, orderCourses, percentOf } from '@/lib/imagepitStudy'
import { getUriWithOrg } from '@services/config/config'
import type { StudyCounts, StudyReportCourse, StudyReportLesson, StudyReportWork } from '@services/imagepitStudy'

const COURSE: Record<StudyReportCourse['state'], Status> = {
  not_started: 'neutral', in_progress: 'info', paused: 'warning', completed: 'success',
}
const WORK: Record<StudyReportWork['state'], Status> = {
  not_submitted: 'neutral', pending: 'info', retrying: 'warning', failed: 'danger', passed: 'success',
}
type Order = 'path' | 'underWay'

/** Every course of the path with what is read and passed in it. `canWork` links to the work left to do. */
export default function StudyCourses({
  courses,
  orgslug,
  canWork,
}: {
  courses: StudyReportCourse[]
  orgslug: string
  canWork: boolean
}) {
  const { t } = useTranslation()
  const [order, setOrder] = useState<Order>('path')
  return (
    <Panel as="section" aria-labelledby="study-courses">
      <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-4">
        <h3 id="study-courses" className="text-sm font-semibold text-neutral-900">{t('imagepit.study.report.courses')}</h3>
        <SegmentedControl<Order>
          value={order}
          onChange={setOrder}
          ariaLabel={t('imagepit.study.report.order')}
          options={(['path', 'underWay'] as const).map((key) => ({ key, label: t(`imagepit.study.report.orders.${key}`) }))}
        />
      </div>
      {courses.length ? (
        <ul className="divide-y divide-neutral-100 border-t border-neutral-100">
          {orderCourses(courses, order === 'underWay').map((course) => (
            <Course key={course.course_uuid} course={course} orgslug={orgslug} canWork={canWork} />
          ))}
        </ul>
      ) : (
        <p className="border-t border-neutral-100 px-5 py-6 text-sm text-neutral-500">{t('imagepit.study.report.noCourses')}</p>
      )}
    </Panel>
  )
}

function Course({ course, orgslug, canWork }: { course: StudyReportCourse; orgslug: string; canWork: boolean }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const id = useId()
  const summary = (
    <>
      <span className="flex min-w-0 flex-[1_1_14rem] flex-wrap items-center gap-x-2 gap-y-1">
        <span className={`break-words text-sm font-semibold ${course.hidden ? 'text-neutral-500' : 'text-neutral-900'}`} dir="auto">
          {course.name || t('imagepit.study.report.hidden')}
        </span>
        {!course.required && <Chip>{t('imagepit.study.report.elective')}</Chip>}
        <StatusPill status={COURSE[course.state]} dot>{t(`imagepit.study.report.courseState.${course.state}`)}</StatusPill>
      </span>
      <Counts counts={course.counts} />
    </>
  )
  const row = 'flex w-full flex-wrap items-center gap-x-6 gap-y-3 px-5 py-4 text-start'
  if (!course.chapters.length) return <li className={row}>{summary}<span className="w-4" /></li>
  return (
    <li data-testid="study-course">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen(!open)}
        className={`${row} transition-colors hover:bg-neutral-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-neutral-900/30`}
      >
        {summary}
        <CaretDown size={16} className={`shrink-0 text-neutral-400 transition-transform ${open ? 'rotate-180' : ''}`} />
      </button>
      {open && (
        <ol id={id} className="space-y-6 border-t border-neutral-100 bg-neutral-50 px-5 py-5">
          {course.chapters.map((chapter, index) => (
            <li key={index}>
              <h4 className="break-words text-sm font-semibold text-neutral-800" dir="auto">{chapter.name}</h4>
              <ul className="mt-2 divide-y divide-neutral-100 rounded-xl border border-neutral-200 bg-white">
                {chapter.lessons.map((lesson) => <Lesson key={lesson.activity_uuid} lesson={lesson} />)}
                {chapter.work.map((work) => (
                  <Work
                    key={work.activity_uuid}
                    work={work}
                    href={canWork && needsWork(work) ? getUriWithOrg(orgslug, lessonPath(course.course_uuid, work.activity_uuid)) : undefined}
                  />
                ))}
              </ul>
            </li>
          ))}
        </ol>
      )}
    </li>
  )
}

function Counts({ counts }: { counts: StudyCounts }) {
  const { t } = useTranslation()
  return (
    <span className="grid flex-[1_1_16rem] grid-cols-3 gap-4 sm:flex-[0_0_20rem]">
      {REPORT_KINDS.map((kind) => {
        const { done, total } = counts[kind]
        return (
          <span key={kind} className="min-w-0">
            <span className="block truncate text-xs text-neutral-500">{t(`imagepit.study.report.short.${kind}`)}</span>
            <span className="block text-sm font-semibold tabular-nums text-neutral-800">{total ? `${done} / ${total}` : '–'}</span>
            <span aria-hidden="true" className="mt-1 block h-1 overflow-hidden rounded-full bg-neutral-200">
              <span className="block h-full rounded-full bg-neutral-700" style={{ width: `${percentOf(counts[kind])}%` }} />
            </span>
          </span>
        )
      })}
    </span>
  )
}

function ReadMark({ done, partly = false, size }: { done: boolean; partly?: boolean; size: number }) {
  const { t } = useTranslation()
  const Icon = done ? CheckCircle : partly ? CircleHalf : Circle
  return (
    <>
      <Icon size={size} weight={done ? 'fill' : 'regular'} className={`mt-0.5 shrink-0 ${done ? 'text-emerald-600' : 'text-neutral-400'}`} />
      <span className="sr-only">{t(done ? 'imagepit.study.report.read' : 'imagepit.study.report.unread')}</span>
    </>
  )
}

function Locked() {
  const { t } = useTranslation()
  return <Chip icon={<LockSimple size={12} />}>{t('imagepit.study.report.locked')}</Chip>
}

function Lesson({ lesson: { name, read, sections, locked } }: { lesson: StudyReportLesson }) {
  const titled = sections.filter((section) => section.title)
  return (
    <li className="px-3 py-2.5">
      <div className="flex flex-wrap items-start gap-x-3 gap-y-1.5">
        <span className="flex min-w-40 flex-1 items-start gap-2 text-sm text-neutral-800">
          <ReadMark done={read.done === read.total} partly={read.done > 0} size={16} />
          <span className="min-w-0 break-words" dir="auto">{name}</span>
        </span>
        {locked && <Locked />}
        {read.total > 1 && <span className="text-sm tabular-nums text-neutral-500">{read.done} / {read.total}</span>}
      </div>
      {titled.length > 0 && (
        <ul className="mt-2 grid gap-x-6 gap-y-1.5 ps-6 sm:grid-cols-2">
          {titled.map((section) => (
            <li key={section.section_id} className="flex items-start gap-1.5 text-xs text-neutral-600">
              <ReadMark done={section.read} size={13} />
              <span className="min-w-0 break-words" dir="auto">{section.title}</span>
            </li>
          ))}
        </ul>
      )}
    </li>
  )
}

function Work({ work, href }: { work: StudyReportWork; href?: string }) {
  const { t } = useTranslation()
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-1.5 px-3 py-2.5" data-testid="study-work">
      <span className="min-w-40 flex-1">
        <span className="block text-xs text-neutral-500">{t(`imagepit.study.report.kind.${work.kind}`)}</span>
        <span className="block break-words text-sm text-neutral-800" dir="auto">{work.name}</span>
      </span>
      <span className="flex flex-wrap items-center gap-1.5">
        {work.locked && <Locked />}
        {work.passed && work.state !== 'passed' && <Chip>{t('imagepit.study.report.passedBefore')}</Chip>}
        <StatusPill status={WORK[work.state]}>{t(`imagepit.study.report.state.${work.state}`)}</StatusPill>
        {href && (
          <Link href={href} className={buttonClass('secondary', 'sm')} aria-label={t('imagepit.study.report.workNamed', { name: work.name })}>
            {t('imagepit.study.report.work')}
          </Link>
        )}
      </span>
    </li>
  )
}
