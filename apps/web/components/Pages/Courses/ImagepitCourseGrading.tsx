'use client'

import Link from 'next/link'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { CaretRight, Hourglass, ClipboardText } from '@phosphor-icons/react'
import { useTranslation } from 'react-i18next'
import { useLHSession } from '@components/Contexts/LHSessionContext'
import { useOrg } from '@components/Contexts/OrgContext'
import { getUriWithOrg } from '@services/config/config'
import { getMyAssignments } from '@services/courses/assignments'
import { queryKeys } from '@lib/query/keys'
import { Button, Panel } from '@/design'
import { completionHeading, type CourseCompletion } from '@/lib/courses/imagepitCompletion'
import { courseAssignments, summarizeGrading, type GradingCourse } from './imagepitGrading'

const gradedLimit = 50

export default function ImagepitCourseGrading({
  course,
  orgslug,
  completion,
  onRefresh,
  refreshing,
}: {
  course: GradingCourse
  orgslug: string
  completion: CourseCompletion
  onRefresh: () => void
  refreshing: boolean
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const org = useOrg()
  if (completion.source === 'legacy') return <AssignmentGradingSummary course={course} orgslug={orgslug} />

  function refreshStatus() {
    onRefresh()
    if (org?.id) void client.invalidateQueries({ queryKey: queryKeys.assignments.mine(org.id) })
  }

  const { source } = completion
  const heading = completionHeading(completion)
  const title = t(`imagepit.completion.${heading}`)
  const reasons = completion.reasons.filter(reason => reason !== heading)
  const showAssignments = heading === 'inProgress' && reasons.some((reason) =>
    reason === 'failed' || reason === 'retrying' || reason === 'not_submitted'
  )
  const activities = showAssignments ? courseAssignments(course) : []
  const contactTeacher = reasons.includes('failed') || (source === 'configured' && heading === 'unavailable')
  const base = '/course/' + course.course_uuid.replace(/^course_/, '') + '/activity/'

  return (
    <>
      <Panel aria-label={title} className="p-4 sm:p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-lh-body font-semibold text-lh-fg" aria-live="polite">{title}</h2>
          <Button size="sm" variant="ghost" onClick={refreshStatus} disabled={refreshing}>
            {t('imagepit.completion.refresh')}
          </Button>
        </div>
        {source === 'unavailable' && <p role="alert">{t('imagepit.completion.loadError')}</p>}
        {reasons.length > 0 && (
          <ul className="mt-1 space-y-1 text-lh-body text-lh-fg-secondary" aria-live="polite">
            {reasons.map((reason) => <li key={reason}>{t(`imagepit.completion.${reason}`)}</li>)}
          </ul>
        )}
        {activities.length > 0 && (
          <ul className="mt-2 divide-y divide-lh-border" aria-label={t('course_grading.title')}>
            {activities.map(activity => (
              <li key={activity.activity_uuid}>
                <Link href={getUriWithOrg(orgslug, base + activity.activity_uuid.replace(/^activity_/, ''))}
                  prefetch={false} className="flex items-center justify-between gap-3 py-2 text-lh-body font-medium text-lh-accent-ink hover:underline">
                  <bdi className="min-w-0 break-words">{activity.name}</bdi>
                  <CaretRight size={14} aria-hidden="true" className="shrink-0 rtl:rotate-180" />
                </Link>
              </li>
            ))}
          </ul>
        )}
        {contactTeacher && <p className="mt-2 text-lh-body text-lh-fg-secondary">{t('imagepit.completion.contactTeacher')}</p>}
      </Panel>
      {source === 'configured' && (
        <AssignmentGradingSummary course={course} orgslug={orgslug} pendingOnly onRefresh={onRefresh} />
      )}
    </>
  )
}

// Optional assignments can still await grading after all required work passed.
export function AssignmentGradingSummary({ course, orgslug, pendingOnly, onRefresh }: {
  course: GradingCourse
  orgslug: string
  pendingOnly?: boolean
  onRefresh?: () => void
}) {
  const { t } = useTranslation()
  const org = useOrg()
  const session = useLHSession()
  const token = session?.data?.tokens?.access_token
  const userId = session?.data?.user?.id
  const activities = courseAssignments(course)
  const enabled = !!(org?.id && userId && token && activities.length)
  const { data, isError, isFetching, refetch } = useQuery({
    queryKey: [...queryKeys.assignments.mine(org?.id), userId, gradedLimit],
    queryFn: () => getMyAssignments(org.id, token!, gradedLimit),
    enabled,
    staleTime: 0,
    refetchOnWindowFocus: true,
    retry: false,
  })

  if (!enabled) return null
  const summary = data && !isError ? summarizeGrading(course.course_uuid, activities, data) : null
  if (summary?.state === 'none') return null

  const pending = summary?.pending ?? []
  if (pendingOnly && !pending.length && !isError) return null
  const Icon = pending.length ? Hourglass : ClipboardText
  const title = pending.length
    ? t('course_grading.pending', { count: pending.length })
    : t('course_grading.title')
  const base = '/course/' + course.course_uuid.replace(/^course_/, '') + '/activity/'

  return (
    <section aria-label={t('course_grading.title')} className="rounded-2xl bg-white nice-shadow p-4 sm:p-5">
      <div className="flex items-center gap-2">
        <Icon aria-hidden="true" size={18} className={pending.length ? 'text-amber-700' : 'text-neutral-600'} />
        <h2 className="text-sm font-semibold text-neutral-900" aria-live="polite">{title}</h2>
        {(isError || pending.length > 0) && (
          <button type="button" onClick={() => { void refetch(); onRefresh?.() }} disabled={isFetching}
            className="ms-auto text-xs font-medium text-lh-accent-ink hover:underline disabled:opacity-50">
            {t('course_grading.refresh')}
          </button>
        )}
      </div>
      <p role="status" className="mt-1 text-sm text-neutral-600">
        {isError ? t('course_grading.error') : !summary ? t('course_grading.loading')
          : t(`course_grading.${summary.state}_info`)}
      </p>
      {pending.length > 0 && (
        <ul className="mt-2 divide-y divide-neutral-100">
          {pending.map(activity => (
            <li key={activity.activity_uuid}>
              <Link href={getUriWithOrg(orgslug, base + activity.activity_uuid.replace(/^activity_/, ''))}
                prefetch={false} className="flex items-center justify-between gap-3 py-2 text-sm font-medium text-lh-accent-ink hover:underline">
                <bdi className="min-w-0 break-words">{activity.name}</bdi>
                <CaretRight size={14} aria-hidden="true" className="shrink-0 rtl:rotate-180" />
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
