// Shared learner-facing styles for assignment tasks, so every task type
// (quiz, short answer, number, file, form, code) reads as one form.

/** Fired to open the hand-in confirmation from the inline panel at the end of the tasks. */
export const ASSIGNMENT_SUBMIT_EVENT = 'lh:assignment-submit'

/** Fired to open the confirmation that takes back a hand-in waiting for a grade. */
export const ASSIGNMENT_REOPEN_EVENT = 'lh:assignment-reopen'

/** Whether to offer taking a hand-in back. The server also refuses once grading has started. */
export function canReopenSubmission({ status, ungraded, pastDue, tasks }: {
  status?: string | null
  ungraded?: boolean | null
  pastDue: boolean
  tasks: readonly { assignment_type: string }[] | undefined
}): boolean {
  return status === 'SUBMITTED' && !ungraded && !pastDue &&
    Array.isArray(tasks) && tasks.some(task => task.assignment_type === 'FILE_SUBMISSION')
}

/** The learner's message for a refused file. The server's own text is English. */
export function uploadErrorKey({ status, data }: { status?: number; data?: any }): string {
  const reason = status === 413 ? 'too_large'
    : status === 415
      ? String(data?.detail).includes('corrupted') ? 'corrupted' : 'type_not_allowed'
      : status === 429 ? 'too_many'
        : status === 403 && String(data?.detail).includes('deadline') ? 'past_due'
          : 'failed'
  return `assignments.upload_error.${reason}`
}

export function hasCodeBlankTasks(tasks: readonly { contents?: { format?: string } }[] | undefined): boolean {
  return Array.isArray(tasks) && tasks.some(task => task.contents?.format === 'code_blanks')
}

export function getSequentialQuizQuestions(tasks: readonly { assignment_type: string; contents?: { questions?: unknown } }[] | undefined) {
  if (!Array.isArray(tasks) || tasks.length !== 1 || tasks[0].assignment_type !== 'QUIZ') return []
  const questions = tasks[0].contents?.questions
  return Array.isArray(questions) && questions.length > 1 ? questions : []
}

export const answerInputClass =
  'w-full h-12 md:h-11 rounded-xl border border-neutral-200 bg-white px-4 text-base md:text-sm text-neutral-900 ' +
  'placeholder:text-neutral-400 outline-none transition-[border-color,box-shadow] ' +
  'focus:border-teal-500 focus:ring-4 focus:ring-teal-500/15 read-only:bg-neutral-50 read-only:text-neutral-600 read-only:focus:ring-0 read-only:focus:border-neutral-200'

export const promptTextClass = 'text-sm leading-relaxed text-neutral-600 whitespace-pre-wrap'

export const answerKeyPanelClass = 'flex flex-col gap-1.5 rounded-xl border border-emerald-200/70 bg-emerald-50/70 p-3'

// Whether a saved task submission holds an actual answer. Covers every task
// payload shape: free text / number ({ answer }), quiz ({ submissions }),
// file ({ fileUUID }), code ({ code }), code blanks ({ answers }) and fill-in forms ({ submissions }).
export function taskSubmissionHasAnswer(taskSubmission: any): boolean {
  const ts = taskSubmission?.task_submission ?? taskSubmission
  if (!ts || typeof ts !== 'object') return false
  if (typeof ts.answer === 'string' && ts.answer.trim()) return true
  if (typeof ts.answer === 'number') return true
  if (ts.fileUUID) return true
  if (typeof ts.code === 'string' && ts.code.trim()) return true
  if (ts.format === 'code_blanks' && Array.isArray(ts.answers)) {
    return ts.answers.some((answer: any) => typeof answer?.value === 'string' && answer.value.trim().length > 0)
  }
  if (Array.isArray(ts.submissions)) {
    return ts.submissions.some(
      (s: any) => s?.answer === true || (typeof s?.answer === 'string' && s.answer.trim().length > 0)
    )
  }
  return false
}
