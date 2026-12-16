const completionReasons = [
  'incomplete', 'not_submitted', 'retrying', 'pending', 'failed',
  'unavailable', 'paused', 'cancelled',
] as const

export type CompletionReason = typeof completionReasons[number]
export type CompletionResult = { completed: boolean; reasons: CompletionReason[] }
export type CourseCompletion = CompletionResult & { source: 'legacy' | 'configured' | 'unavailable' }

const unavailable: CourseCompletion = { source: 'unavailable', completed: false, reasons: ['unavailable'] }

export function completionHeading({ completed, reasons }: CourseCompletion) {
  if (completed) return 'complete'
  for (const reason of ['cancelled', 'paused', 'unavailable'] as const) {
    if (reasons.includes(reason)) return reason
  }
  return 'inProgress'
}

/** Only a successful read without a policy can use the legacy lesson count. */
export function getCourseCompletion(
  run: { completion?: unknown } | null | undefined,
  lessonsCompleted: boolean,
  trailUnavailable = false,
): CourseCompletion {
  if (trailUnavailable) return unavailable
  const value = run?.completion
  if (value == null) return { source: 'legacy', completed: lessonsCompleted, reasons: [] }
  if (typeof value !== 'object' || !('completed' in value) || typeof value.completed !== 'boolean'
      || !('reasons' in value) || !Array.isArray(value.reasons)) return unavailable

  const reasons = new Set<CompletionReason>()
  for (const reason of value.reasons) {
    reasons.add(completionReasons.find((code) => code === reason) ?? 'unavailable')
  }
  if (value.completed && reasons.size === 0) {
    return { source: 'configured', completed: true, reasons: [] }
  }
  if (reasons.size === 0) reasons.add('unavailable')
  return { source: 'configured', completed: false, reasons: [...reasons] }
}
