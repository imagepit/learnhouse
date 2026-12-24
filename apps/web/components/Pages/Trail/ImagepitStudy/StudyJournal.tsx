'use client'
import React, { useEffect, useEffectEvent, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ChatCircleText, WarningCircle } from '@phosphor-icons/react'
import { Button, Chip, StatusPill, TEXTAREA, type Status } from '@/design'
import { EMPTY_NOTES, REFLECTION, changedNotes, formatDay, journalHint, journalState } from '@/lib/imagepitStudy'
import {
  StudyApiError, saveStudyJournal, unshareStudyJournal,
  type OwnJournal, type SharedJournal, type StudyNotes, type StudyPlanItem,
} from '@services/imagepitStudy'

/** The API's limit for each text. */
export const NOTE_LENGTH = 4000

export type StudyView = 'plan' | 'reflection'

/** Asked before the page moves on: true once nothing would be lost. */
export type LeaveGuard = React.RefObject<() => boolean | Promise<boolean>>

type Edits = { version: number; from: StudyNotes; notes: StudyNotes }

const STATE: Record<'unsaved' | 'draft' | 'shared' | 'changed', Status> = {
  unsaved: 'warning', draft: 'neutral', shared: 'success', changed: 'warning',
}

export function StudyError({ error, action }: { error: unknown; action?: React.ReactNode }) {
  const { t } = useTranslation()
  if (!error) return null
  const code = error instanceof StudyApiError ? error.code : undefined
  return (
    <div role="alert" className="mt-3 flex flex-wrap items-center gap-3 rounded-xl bg-rose-50 px-3.5 py-3 text-sm text-rose-700">
      <WarningCircle size={18} className="shrink-0" />
      <p className="min-w-0 flex-1 basis-60">
        {t(code ? `imagepit.study.errors.${code}` : 'imagepit.study.saveError', { defaultValue: t('imagepit.study.saveError') })}
      </p>
      {action}
    </div>
  )
}

/** One text of the day, to read. */
function Note({ name, text }: { name: keyof StudyNotes; text: string }) {
  const { t } = useTranslation()
  return (
    <div>
      <h3 className="text-sm font-semibold text-neutral-800">{t(`imagepit.study.journal.${name}`)}</h3>
      {text.trim() ? (
        <p className="mt-1.5 whitespace-pre-wrap break-words text-sm leading-relaxed text-neutral-700" dir="auto">{text}</p>
      ) : (
        <p className="mt-1.5 text-sm text-neutral-400">{t('imagepit.study.journal.blank')}</p>
      )}
    </div>
  )
}

/** The learner's own words about a day: drafts, saving and sharing. Mount one per day. */
export default function StudyJournal({
  plan,
  day,
  view,
  journal,
  accessToken,
  guardRef,
  onChange,
  onReload,
}: {
  plan: StudyPlanItem
  day: string
  view: StudyView
  journal: OwnJournal | null
  accessToken?: string
  guardRef?: LeaveGuard
  onChange: (_journal: OwnJournal) => void
  onReload: () => Promise<unknown>
}) {
  const { t, i18n } = useTranslation()
  // What was typed since the last save, with the version it started from. A
  // newer version from the server is not mixed in: the save tells them apart.
  const [edits, setEdits] = useState<Edits | null>(null)
  const [busy, setBusy] = useState<'save' | 'share' | 'unshare' | null>(null)
  const [error, setError] = useState<unknown>(null)
  const saving = useRef<Promise<boolean> | null>(null)
  const unsaved = useRef(false)

  const saved = journal?.draft ?? EMPTY_NOTES
  const version = edits?.version ?? journal?.version ?? 0
  const notes = edits?.notes ?? saved
  const changes = edits ? changedNotes(edits.from, edits.notes) : {}
  const dirty = Object.keys(changes).length > 0
  const state = journalState(journal)
  const label = dirty ? 'unsaved' : state
  const writable = !plan.closed && plan.first_date <= day && day <= plan.last_date
  const short = (date: string) => formatDay(date, i18n.language, { month: 'long', day: 'numeric' })

  const edit = (change: Partial<StudyNotes>) =>
    setEdits((current) => {
      const base = current ?? { version, from: saved, notes: saved }
      return { ...base, notes: { ...base.notes, ...change } }
    })

  const send = async (share: boolean): Promise<boolean> => {
    setBusy(share ? 'share' : 'save')
    setError(null)
    try {
      const next = await saveStudyJournal(plan.id, day, { version, ...changes, share }, accessToken)
      unsaved.current = false
      onChange(next)
      // Typed while the save was on its way: that is not saved yet.
      setEdits((now) => (now && now.notes !== notes ? { version: next.version, from: next.draft, notes: now.notes } : null))
      return true
    } catch (failure) {
      setError(failure)
      return false
    } finally {
      setBusy(null)
      saving.current = null
    }
  }
  const save = (share = false) => (saving.current ??= send(share))

  const unshare = async () => {
    setBusy('unshare')
    setError(null)
    try {
      onChange(await unshareStudyJournal(plan.id, day, accessToken))
    } catch (failure) {
      setError(failure)
    } finally {
      setBusy(null)
    }
  }
  const reload = async () => {
    await onReload()
    setEdits(null)
    setError(null)
  }

  useEffect(() => {
    unsaved.current = dirty
  }, [dirty, edits])
  useEffect(() => {
    if (!guardRef) return
    guardRef.current = () => !dirty || save()
    return () => {
      guardRef.current = () => true
    }
  })
  useEffect(() => {
    if (!dirty) return
    const warn = (event: BeforeUnloadEvent) => event.preventDefault()
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])
  // A link to a lesson or the back button leaves without asking: save what there is.
  const flush = useEffectEvent(() => {
    if (!unsaved.current || saving.current) return
    saveStudyJournal(plan.id, day, { version, ...changes, share: false }, accessToken).then(onChange, () => {})
  })
  useEffect(() => () => flush(), [])

  const field = (name: 'plan' | (typeof REFLECTION)[number]) => (
    <label key={name} className="block">
      <span className="mb-1.5 block text-sm font-semibold text-neutral-800">{t(`imagepit.study.journal.${name}`)}</span>
      <textarea
        className={`${TEXTAREA} field-sizing-content min-h-20`} rows={3} maxLength={NOTE_LENGTH} dir="auto"
        value={notes[name]} onChange={(event) => edit({ [name]: event.target.value })}
      />
    </label>
  )
  const canPlan = writable && day >= plan.today
  const canReflect = writable && day <= plan.today
  // Outside the plan there is nothing to write and nothing to read back.
  if (!writable && !journal) return null

  return (
    <div className="space-y-5">
      {view === 'plan' && canPlan ? field('plan') : <Note name="plan" text={notes.plan} />}
      {view === 'reflection' &&
        (writable && !canReflect ? (
          <p className="text-sm text-neutral-500">{t('imagepit.study.journal.notYet')}</p>
        ) : (
          REFLECTION.map((name) => (canReflect ? field(name) : <Note key={name} name={name} text={notes[name]} />))
        ))}

      <div className="space-y-3 border-t border-neutral-100 pt-5">
        {writable ? (
          <label className="flex items-center gap-2 text-sm text-neutral-800">
            <input type="checkbox" checked={notes.consult} onChange={(event) => edit({ consult: event.target.checked })} />
            {t('imagepit.study.journal.consult')}
          </label>
        ) : (
          notes.consult && <Consult />
        )}
        <div className="flex flex-wrap items-center gap-2">
          <span className="me-auto flex flex-wrap items-center gap-2 text-xs text-neutral-500" aria-live="polite">
            {label !== 'empty' && <StatusPill status={STATE[label]} dot>{t(`imagepit.study.journal.state.${label}`)}</StatusPill>}
            {journal && journal.updated_on !== day && t('imagepit.study.journal.updatedOn', { day: short(journal.updated_on) })}
          </span>
          {writable && (
            <div className="ms-auto flex items-center gap-2">
              <Button loading={busy === 'save'} disabled={!!busy || !dirty} onClick={() => void save()}>
                {t('imagepit.study.journal.save')}
              </Button>
              <Button
                variant="primary" loading={busy === 'share'} onClick={() => void save(true)}
                disabled={!!busy || (!dirty && state !== 'draft' && state !== 'changed')}
              >
                {t('imagepit.study.journal.share')}
              </Button>
            </div>
          )}
        </div>
        <StudyError
          error={error}
          action={error instanceof StudyApiError && error.code ? (
            <Button onClick={() => void reload()}>{t('imagepit.study.journal.reload')}</Button>
          ) : undefined}
        />
        <div className="space-y-1.5 text-xs leading-relaxed text-neutral-500">
          <p>{t(`imagepit.study.journal.${journalHint(!!journal?.shared, writable, plan.closed)}`)}</p>
          {journal?.shared && (
            <button
              type="button" disabled={!!busy} onClick={() => void unshare()}
              className="rounded font-semibold text-neutral-700 underline underline-offset-2 hover:text-neutral-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-neutral-900/30"
            >
              {t('imagepit.study.journal.unshare')}
            </button>
          )}
        </div>
      </div>
    </div>
  )
}

function Consult() {
  const { t } = useTranslation()
  return <Chip tone="amber" icon={<ChatCircleText size={13} />}>{t('imagepit.study.journal.consult')}</Chip>
}

/** A shared day as those who follow the learner read it. */
export function SharedStudyJournal({ day, view, journal }: { day: string; view: StudyView; journal: SharedJournal | null }) {
  const { t, i18n } = useTranslation()
  if (!journal) return <p className="text-sm text-neutral-500">{t('imagepit.study.journal.nothingShared')}</p>
  const { shared, shared_on } = journal
  return (
    <div className="space-y-5">
      {(shared.consult || shared_on !== day) && (
        <p className="flex flex-wrap items-center gap-2 text-xs text-neutral-500">
          {shared.consult && <Consult />}
          {shared_on !== day &&
            t('imagepit.study.journal.sharedOn', { day: formatDay(shared_on, i18n.language, { month: 'long', day: 'numeric' }) })}
        </p>
      )}
      <Note name="plan" text={shared.plan} />
      {view === 'reflection' && REFLECTION.map((name) => <Note key={name} name={name} text={shared[name]} />)}
    </div>
  )
}
