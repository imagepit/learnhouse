'use client'

import { useEffect, useState } from 'react'
import { getAssignmentFromActivityUUID } from '@services/courses/assignments'

export interface ImagepitAssignmentPreview {
  activityUuid: string
  description: string
  format: unknown
}

/**
 * IMAGEPIT: 課題アクティビティのプレビュー用に説明文とフォーマットを取得するフック（CORE-220）。
 * 上流の ActivityPreview.tsx から切り出し、衝突箇所を最小化する。
 */
export function useImagepitAssignmentPreview(
  autoFetch: boolean,
  hasInlineContent: boolean,
  activityType: string | undefined,
  activityUuid: string | undefined,
  accessToken: string | undefined,
): ImagepitAssignmentPreview | null {
  const assignmentUuid = activityType === 'TYPE_ASSIGNMENT' ? activityUuid : undefined
  const [assignmentPreview, setAssignmentPreview] = useState<ImagepitAssignmentPreview | null>(null)

  useEffect(() => {
    if (!autoFetch || hasInlineContent || !assignmentUuid || !accessToken) return
    let current = true
    getAssignmentFromActivityUUID(assignmentUuid, accessToken)
      .then((result) => {
        const description = result.data?.description
        if (current && result.success && typeof description === 'string') {
          setAssignmentPreview({
            activityUuid: assignmentUuid,
            description,
            format: result.data.description_format,
          })
        }
      })
      .catch(() => {})
    return () => {
      current = false
    }
  }, [autoFetch, hasInlineContent, assignmentUuid, accessToken])

  return autoFetch && assignmentPreview?.activityUuid === assignmentUuid
    ? assignmentPreview
    : null
}
