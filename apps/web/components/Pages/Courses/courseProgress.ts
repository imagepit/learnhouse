'use client'
import { useEffect, useMemo } from 'react'
import { focusManager } from '@tanstack/react-query'
import { useLHSession } from '@components/Contexts/LHSessionContext'
import { useTrail } from '@/hooks/queries/useTrail'
import { getUriWithOrg } from '@services/config/config'
import { findCompletionRun } from '@/lib/courses/completion'
import { chapterLabels } from '../Activity/imagepitCourseOutline'
import { getCourseCompletion } from '@/lib/courses/imagepitCompletion'

// One model of "where the learner is in the course", shared by the progress
// indicator, its outline popover and the phone bottom bar, so they always
// agree on what is done, current and locked.

export type ProgressActivity = {
  activity: any
  done: boolean
  current: boolean
  locked: boolean
  href: string
}

export type ProgressChapter = {
  chapter: any
  index: number
  displayNumber: number
  displayTitle: string
  activities: ProgressActivity[]
  completed: number
  total: number
  current: boolean
  locked: boolean
  firstHref?: string
}

const cleanActivity = (uuid?: string) => uuid?.replace('activity_', '') ?? ''

export function useCourseTrail(orgId?: number) {
  const session = useLHSession()
  const signedIn = !!session?.data?.tokens?.access_token
  const trail = useTrail(orgId)
  const { refetch } = trail

  useEffect(() => {
    if (!orgId || !signedIn) return
    const refresh = () => { void refetch({ cancelRefetch: false }) }
    refresh()
    return focusManager.subscribe((focused) => { if (focused) refresh() })
  }, [orgId, signedIn, refetch])

  return { ...trail, data: signedIn ? trail.data : undefined, isError: signedIn && trail.isError }
}

export function useCourseProgress({
  course,
  trailData,
  trailUnavailable,
  orgslug,
  currentActivityId,
}: {
  course: any
  trailData?: any
  trailUnavailable?: boolean
  orgslug: string
  currentActivityId?: string
}) {
  return useMemo(() => {
    const courseUuid = String(course?.course_uuid ?? '').replace('course_', '')
    const base = getUriWithOrg(orgslug, '') + `/course/${courseUuid}`
    const currentId = cleanActivity(currentActivityId)

    const run = findCompletionRun(trailData, courseUuid)
    const doneIds = new Set<number>(
      (Array.isArray(run?.steps) ? run.steps : []).filter((s: any) => s?.complete === true).map((s: any) => s.activity_id)
    )

    const flat: ProgressActivity[] = []
    const source = Array.isArray(course?.chapters) ? course.chapters : []
    const labels = chapterLabels(source)
    const chapters: ProgressChapter[] = source.map(
      (chapter: any, index: number) => {
        const chapterLocked = !!chapter?.is_locked || !!chapter?.drip_locked
        const activities: ProgressActivity[] = (Array.isArray(chapter?.activities) ? chapter.activities : []).map(
          (activity: any) => {
            const item: ProgressActivity = {
              activity,
              done: doneIds.has(activity.id),
              current: !!currentId && cleanActivity(activity.activity_uuid) === currentId,
              locked: chapterLocked || !!activity?.is_locked,
              href: `${base}/activity/${cleanActivity(activity.activity_uuid)}`,
            }
            flat.push(item)
            return item
          }
        )
        return {
          chapter,
          index,
          ...labels[index],
          activities,
          completed: activities.filter((a) => a.done).length,
          total: activities.length,
          current: activities.some((a) => a.current),
          locked: chapterLocked,
          firstHref: activities[0]?.href,
        }
      }
    )

    const currentIndex = flat.findIndex((a) => a.current)
    // Without a current activity (the course page), focus the chapter the
    // learner would resume in: the first one with something left to do.
    let focusChapterIndex = chapters.findIndex((c) => c.current)
    if (focusChapterIndex < 0) focusChapterIndex = Math.max(0, chapters.findIndex((c) => c.completed < c.total))
    const focusChapter = chapters[focusChapterIndex]
    const positionInChapter = focusChapter ? focusChapter.activities.findIndex((a) => a.current) : -1

    const completedCount = flat.filter((a) => a.done).length
    const total = flat.length
    const completion = getCourseCompletion(run, total > 0 && completedCount === total, trailUnavailable)
    const prev = currentIndex > 0 ? flat[currentIndex - 1] : null
    const next = currentIndex >= 0 && currentIndex < total - 1 ? flat[currentIndex + 1] : null

    return {
      chapters,
      flat,
      currentIndex,
      focusChapterIndex,
      focusChapter,
      positionInChapter,
      completedCount,
      total,
      percent: total > 0 ? (completedCount / total) * 100 : 0,
      completion,
      isCourseCompleted: completion.completed,
      prev,
      next,
      isLast: currentIndex >= 0 && currentIndex === total - 1,
      endHref: `${base}/activity/end`,
    }
  }, [course, trailData, trailUnavailable, orgslug, currentActivityId])
}

export type CourseProgressModel = ReturnType<typeof useCourseProgress>
