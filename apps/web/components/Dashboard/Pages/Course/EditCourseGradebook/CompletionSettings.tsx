import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Button, SectionCard } from '@/design'
import type { CourseGradebook } from '@services/courses/courseGradebook'

const label = 'dashboard.courses.settings.gradebook.completion'

export default function CompletionSettings({
  assignments, chapters, policy, onSave,
}: Pick<CourseGradebook, 'assignments' | 'chapters'> & {
  policy: CourseGradebook['completion_policy']
  onSave: (_assignmentUuids: string[]) => Promise<'saved' | 'locked'>
}) {
  const { t } = useTranslation()
  const [draft, setDraft] = useState<string[]>()
  const [saving, setSaving] = useState(false)
  const [feedback, setFeedback] = useState<'saved' | 'save_error'>()
  const required = policy.required_assignment_uuids
  const eligible = new Set(policy.eligible_assignment_uuids)
  const choices = new Set([...eligible, ...required])
  // A background refresh can lock the course before the teacher clicks save.
  const selected = policy.locked ? required : draft ?? required
  const changed = selected.length !== required.length || selected.some(uuid => !required.includes(uuid))
  const canSave = changed && selected.every(uuid => eligible.has(uuid))
  const assignmentByUuid = new Map(assignments.map(assignment => [assignment.assignment_uuid, assignment]))
  const chapterById = new Map(chapters.map(chapter => [chapter.id, chapter.name]))

  function changeSelection(ids: string[]) {
    setDraft(ids)
    setFeedback(undefined)
  }

  async function save() {
    if (!canSave || policy.locked || saving) return
    setSaving(true)
    setFeedback(undefined)
    try {
      const status = await onSave(selected)
      setDraft(undefined)
      if (status === 'saved') setFeedback('saved')
    } catch {
      setFeedback('save_error')
    } finally {
      setSaving(false)
    }
  }

  return (
    <SectionCard title={t(`${label}.title`)} description={t(`${label}.description`)}>
      <div className="space-y-3 text-sm">
        {policy.locked && (
          <p role="status">{t(`${label}.locked`)} {draft && t(`${label}.discarded`)}</p>
        )}
        {eligible.size === 0 && <p className="text-lh-fg-muted">{t(`${label}.empty`)}</p>}
        {choices.size > 0 && (
          <fieldset disabled={policy.locked || saving} className="space-y-2">
            <legend className="pb-2 font-medium">{t(`${label}.assignments`)}</legend>
            {[...choices].map(uuid => {
              const assignment = assignmentByUuid.get(uuid)
              const chapterName = assignment?.chapter_id == null ? undefined : chapterById.get(assignment.chapter_id)
              const checked = selected.includes(uuid)
              return (
                <label key={uuid} className="flex items-start gap-2">
                  <input
                    className="mt-0.5 size-4 shrink-0 accent-lh-ink"
                    type="checkbox"
                    checked={checked}
                    onChange={event => changeSelection(event.target.checked
                      ? [...selected, uuid]
                      : selected.filter(id => id !== uuid))}
                  />
                  <span className="min-w-0 break-words">
                    {assignment?.title ?? t(`${label}.missing_assignment`)}
                    {!eligible.has(uuid) && <span className="ms-2 text-lh-fg-muted">{t('imagepit.completion.unavailable')}</span>}
                    {chapterName && <span className="block text-xs text-lh-fg-muted">{chapterName}</span>}
                  </span>
                </label>
              )
            })}
          </fieldset>
        )}
        {!policy.locked && choices.size > 0 && (
          <div className="flex flex-wrap gap-2">
            <Button variant="primary" disabled={!canSave} loading={saving} onClick={save}>
              {t(`${label}.save`)}
            </Button>
            {selected.length > 0 && (
              <Button disabled={saving} onClick={() => changeSelection([])}>{t(`${label}.unselect`)}</Button>
            )}
          </div>
        )}
        {!policy.locked && feedback === 'saved' && <p role="status">{t(`${label}.saved`)}</p>}
        {!policy.locked && feedback === 'save_error' && <p role="alert" className="text-lh-danger">{t(`${label}.save_error`)}</p>}
      </div>
    </SectionCard>
  )
}
