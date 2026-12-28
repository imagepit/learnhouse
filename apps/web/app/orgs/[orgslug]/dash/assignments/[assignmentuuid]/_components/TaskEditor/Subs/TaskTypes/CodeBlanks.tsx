'use client'

import { Fragment } from 'react'
import { useTranslation } from 'react-i18next'

const marker = /\{\{([A-Za-z][A-Za-z0-9_]{0,31})\}\}/g
const answerLimit = 256

export type BlankRule = { id: string; mode?: 'exact' | 'behavior'; answer?: string }
export type BlankAnswer = { id: string; value: string }
export type BlankSubmission = {
  format: 'code_blanks'
  version: string
  answers: BlankAnswer[]
  snapshot: { template: string; language_id: number; max_grade: number }
  grading_pending_reason?: 'judge0_unavailable' | 'version_changed'
}

export function blankIds(template: string) {
  return Array.from(template.matchAll(marker), (match) => match[1])
}

export function fillTemplate(template: string, answers: Record<string, string>) {
  return template.replace(marker, (_, id) => Object.hasOwn(answers, id) ? answers[id] : '')
}

// `size` counts half-width characters. Japanese text takes about two each, and
// a clipped end hides the `);` a learner has to check.
export function fieldSize(value: string) {
  const width = Array.from(value).reduce((sum, char) => sum + (char.charCodeAt(0) > 0xff ? 2 : 1), 0)
  return Math.min(80, Math.max(12, width + 2))
}

const fieldClass = 'rounded-md border border-slate-300 bg-white px-2 py-1 text-sm'

export function CodeBlanksEditor({ template, blanks, onChange }: {
  template: string
  blanks: BlankRule[]
  onChange: (template: string, blanks: BlankRule[]) => void
}) {
  const { t } = useTranslation()
  const ids = blankIds(template)
  const uniqueIds = [...new Set(ids)]

  function updateTemplate(next: string) {
    const rules = new Map(blanks.map((blank) => [blank.id, blank]))
    const nextBlanks = [...new Set(blankIds(next))].map((id) => rules.get(id) ?? { id, mode: 'behavior' as const })
    onChange(next, nextBlanks)
  }

  function updateBlank(id: string, values: Partial<BlankRule>) {
    onChange(template, blanks.map((blank) => blank.id === id ? { ...blank, ...values } : blank))
  }

  return (
    <div className="space-y-3">
      <label className="flex flex-col gap-1 text-sm font-medium text-slate-700">
        {t('code_blanks.template')}
        <textarea
          dir="ltr"
          className={`${fieldClass} font-mono`}
          rows={8}
          maxLength={12000}
          value={template}
          onChange={(event) => updateTemplate(event.target.value)}
        />
      </label>
      <p className="text-xs text-slate-600">{t('code_blanks.marker_help')}</p>
      {uniqueIds.length !== ids.length && (
        <p role="alert" className="text-sm text-rose-700">{t('code_blanks.duplicate_id')}</p>
      )}
      {blanks.map((blank) => (
        <div key={blank.id} className="grid grid-cols-1 gap-2 rounded-lg border border-slate-200 p-3 sm:grid-cols-[auto_1fr_1fr] sm:items-end">
          <code className="pb-1 text-sm font-semibold">{blank.id}</code>
          <label className="flex flex-col gap-1 text-xs font-medium">
            {t('code_blanks.scoring')}
            <select
              className={fieldClass}
              value={blank.mode ?? 'behavior'}
              onChange={(event) => updateBlank(blank.id, { mode: event.target.value === 'exact' ? 'exact' : 'behavior' })}
            >
              <option value="behavior">{t('code_blanks.behavior')}</option>
              <option value="exact">{t('code_blanks.exact')}</option>
            </select>
          </label>
          <label className="flex flex-col gap-1 text-xs font-medium">
            {t('code_blanks.reference_answer', { id: blank.id })}
            <input
              dir="ltr"
              className={`${fieldClass} font-mono`}
              value={blank.answer ?? ''}
              maxLength={answerLimit}
              onChange={(event) => updateBlank(blank.id, { answer: event.target.value })}
            />
          </label>
        </div>
      ))}
    </div>
  )
}

export function CodeBlanks({ template, answers, onChange, locked, antiPaste }: {
  template: string
  answers: Record<string, string>
  onChange: (id: string, value: string) => void
  locked: boolean
  antiPaste: boolean
}) {
  const { t } = useTranslation()
  const parts = template.split(marker)
  const missing = blankIds(template).filter((id) => !Object.hasOwn(answers, id) || !answers[id].trim()).length

  return (
    <div className="space-y-2">
      <div dir="ltr" className="overflow-auto whitespace-pre-wrap rounded-lg bg-slate-950 p-4 font-mono text-sm leading-loose text-slate-100">
        {parts.map((part, index) => {
          if (index % 2 === 0) return <Fragment key={index}>{part}</Fragment>
          const value = Object.hasOwn(answers, part) ? answers[part] : ''
          return (
            <input
              key={part}
              className="mx-0.5 max-w-full rounded border border-sky-400 bg-slate-800 px-1.5 text-sky-100 focus:outline-2 focus:outline-sky-300"
              aria-label={t('code_blanks.answer', { id: part })}
              placeholder={t('code_blanks.unanswered')}
              autoCapitalize="none"
              autoComplete="off"
              spellCheck={false}
              size={fieldSize(value)}
              maxLength={answerLimit}
              readOnly={locked}
              value={value}
              onChange={(event) => onChange(part, event.target.value)}
              onPaste={antiPaste ? (event) => event.preventDefault() : undefined}
              onDrop={antiPaste ? (event) => event.preventDefault() : undefined}
            />
          )
        })}
      </div>
      <p className="text-xs text-slate-600">{t('code_blanks.unanswered_count', { count: missing })}</p>
    </div>
  )
}
