import { aiGradingModeOf } from './aiGrading'

type GradingSettings = {
  auto_grading?: boolean | null
  ungraded?: boolean | null
  ai_grading_mode?: string | null
}

export function canConfigureMultiline(assignment: GradingSettings | null | undefined) {
  return assignment?.auto_grading === false && !assignment.ungraded && aiGradingModeOf(assignment) !== 'AUTO'
}

export function showMultilineAnswer(
  assignment: GradingSettings | null | undefined,
  contents: { imagepit_multiline?: unknown } | undefined,
  readOnly: boolean,
  answer: string,
) {
  // A teacher may change the setting after hand-in. A text input would
  // silently strip the line breaks from the displayed answer.
  if (readOnly && /[\r\n]/.test(answer)) return true
  return canConfigureMultiline(assignment) && contents?.imagepit_multiline === true
}
