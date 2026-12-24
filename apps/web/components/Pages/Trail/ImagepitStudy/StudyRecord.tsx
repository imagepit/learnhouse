'use client'
import React from 'react'
import Link from 'next/link'
import { useTranslation } from 'react-i18next'
import { Chip, StatusPill, type Status } from '@/design'
import { lessonPath } from '@/lib/imagepitStudy'
import { getUriWithOrg } from '@services/config/config'
import type { StudyResult } from '@services/imagepitStudy'

const STATE: Record<StudyResult['state'], Status> = {
  learned: 'neutral', read: 'success', reread: 'info', completed: 'success',
  submitted: 'info', passed: 'success', failed: 'danger',
}

type Group = { key: string; course: string; chapter: string; items: StudyResult[] }

/** Results that share a course and a chapter, which the API returns next to each other. */
function byChapter(results: StudyResult[]): Group[] {
  const groups: Group[] = []
  for (const item of results) {
    const key = JSON.stringify([item.course_uuid ?? item.course_name, item.chapter_name])
    const last = groups[groups.length - 1]
    if (last?.key === key) last.items.push(item)
    else groups.push({ key, course: item.course_name, chapter: item.chapter_name, items: [item] })
  }
  return groups
}

/** What was studied on the day, taken from the learning records. */
export default function StudyRecord({ results, orgslug }: { results: StudyResult[]; orgslug: string }) {
  const { t } = useTranslation()
  return (
    <section aria-labelledby="study-record">
      <h3 id="study-record" className="text-sm font-semibold text-neutral-800">{t('imagepit.study.record.title')}</h3>
      {results.length === 0 && <p className="mt-2 text-sm text-neutral-500">{t('imagepit.study.record.empty')}</p>}
      <ul className="mt-3 space-y-5">
        {byChapter(results).map((group, index, groups) => {
          const lessons = new Set(group.items.map((item) => item.activity_uuid ?? item.activity_name))
          return (
            <li key={`${group.key}-${index}`}>
              {group.course !== groups[index - 1]?.course && (
                <p className="mb-1 break-words text-sm font-bold text-neutral-900" dir="auto">{group.course}</p>
              )}
              {group.chapter && <p className="text-xs font-semibold text-neutral-500" dir="auto">{group.chapter}</p>}
              <ul className="mt-2 divide-y divide-neutral-100 rounded-xl border border-neutral-200">
                {group.items.map((item, position) => (
                  <Result key={position} item={item} orgslug={orgslug} withLesson={lessons.size > 1} />
                ))}
              </ul>
            </li>
          )
        })}
      </ul>
    </section>
  )
}

function Result({ item, orgslug, withLesson }: { item: StudyResult; orgslug: string; withLesson: boolean }) {
  const { t } = useTranslation()
  const name = item.title || item.activity_name || t('imagepit.study.record.deleted')
  // Sections say which lesson they are from; work and whole lessons, what they are.
  const about = item.kind === 'section' ? withLesson && item.activity_name : t(`imagepit.study.record.kind.${item.kind}`)
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-1.5 px-3 py-2.5" data-testid="study-result">
      <span className="min-w-40 flex-1">
        {about && <span className="block text-xs text-neutral-500" dir="auto">{about}</span>}
        <span className="block break-words text-sm text-neutral-800" dir="auto">
          {item.course_uuid && item.activity_uuid ? (
            <Link
              href={getUriWithOrg(orgslug, lessonPath(item.course_uuid, item.activity_uuid, item.section_id))}
              className="rounded hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-neutral-900/30"
            >
              {name}
            </Link>
          ) : name}
        </span>
      </span>
      <span className="flex items-center gap-1.5">
        {item.off_plan && <Chip>{t(`imagepit.study.record.offPlan.${item.off_plan}`)}</Chip>}
        <StatusPill status={STATE[item.state]}>{t(`imagepit.study.record.state.${item.state}`)}</StatusPill>
      </span>
    </li>
  )
}
