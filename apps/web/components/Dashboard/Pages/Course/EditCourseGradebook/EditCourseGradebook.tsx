'use client'

import { useRef } from 'react'
import { useTranslation } from 'react-i18next'
import useSWR from 'swr'
import { useLHSession } from '@components/Contexts/LHSessionContext'
import { learningOpsEnabled } from '@services/imagepitStudy'
import ImagepitLearningFrame, { type LearningFrameHandle } from '@components/Objects/ImagepitLearningFrame'
import { getCompletionPolicy, updateCompletionPolicy } from '@services/courses/courseGradebook'
import CompletionSettings from './CompletionSettings'

export default function EditCourseGradebook({ courseUuid }: { courseUuid: string }) {
  const { t } = useTranslation()
  const frame = useRef<LearningFrameHandle>(null)
  const token = useLHSession()?.data?.tokens?.access_token
  const { data, error, isLoading, mutate } = useSWR(
    token ? ['course-completion', courseUuid, token] : null,
    ([, uuid, accessToken]) => getCompletionPolicy(uuid, accessToken),
    { shouldRetryOnError: false },
  )
  const label = 'dashboard.courses.settings.gradebook'

  if (isLoading || !token) return <p role="status" className="p-4 sm:p-8">{t(`${label}.loading`)}</p>
  if (error || !data) return <p role="alert" className="p-4 sm:p-8">{t(`${label}.error`)}</p>

  const saveCompletionPolicy = async (ids: string[]) => {
    const result = await updateCompletionPolicy(courseUuid, token, ids)
    if (result.status === 'locked') {
      await mutate(current => current && { ...current, locked: true }, { revalidate: false })
      void mutate()
    } else {
      await mutate(result.policy, { revalidate: false })
      frame.current?.refresh()
    }
    return result.status
  }

  return (
    <section className="space-y-4 p-4 sm:p-8">
      <CompletionSettings key={courseUuid} policy={data} onSave={saveCompletionPolicy} />
      {learningOpsEnabled() && (
        <ImagepitLearningFrame ref={frame} destination={{ courseUuid }} title={t('imagepit.learning.grades')} />
      )}
    </section>
  )
}
