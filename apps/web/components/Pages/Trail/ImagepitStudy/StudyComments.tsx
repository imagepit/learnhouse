'use client'
import React, { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Trash } from '@phosphor-icons/react'
import { Button, TEXTAREA } from '@/design'
import { addStudyComment, deleteStudyComment, type StudyComment } from '@services/imagepitStudy'
import { NOTE_LENGTH, StudyError } from './StudyJournal'

/** Comments on a day. The learner reads them; those who follow the learner also write. */
export default function StudyComments({
  comments,
  write,
}: {
  comments: StudyComment[]
  write?: {
    planId: number
    day: string
    learnerId: number
    accessToken?: string
    /** Kept by the page, so a look at another day does not lose it. */
    text: string
    onText: (_text: string) => void
    onChange: (_comments: StudyComment[]) => void
  }
}) {
  const { t, i18n } = useTranslation()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const when = new Intl.DateTimeFormat(i18n.language, { dateStyle: 'medium', timeStyle: 'short' })

  const run = async (action: () => Promise<void>) => {
    setBusy(true)
    setError(null)
    try {
      await action()
    } catch (failure) {
      setError(failure)
    } finally {
      setBusy(false)
    }
  }
  const send = (event: React.FormEvent) => {
    event.preventDefault()
    if (!write || !write.text.trim()) return
    void run(async () => {
      write.onChange(await addStudyComment(write.planId, write.day, write.learnerId, write.text, write.accessToken))
      write.onText('')
    })
  }
  const remove = (id: number) =>
    void run(async () => {
      await deleteStudyComment(id, write?.accessToken)
      write?.onChange(comments.filter((item) => item.id !== id))
    })

  return (
    <section aria-labelledby="study-comments" className="border-t border-neutral-100 pt-5">
      <h3 id="study-comments" className="text-sm font-semibold text-neutral-800">{t('imagepit.study.comments.title')}</h3>
      {comments.length === 0 && <p className="mt-2 text-sm text-neutral-500">{t('imagepit.study.comments.empty')}</p>}
      <ul className="mt-3 space-y-3">
        {comments.map((item) => (
          <li key={item.id} className="rounded-xl bg-neutral-50 px-3.5 py-3">
            <div className="flex items-start justify-between gap-2">
              <p className="min-w-0 text-xs text-neutral-500">
                <span className="block truncate font-semibold text-neutral-800" dir="auto">
                  {item.author_name || t('imagepit.study.comments.deletedAuthor')}
                </span>
                <time className="mt-0.5 block" dateTime={item.created_at}>{when.format(new Date(item.created_at))}</time>
              </p>
              {write && item.mine && (
                <Button
                  variant="ghost" size="icon" className="-me-2 -mt-2 shrink-0" disabled={busy}
                  aria-label={t('imagepit.study.comments.remove')} onClick={() => remove(item.id)}
                >
                  <Trash size={14} />
                </Button>
              )}
            </div>
            <p className="mt-2 whitespace-pre-wrap break-words text-sm text-neutral-800" dir="auto">{item.body}</p>
          </li>
        ))}
      </ul>
      {write && (
        <form onSubmit={send} className="mt-3 space-y-2">
          <textarea
            className={TEXTAREA} rows={3} maxLength={NOTE_LENGTH} dir="auto"
            aria-label={t('imagepit.study.comments.write')} placeholder={t('imagepit.study.comments.write')}
            value={write.text} onChange={(event) => write.onText(event.target.value)}
          />
          <div className="flex justify-end">
            <Button type="submit" loading={busy} disabled={busy || !write.text.trim()}>
              {t('imagepit.study.comments.send')}
            </Button>
          </div>
        </form>
      )}
      <StudyError error={error} />
    </section>
  )
}
