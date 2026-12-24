'use client'
import React, { useState } from 'react'
import Link from 'next/link'
import { useTranslation } from 'react-i18next'
import { BookOpen, CalendarX, CaretLeft, CaretRight, Flag } from '@phosphor-icons/react'
import { Button, Chip, Panel, SegmentedControl, Skeleton, StatusPill, type Status } from '@/design'
import { addDays, formatDay, lessonPath } from '@/lib/imagepitStudy'
import { getUriWithOrg } from '@services/config/config'
import type {
  OwnJournal, SharedJournal, StudyEntry, StudyLog, StudyLogDay, StudyPlan, StudyPlanItem, StudySection, StudyState,
} from '@services/imagepitStudy'
import StudyComments from './StudyComments'
import StudyJournal, { SharedStudyJournal, type LeaveGuard, type StudyView } from './StudyJournal'
import StudyRecord from './StudyRecord'

const STATE: Record<StudyState, Status> = { done: 'neutral', current: 'success', planned: 'info' }
const LINK = 'rounded hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-neutral-900/30'

/** The chosen day: what is planned, with links into the lessons, and what came of it. */
export default function StudyDayPanel({
  item,
  plan,
  log,
  day,
  orgslug,
  accessToken,
  learnerId,
  guardRef,
  loadError,
  onSelect,
  onJournal,
  onReload,
}: {
  item: StudyPlanItem
  plan: StudyPlan
  /** Missing until it has loaded. */
  log?: StudyLog
  day: string
  orgslug: string
  accessToken?: string
  /** Set when someone else reads the learner's day. */
  learnerId?: number
  guardRef?: LeaveGuard
  loadError: boolean
  onSelect: (_day: string) => void
  onJournal: (_day: string, _journal: StudyLogDay['journal']) => void
  onReload: () => Promise<unknown>
}) {
  const { t, i18n } = useTranslation()
  const [chosen, setChosen] = useState<{ day: string; view: StudyView } | null>(null)
  const [replies, setReplies] = useState<Record<string, string>>({})
  const view = chosen?.day === day ? chosen.view : day < plan.today ? 'reflection' : 'plan'
  const logged = log?.days.find((entry) => entry.date === day)
  const journal = logged?.journal ?? null
  const carried = logged?.carried
  const comments = journal?.comments ?? []
  const scheduled = plan.days.find((item) => item.date === day)
  const holiday = plan.holidays.find((item) => item.date === day)

  return (
    <Panel as="section" padded aria-labelledby="study-day" className="min-w-0">
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <h2 id="study-day" aria-live="polite" className="text-lg font-bold text-neutral-900">
            {formatDay(day, i18n.language, { month: 'long', day: 'numeric', weekday: 'short' })}
          </h2>
          {scheduled && (
            <StatusPill status={STATE[scheduled.state]} dot>{t(`imagepit.study.state.${scheduled.state}`)}</StatusPill>
          )}
        </div>
        <div className="flex shrink-0">
          <Button variant="ghost" size="icon" aria-label={t('imagepit.study.previousDay')} onClick={() => onSelect(addDays(day, -1))}>
            <CaretLeft size={16} className="rtl:rotate-180" />
          </Button>
          <Button variant="ghost" size="icon" aria-label={t('imagepit.study.nextDay')} onClick={() => onSelect(addDays(day, 1))}>
            <CaretRight size={16} className="rtl:rotate-180" />
          </Button>
        </div>
      </div>

      <div className="mt-4 mb-5">
        <SegmentedControl
          value={view}
          onChange={(next) => setChosen({ day, view: next })}
          options={(['plan', 'reflection'] as const).map((key) => ({ key, label: t(`imagepit.study.view.${key}`) }))}
          ariaLabel={t('imagepit.study.view.label')}
        />
      </div>

      <div className="space-y-6">
        {view === 'plan' && !item.closed && (scheduled ? (
          <ul className="space-y-6">
            {scheduled.entries.map((entry, index) => (
              <Entry key={index} entry={entry} orgslug={orgslug} />
            ))}
          </ul>
        ) : (
          <p className="flex items-center gap-2 text-sm text-neutral-500">
            <CalendarX size={18} className="shrink-0 text-neutral-400" />
            {holiday ? holiday.name || t('imagepit.study.dayOff') : t('imagepit.study.nothingPlanned')}
          </p>
        ))}
        {loadError && !log ? (
          <div role="alert" className="flex flex-wrap items-center gap-3 text-sm text-neutral-600">
            {t('imagepit.study.record.loadError')}
            <Button onClick={() => void onReload()}>{t('imagepit.study.retry')}</Button>
          </div>
        ) : !log ? (
          <Skeleton className="h-40 rounded-xl" />
        ) : (
          <>
            {view === 'plan' && carried && (
              <div className="rounded-xl bg-emerald-50 px-3.5 py-3">
                <p className="flex items-center gap-1.5 text-xs font-semibold text-emerald-800">
                  <Flag size={14} />
                  {t('imagepit.study.carried', {
                    day: formatDay(carried.date, i18n.language, { month: 'long', day: 'numeric' }),
                  })}
                </p>
                <p className="mt-1 whitespace-pre-wrap break-words text-sm text-neutral-800" dir="auto">{carried.text}</p>
              </div>
            )}
            {view === 'reflection' && <StudyRecord results={logged?.results ?? []} orgslug={orgslug} />}
            {learnerId ? (
              <SharedStudyJournal day={day} view={view} journal={journal as SharedJournal | null} />
            ) : (
              <StudyJournal
                key={day}
                plan={item}
                day={day}
                view={view}
                journal={journal as OwnJournal | null}
                accessToken={accessToken}
                guardRef={guardRef}
                onChange={(next) => onJournal(day, next)}
                onReload={onReload}
              />
            )}
            {learnerId && journal ? (
              <StudyComments
                key={day}
                comments={comments}
                write={{
                  planId: item.id, day, learnerId, accessToken,
                  text: replies[day] ?? '',
                  onText: (text) => setReplies((current) => ({ ...current, [day]: text })),
                  onChange: (next) => onJournal(day, { ...(journal as SharedJournal), comments: next }),
                }}
              />
            ) : (
              comments.length > 0 && <StudyComments comments={comments} />
            )}
          </>
        )}
      </div>
    </Panel>
  )
}

function Entry({ entry, orgslug }: { entry: StudyEntry; orgslug: string }) {
  const { t } = useTranslation()
  const chapter = entry.chapter_number
    ? t('imagepit.study.chapter', { number: entry.chapter_number, name: entry.chapter_name })
    : entry.chapter_name
  const open = (section: StudySection, sectionId?: string) =>
    entry.course_uuid && !section.missing
      ? getUriWithOrg(orgslug, lessonPath(entry.course_uuid, section.activity_uuid, sectionId))
      : null
  // A chapter opens at its first lesson of the day.
  const first = entry.sections.find((section) => !section.missing)
  const chapterHref = first ? open(first, entry.whole_chapter ? '' : first.section_id) : null
  // With several lessons in the list, headings alone would not say which one.
  const lessons = new Set(entry.sections.map((section) => section.activity_uuid))

  return (
    <li>
      <p className="flex items-start gap-2 text-base font-bold text-neutral-900">
        <BookOpen size={18} className="mt-0.5 shrink-0 text-emerald-700" />
        <span className="min-w-0 break-words" dir="auto">{entry.course_name}</span>
      </p>
      <div className="mt-2 border-s border-neutral-200 ps-4 ms-2">
        <p className="text-sm font-semibold text-neutral-800" dir="auto">
          {chapterHref ? <Link href={chapterHref} className={LINK}>{chapter}</Link> : chapter}
        </p>
        {entry.theme && <p className="mt-1 text-sm text-neutral-600" dir="auto">{entry.theme}</p>}
        {(!entry.course_uuid || !entry.chapter_uuid) && (
          <Chip tone="amber" className="mt-2">{t('imagepit.study.missing')}</Chip>
        )}
        <ul className="mt-2 space-y-2">
          {entry.sections.map((section, index) => {
            const href = open(section, section.section_id)
            const name = section.title || section.activity_name
            const heading = lessons.size > 1 && section.title && section.activity_uuid !== entry.sections[index - 1]?.activity_uuid
            return (
              <li key={`${section.activity_uuid}-${section.section_id}`} className="text-sm text-neutral-600">
                {heading && <p className="mb-1 pt-1 text-xs font-semibold text-neutral-500" dir="auto">{section.activity_name}</p>}
                <span className="flex flex-wrap items-center gap-2" dir="auto">
                  {href ? <Link href={href} className={LINK}>{name}</Link> : name}
                  {section.missing && <Chip tone="amber">{t('imagepit.study.missing')}</Chip>}
                </span>
              </li>
            )
          })}
        </ul>
      </div>
    </li>
  )
}
