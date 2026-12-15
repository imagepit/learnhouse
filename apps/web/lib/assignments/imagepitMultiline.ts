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
  answer: string,
) {
  // A text input strips newlines. The next edit would then overwrite a
  // saved draft with the flattened text, even before the learner submits.
  if (/[\r\n]/.test(answer)) return true
  return canConfigureMultiline(assignment) && contents?.imagepit_multiline === true
}
