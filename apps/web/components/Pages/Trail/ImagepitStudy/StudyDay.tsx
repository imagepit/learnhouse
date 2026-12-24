'use client'
import React from 'react'
import Link from 'next/link'
import { useTranslation } from 'react-i18next'
import { BookOpen, CalendarX, CaretLeft, CaretRight } from '@phosphor-icons/react'
import { Button, Chip, Panel, StatusPill, type Status } from '@/design'
import { addDays, formatDay, lessonPath } from '@/lib/imagepitStudy'
import { getUriWithOrg } from '@services/config/config'
import type { StudyEntry, StudyPlan, StudySection, StudyState } from '@services/imagepitStudy'

const STATE: Record<StudyState, Status> = { done: 'neutral', current: 'success', planned: 'info' }
const LINK = 'rounded hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-neutral-900/30'

/** What the learner studies on the chosen day, with links into the lessons. */
export default function StudyDayPanel({
  plan,
  day,
  orgslug,
  onSelect,
}: {
  plan: StudyPlan
  day: string
  orgslug: string
  onSelect: (_day: string) => void
}) {
  const { t, i18n } = useTranslation()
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

      {scheduled ? (
        <ul className="mt-5 space-y-6">
          {scheduled.entries.map((entry, index) => (
            <Entry key={index} entry={entry} orgslug={orgslug} />
          ))}
        </ul>
      ) : (
        <p className="mt-5 flex items-center gap-2 text-sm text-neutral-500">
          <CalendarX size={18} className="shrink-0 text-neutral-400" />
          {holiday ? holiday.name || t('imagepit.study.dayOff') : t('imagepit.study.nothingPlanned')}
        </p>
      )}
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
