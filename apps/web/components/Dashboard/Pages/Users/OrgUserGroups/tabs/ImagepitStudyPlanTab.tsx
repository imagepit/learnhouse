'use client'
// IMAGEPIT: the "Study plan" tab of a group. Managers draft dated chapters from
// a learning path, adjust them and save. Saved days up to today stay as they are.
import React, { useState } from 'react'
import toast from 'react-hot-toast'
import { useTranslation } from 'react-i18next'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, CalendarBlank, Info, ListChecks, PencilSimple, Plus, Trash, WarningCircle } from '@phosphor-icons/react'
import { Button, ConfirmDialog, EmptyState, FieldLabel, INPUT, Modal, Panel, SectionCard, Skeleton } from '@/design'
import { usePaths } from '@/hooks/queries/usePaths'
import { addDays, formatDay, planRanges } from '@/lib/imagepitStudy'
import {
  createStudyPlan,
  deleteStudyPlan,
  draftStudyPlan,
  listGroupStudyPlans,
  listStudyCourses,
  listStudySections,
  readStudyPlan,
  studyKeys,
  StudyApiError,
  updateStudyPlan,
  type StudyDay,
  type StudyHoliday,
  type StudyPlan,
  type StudyPlanSummary,
  type StudySchedule,
} from '@services/imagepitStudy'
import { RowSkeleton } from '../../usersUi'
import { useUG, type GroupDetail } from '../groupsApi'

type SectionChoice = { activity_uuid: string; section_id: string; activity_name: string; title: string }
type Row = {
  key: number
  date: string
  // "course|chapter", empty once the material has been deleted.
  chapter: string
  label: string
  theme: string
  sections: SectionChoice[]
}
type Draft = { rows: Row[]; holidays: StudyHoliday[] }

let nextKey = 0
const newKey = () => ++nextKey
const byDate = <T extends { date: string }>(items: T[]) => [...items].sort((a, b) => a.date.localeCompare(b.date))
const sectionKey = (item: { activity_uuid: string; section_id: string }) => `${item.activity_uuid}#${item.section_id}`

const toSchedule = ({ rows, holidays }: Draft): StudySchedule => ({
  holidays,
  entries: byDate(rows).map(({ date, chapter, theme, sections }) => ({
    date,
    course_uuid: chapter.split('|')[0],
    chapter_uuid: chapter.split('|')[1] ?? '',
    theme,
    sections: sections.map(({ activity_uuid, section_id }) => ({ activity_uuid, section_id })),
  })),
})

function useStudyErrors() {
  const { t, i18n } = useTranslation()
  return (error: unknown) => {
    if (!(error instanceof StudyApiError) || !error.code) return error instanceof Error ? error.message : String(error)
    const day = error.date ? formatDay(error.date, i18n.language, { dateStyle: 'medium' }) : ''
    return t(`imagepit.study.errors.${error.code}`, { day, defaultValue: error.message })
  }
}

export default function ImagepitStudyPlanTab({ group }: { group: GroupDetail }) {
  const { t, i18n } = useTranslation()
  const { token } = useUG()
  const queryClient = useQueryClient()
  const describe = useStudyErrors()
  const canRead = group.capabilities.progress
  const [open, setOpen] = useState<'new' | StudyPlanSummary | null>(null)
  const [deleting, setDeleting] = useState<StudyPlanSummary | null>(null)
  const { data: plans, isError, refetch } = useQuery({
    queryKey: studyKeys.group(group.id),
    queryFn: () => listGroupStudyPlans(group.id, token),
    enabled: canRead && !!token,
  })
  const close = () => {
    setOpen(null)
    void queryClient.invalidateQueries({ queryKey: studyKeys.all })
  }
  const remove = async (plan: StudyPlanSummary) => {
    try {
      await deleteStudyPlan(plan.id, plan.version, token)
      toast.success(t('imagepit.study.deleted'))
    } catch (error) {
      toast.error(describe(error))
    }
    close()
  }

  if (!canRead) {
    return <Panel><EmptyState icon={<CalendarBlank size={22} />} title={t('imagepit.study.needsProgress')} /></Panel>
  }
  if (isError) {
    return (
      <Panel>
        <EmptyState
          icon={<WarningCircle size={22} />}
          title={t('imagepit.study.loadError')}
          action={<Button onClick={() => void refetch()}>{t('imagepit.study.retry')}</Button>}
        />
      </Panel>
    )
  }
  if (!plans) return <Panel><RowSkeleton rows={3} /></Panel>
  if (open === 'new') return <NewPlan group={group} plans={plans} onClose={close} />
  if (open) return <ExistingPlan group={group} plan={open} onClose={close} />

  const period = (plan: StudyPlanSummary) =>
    [plan.first_date, plan.last_date].map((day) => formatDay(day, i18n.language, { dateStyle: 'medium' })).join(' – ')
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
        <p className="flex-1 text-sm text-neutral-500">{t('imagepit.study.intro')}</p>
        <Button variant="primary" icon={<Plus size={14} />} onClick={() => setOpen('new')}>{t('imagepit.study.create')}</Button>
      </div>
      <Panel divided>
        {plans.length === 0 && <EmptyState icon={<CalendarBlank size={22} />} title={t('imagepit.study.none')} />}
        {plans.map((plan) => (
          <div key={plan.id} className="flex flex-wrap items-center gap-3 px-5 py-3.5">
            <div className="min-w-0 flex-1 basis-56">
              <p className="truncate text-sm font-semibold text-neutral-900" dir="auto">{plan.name}</p>
              <p className="text-xs text-neutral-500" dir="auto">{plan.path_name} · {period(plan)}</p>
            </div>
            <Button icon={<PencilSimple size={14} />} onClick={() => setOpen(plan)}>{t('imagepit.study.edit')}</Button>
            {plan.today < plan.first_date && (
              <Button variant="danger-ghost" icon={<Trash size={14} />} onClick={() => setDeleting(plan)}>{t('common.delete')}</Button>
            )}
          </div>
        ))}
      </Panel>
      <ConfirmDialog
        open={!!deleting}
        onOpenChange={(next) => !next && setDeleting(null)}
        title={t('imagepit.study.deleteTitle')}
        message={t('imagepit.study.deleteMessage', { name: deleting?.name })}
        confirmLabel={t('common.delete')}
        onConfirm={() => deleting && remove(deleting)}
      />
    </div>
  )
}

// ---------- create ----------

function NewPlan({ group, plans, onClose }: { group: GroupDetail; plans: StudyPlanSummary[]; onClose: () => void }) {
  const { t, i18n } = useTranslation()
  const { token, orgId } = useUG()
  const describe = useStudyErrors()
  const { data: paths } = usePaths(orgId)
  const free = paths?.filter((path) => !plans.some((plan) => plan.path_uuid === path.path_uuid))
  const [pathUuid, setPathUuid] = useState('')
  const [name, setName] = useState('')
  const [start, setStart] = useState('')
  const [weekdays, setWeekdays] = useState([0, 1, 2, 3, 4])
  const [daysPerChapter, setDaysPerChapter] = useState('1')
  const [electives, setElectives] = useState<string[]>([])
  const [draft, setDraft] = useState<Draft>({ rows: [], holidays: [] })
  const [drafting, setDrafting] = useState(false)
  const { data: courses } = useStudyCourses(group.id, pathUuid)
  const optional = courses?.filter((course) => !course.required) ?? []
  // Any Monday to Sunday week gives the day names.
  const names = Array.from({ length: 7 }, (_, index) => formatDay(addDays('2024-01-01', index), i18n.language, { weekday: 'short' }))
  const toggle = <T,>(items: T[], item: T) => (items.includes(item) ? items.filter((other) => other !== item) : [...items, item])

  const place = async () => {
    setDrafting(true)
    try {
      const entries = await draftStudyPlan(group.id, {
        path_uuid: pathUuid,
        start_date: start,
        weekdays,
        holidays: draft.holidays,
        days_per_chapter: Number(daysPerChapter),
        elective_uuids: electives,
      }, token)
      setDraft((current) => ({
        ...current,
        rows: entries.map((entry) => ({
          key: newKey(),
          date: entry.date,
          chapter: `${entry.course_uuid}|${entry.chapter_uuid}`,
          label: `${entry.course_name} / ${entry.chapter_name}`,
          theme: '',
          sections: [],
        })),
      }))
    } catch (error) {
      toast.error(describe(error))
    } finally {
      setDrafting(false)
    }
  }

  return (
    <div className="flex flex-col gap-5">
      <Back onClick={onClose} />
      <SectionCard title={t('imagepit.study.conditions')} description={t('imagepit.study.conditionsHint')}>
        <div className="grid gap-4 sm:grid-cols-2">
          <label className="block">
            <FieldLabel>{t('imagepit.study.path')}</FieldLabel>
            <select
              className={INPUT}
              value={pathUuid}
              onChange={(event) => {
                setPathUuid(event.target.value)
                setName(free?.find((path) => path.path_uuid === event.target.value)?.name ?? '')
                setElectives([])
                setDraft((current) => ({ ...current, rows: [] }))
              }}
            >
              <option value="">{free && !free.length ? t('imagepit.study.noPath') : t('imagepit.study.choosePath')}</option>
              {free?.map((path) => <option key={path.path_uuid} value={path.path_uuid}>{path.name}</option>)}
            </select>
          </label>
          <label className="block">
            <FieldLabel>{t('imagepit.study.name')}</FieldLabel>
            <input className={INPUT} value={name} maxLength={200} onChange={(event) => setName(event.target.value)} />
          </label>
          <label className="block">
            <FieldLabel>{t('imagepit.study.startDate')}</FieldLabel>
            <input type="date" className={INPUT} value={start} onChange={(event) => setStart(event.target.value)} />
          </label>
          <label className="block">
            <FieldLabel>{t('imagepit.study.daysPerChapter')}</FieldLabel>
            <input
              type="number"
              min={1}
              max={60}
              className={INPUT}
              value={daysPerChapter}
              onChange={(event) => setDaysPerChapter(event.target.value)}
            />
          </label>
          <fieldset className="sm:col-span-2">
            <legend className="mb-1.5 text-sm font-semibold text-neutral-800">{t('imagepit.study.weekdays')}</legend>
            <div className="flex flex-wrap gap-2">
              {names.map((label, index) => (
                <Button
                  key={index}
                  variant={weekdays.includes(index) ? 'primary' : 'secondary'}
                  aria-pressed={weekdays.includes(index)}
                  onClick={() => setWeekdays(toggle(weekdays, index))}
                >
                  {label}
                </Button>
              ))}
            </div>
          </fieldset>
          {optional.length > 0 && (
            <fieldset className="sm:col-span-2">
              <legend className="mb-1.5 text-sm font-semibold text-neutral-800">{t('imagepit.study.electives')}</legend>
              <div className="flex flex-col gap-2">
                {optional.map((course) => (
                  <label key={course.course_uuid} className="flex items-center gap-2 text-sm text-neutral-700">
                    <input
                      type="checkbox"
                      checked={electives.includes(course.course_uuid)}
                      onChange={() => setElectives(toggle(electives, course.course_uuid))}
                    />
                    <span dir="auto">{course.name}</span>
                  </label>
                ))}
              </div>
            </fieldset>
          )}
          <div className="sm:col-span-2">
            <Holidays holidays={draft.holidays} onChange={(holidays) => setDraft({ ...draft, holidays })} />
          </div>
        </div>
        <div className="mt-5 flex flex-wrap items-center justify-end gap-3">
          {draft.rows.length > 0 && <p className="text-xs text-neutral-500">{t('imagepit.study.draftAgainHint')}</p>}
          <Button
            variant={draft.rows.length ? 'secondary' : 'primary'}
            loading={drafting}
            disabled={!pathUuid || !start || !weekdays.length || !(Number(daysPerChapter) >= 1)}
            onClick={place}
          >
            {t(draft.rows.length ? 'imagepit.study.draftAgain' : 'imagepit.study.draft')}
          </Button>
        </div>
      </SectionCard>
      {draft.rows.length > 0 && (
        <>
          <Entries group={group} pathUuid={pathUuid} draft={draft} onChange={setDraft} />
          <SaveBar
            ready={!!name.trim()}
            draft={draft}
            onSave={() => createStudyPlan(group.id, { path_uuid: pathUuid, name, schedule: toSchedule(draft) }, token)}
            onSaved={onClose}
          />
        </>
      )}
    </div>
  )
}

// ---------- edit ----------

/** The API answers six weeks at a time; the editor needs every remaining day. */
async function loadWholePlan(plan: StudyPlanSummary, token?: string): Promise<StudyPlan> {
  const parts = await Promise.all(
    planRanges(plan.first_date, plan.last_date).map(({ start, end }) => readStudyPlan(plan.id, start, end, token))
  )
  if (parts.some((part) => part.version !== plan.version || part.today !== plan.today)) {
    throw new StudyApiError('The plan has changed', 409, 'STUDY_PLAN_CHANGED')
  }
  return { ...parts[0], days: parts.flatMap((part) => part.days), holidays: parts.flatMap((part) => part.holidays) }
}

function ExistingPlan({ group, plan, onClose }: { group: GroupDetail; plan: StudyPlanSummary; onClose: () => void }) {
  const { token } = useUG()
  const describe = useStudyErrors()
  const { data, error } = useQuery({
    queryKey: studyKeys.whole(plan.id, plan.version),
    queryFn: () => loadWholePlan(plan, token),
    // The editor works on its own copy; a refetch must not replace it.
    staleTime: Infinity,
    gcTime: 0,
    retry: false,
  })
  return (
    <div className="flex flex-col gap-5">
      <Back onClick={onClose} />
      {data ? (
        <PlanEditor group={group} plan={data} onClose={onClose} />
      ) : (
        <Panel>
          {error ? <EmptyState icon={<WarningCircle size={22} />} title={describe(error)} /> : <RowSkeleton rows={6} />}
        </Panel>
      )}
    </div>
  )
}

function PlanEditor({ group, plan, onClose }: { group: GroupDetail; plan: StudyPlan; onClose: () => void }) {
  const { t } = useTranslation()
  const { token } = useUG()
  const [name, setName] = useState(plan.name)
  const [saved] = useState<Draft>(() => ({
    holidays: plan.holidays.filter((holiday) => holiday.date > plan.today),
    rows: plan.days.filter((day) => day.date > plan.today).flatMap((day) =>
      day.entries.map((entry) => ({
        key: newKey(),
        date: day.date,
        chapter: entry.course_uuid && entry.chapter_uuid ? `${entry.course_uuid}|${entry.chapter_uuid}` : '',
        label: `${entry.course_name} / ${entry.chapter_name}`,
        theme: entry.theme,
        sections: entry.whole_chapter ? [] : entry.sections,
      }))
    ),
  }))
  const [draft, setDraft] = useState(saved)
  const started = plan.days.filter((day) => day.date <= plan.today)

  return (
    <>
      <SectionCard>
        <div className="grid gap-4 sm:grid-cols-2">
          <label className="block">
            <FieldLabel>{t('imagepit.study.name')}</FieldLabel>
            <input className={INPUT} value={name} maxLength={200} onChange={(event) => setName(event.target.value)} />
          </label>
          <div>
            <FieldLabel>{t('imagepit.study.path')}</FieldLabel>
            <p className="py-2 text-sm text-neutral-600" dir="auto">{plan.path_name}</p>
          </div>
          <div className="sm:col-span-2">
            <Holidays holidays={draft.holidays} after={plan.today} onChange={(holidays) => setDraft({ ...draft, holidays })} />
          </div>
        </div>
      </SectionCard>
      {started.length > 0 && <StartedDays days={started} />}
      <Entries group={group} pathUuid={plan.path_uuid} draft={draft} after={plan.today} onChange={setDraft} />
      <SaveBar
        ready={!!name.trim()}
        draft={draft}
        onSave={() =>
          updateStudyPlan(plan.id, {
            version: plan.version,
            today: plan.today,
            name,
            // A new name alone leaves the days untouched.
            ...(draft === saved ? {} : { schedule: toSchedule(draft) }),
          }, token)
        }
        onSaved={onClose}
      />
    </>
  )
}

// ---------- shared pieces ----------

function useStudyCourses(groupId: number, pathUuid: string) {
  const { token } = useUG()
  return useQuery({
    queryKey: studyKeys.courses(groupId, pathUuid),
    queryFn: () => listStudyCourses(groupId, pathUuid, token),
    enabled: !!pathUuid,
    staleTime: 60_000,
  })
}

function Back({ onClick }: { onClick: () => void }) {
  const { t } = useTranslation()
  return (
    <Button variant="ghost" className="self-start" icon={<ArrowLeft size={14} className="rtl:rotate-180" />} onClick={onClick}>
      {t('imagepit.study.back')}
    </Button>
  )
}

function Holidays({ holidays, after, onChange }: { holidays: StudyHoliday[]; after?: string; onChange: (_items: StudyHoliday[]) => void }) {
  const { t, i18n } = useTranslation()
  const [date, setDate] = useState('')
  const [name, setName] = useState('')
  return (
    <fieldset>
      <legend className="mb-1.5 text-sm font-semibold text-neutral-800">{t('imagepit.study.holidays')}</legend>
      <ul className="mb-2 flex flex-wrap gap-2 empty:hidden">
        {holidays.map((holiday) => (
          <li key={holiday.date} className="flex items-center gap-1 rounded-lg bg-neutral-100 ps-2.5 text-xs text-neutral-700">
            <span dir="auto">{formatDay(holiday.date, i18n.language, { month: 'short', day: 'numeric', weekday: 'short' })} {holiday.name}</span>
            <Button
              variant="ghost"
              size="icon"
              aria-label={t('imagepit.study.removeHoliday', { name: holiday.name || holiday.date })}
              onClick={() => onChange(holidays.filter((item) => item !== holiday))}
            >
              <Trash size={13} />
            </Button>
          </li>
        ))}
      </ul>
      <div className="flex flex-wrap gap-2">
        <input
          type="date"
          aria-label={t('imagepit.study.holidayDate')}
          min={after && addDays(after, 1)}
          className={`${INPUT} sm:!w-44`}
          value={date}
          onChange={(event) => setDate(event.target.value)}
        />
        <input
          aria-label={t('imagepit.study.holidayName')}
          placeholder={t('imagepit.study.holidayName')}
          maxLength={200}
          className={`${INPUT} sm:!w-56`}
          value={name}
          onChange={(event) => setName(event.target.value)}
        />
        <Button
          size="lg"
          icon={<Plus size={14} />}
          disabled={!date}
          onClick={() => {
            onChange(byDate([...holidays.filter((item) => item.date !== date), { date, name: name.trim() }]))
            setDate('')
            setName('')
          }}
        >
          {t('imagepit.study.addHoliday')}
        </Button>
      </div>
    </fieldset>
  )
}

function StartedDays({ days }: { days: StudyDay[] }) {
  const { t, i18n } = useTranslation()
  return (
    <details className="rounded-2xl bg-white nice-shadow">
      <summary className="cursor-pointer px-5 py-4 text-sm font-semibold text-neutral-700">
        {t('imagepit.study.startedDays', { count: days.length })}
      </summary>
      <ul className="divide-y divide-neutral-100 border-t border-neutral-100">
        {days.map((day) => (
          <li key={day.date} className="flex flex-wrap gap-x-4 gap-y-1 px-5 py-2.5 text-sm text-neutral-600">
            <span className="w-28 shrink-0 tabular-nums">{formatDay(day.date, i18n.language, { month: 'short', day: 'numeric', weekday: 'short' })}</span>
            <span className="min-w-0 flex-1" dir="auto">
              {day.entries.map((entry) => [entry.course_name, entry.chapter_name, entry.theme].filter(Boolean).join(' / ')).join(', ')}
            </span>
          </li>
        ))}
      </ul>
    </details>
  )
}

function Entries({ group, pathUuid, draft, after, onChange }: {
  group: GroupDetail
  pathUuid: string
  draft: Draft
  after?: string
  onChange: (_draft: Draft) => void
}) {
  const { t, i18n } = useTranslation()
  const { data: courses } = useStudyCourses(group.id, pathUuid)
  const [choosing, setChoosing] = useState<Row | null>(null)
  const { rows } = draft
  const setRows = (next: Row[]) => onChange({ ...draft, rows: next })
  const change = (key: number, fields: Partial<Row>) => setRows(rows.map((row) => (row.key === key ? { ...row, ...fields } : row)))
  const offered = new Set(courses?.flatMap((course) => course.chapters.map((chapter) => `${course.course_uuid}|${chapter.chapter_uuid}`)))

  const add = () => {
    const last = byDate(rows).at(-1)
    const course = courses?.find((item) => item.chapters.length)
    const date = last ? addDays(last.date, 1) : after ? addDays(after, 1) : ''
    setRows([...rows, {
      key: newKey(),
      date,
      chapter: last?.chapter ?? (course ? `${course.course_uuid}|${course.chapters[0].chapter_uuid}` : ''),
      label: last?.label ?? '',
      theme: '',
      sections: [],
    }])
  }

  return (
    <SectionCard
      title={t('imagepit.study.entries', { count: rows.length })}
      description={t(after ? 'imagepit.study.entriesHintSaved' : 'imagepit.study.entriesHint')}
      actions={<Button icon={<Plus size={14} />} onClick={add}>{t('imagepit.study.addEntry')}</Button>}
      bodyClassName="px-5 pb-5 pt-3"
    >
      <ul className="divide-y divide-neutral-100">
        {rows.map((row) => (
          <li
            key={row.key}
            data-testid="study-row"
            className="grid gap-2 py-3 sm:grid-cols-2 xl:grid-cols-[12rem_minmax(0,3fr)_minmax(0,2fr)_9rem_auto] xl:items-center"
          >
            <span className="flex items-center gap-2">
              <input
                type="date"
                aria-label={t('imagepit.study.date')}
                min={after && addDays(after, 1)}
                className={INPUT}
                value={row.date}
                onChange={(event) => change(row.key, { date: event.target.value })}
                // Sorting while a date is being typed would move the field away.
                onBlur={() => {
                  const sorted = byDate(rows)
                  if (sorted.some((item, index) => item !== rows[index])) setRows(sorted)
                }}
              />
              <span className="w-7 shrink-0 text-xs text-neutral-500">
                {row.date && formatDay(row.date, i18n.language, { weekday: 'short' })}
              </span>
            </span>
            <select
              aria-label={t('imagepit.study.chapterLabel')}
              className={INPUT}
              value={row.chapter}
              onChange={(event) => change(row.key, { chapter: event.target.value, sections: [] })}
            >
              {/* Keep showing material that is gone or that this manager cannot open. */}
              {!offered.has(row.chapter) && (
                <option value={row.chapter}>{row.chapter ? row.label : t('imagepit.study.missingNamed', { name: row.label })}</option>
              )}
              {courses?.map((course) => (
                <optgroup key={course.course_uuid} label={course.name}>
                  {course.chapters.map((chapter) => (
                    <option key={chapter.chapter_uuid} value={`${course.course_uuid}|${chapter.chapter_uuid}`}>
                      {course.name} / {chapter.name}
                    </option>
                  ))}
                </optgroup>
              ))}
            </select>
            <input
              aria-label={t('imagepit.study.theme')}
              placeholder={t('imagepit.study.theme')}
              maxLength={200}
              className={INPUT}
              value={row.theme}
              onChange={(event) => change(row.key, { theme: event.target.value })}
            />
            <Button icon={<ListChecks size={14} />} disabled={!row.chapter} onClick={() => setChoosing(row)}>
              {row.sections.length ? t('imagepit.study.sectionCount', { count: row.sections.length }) : t('imagepit.study.wholeChapter')}
            </Button>
            <Button
              variant="danger-ghost"
              size="icon"
              aria-label={t('imagepit.study.removeEntry')}
              onClick={() => setRows(rows.filter((item) => item.key !== row.key))}
            >
              <Trash size={14} />
            </Button>
          </li>
        ))}
      </ul>
      {choosing && (
        <SectionDialog
          groupId={group.id}
          pathUuid={pathUuid}
          row={choosing}
          onClose={() => setChoosing(null)}
          onChoose={(sections) => {
            change(choosing.key, { sections })
            setChoosing(null)
          }}
        />
      )}
    </SectionCard>
  )
}

function SectionDialog({ groupId, pathUuid, row, onClose, onChoose }: {
  groupId: number
  pathUuid: string
  row: Row
  onClose: () => void
  onChoose: (_sections: SectionChoice[]) => void
}) {
  const { t } = useTranslation()
  const { token } = useUG()
  const chapterUuid = row.chapter.split('|')[1]
  const [chosen, setChosen] = useState(() => new Set(row.sections.map(sectionKey)))
  const { data, isError } = useQuery({
    queryKey: studyKeys.sections(groupId, chapterUuid),
    queryFn: () => listStudySections(groupId, pathUuid, chapterUuid, token),
  })
  // Headings edited since the last save stay listed, so they can be unticked.
  const listed = new Set(data?.map(sectionKey))
  const choices: SectionChoice[] = [...(data ?? []), ...row.sections.filter((item) => !listed.has(sectionKey(item)))]
  const toggle = (key: string) =>
    setChosen((current) => {
      const next = new Set(current)
      if (!next.delete(key)) next.add(key)
      return next
    })

  return (
    <Modal
      isDialogOpen
      onOpenChange={(open) => !open && onClose()}
      size="md"
      icon={<ListChecks size={16} />}
      dialogTitle={t('imagepit.study.chooseSections')}
      dialogDescription={t('imagepit.study.chooseSectionsHint')}
      dialogContent={
        data || isError ? (
          <div className="flex flex-col gap-1">
            {isError && <p className="text-sm text-rose-600">{t('imagepit.study.loadError')}</p>}
            {choices.map((item, index) => {
              const key = sectionKey(item)
              return (
                <React.Fragment key={key}>
                  {item.title && item.activity_uuid !== choices[index - 1]?.activity_uuid && (
                    <p className="mt-2 text-xs font-semibold text-neutral-500 first:mt-0" dir="auto">{item.activity_name}</p>
                  )}
                  <label className="flex items-center gap-2 rounded-lg px-2 py-1.5 text-sm text-neutral-800 hover:bg-neutral-50">
                    <input type="checkbox" checked={chosen.has(key)} onChange={() => toggle(key)} />
                    <span dir="auto">{item.title || item.activity_name}</span>
                  </label>
                </React.Fragment>
              )
            })}
          </div>
        ) : (
          <Skeleton className="h-40" />
        )
      }
      footer={
        <div className="flex justify-end gap-2">
          <Button onClick={() => onChoose([])}>{t('imagepit.study.useWholeChapter')}</Button>
          <Button
            variant="primary"
            disabled={!data}
            onClick={() => onChoose(choices.filter((item) => chosen.has(sectionKey(item))))}
          >
            {t('imagepit.study.choose')}
          </Button>
        </div>
      }
    />
  )
}

function SaveBar({ ready, draft, onSave, onSaved }: {
  ready: boolean
  draft: Draft
  onSave: () => Promise<unknown>
  onSaved: () => void
}) {
  const { t } = useTranslation()
  const describe = useStudyErrors()
  const [saving, setSaving] = useState(false)
  const [problem, setProblem] = useState('')
  const save = async () => {
    if (draft.rows.some((row) => !row.date || !row.chapter)) {
      setProblem(t('imagepit.study.incomplete'))
      return
    }
    setSaving(true)
    setProblem('')
    try {
      await onSave()
      toast.success(t('imagepit.study.saved'))
      onSaved()
    } catch (error) {
      setProblem(describe(error))
    } finally {
      setSaving(false)
    }
  }
  return (
    <Panel padded className="sticky bottom-4 z-10 flex flex-wrap items-center justify-end gap-3">
      <p className="flex min-w-0 flex-1 basis-60 items-start gap-2 text-sm text-neutral-600">
        <Info size={16} className="mt-0.5 shrink-0 text-sky-600" />
        {t('imagepit.study.everyone')}
      </p>
      <Button variant="primary" loading={saving} disabled={!ready} onClick={save}>{t('common.save')}</Button>
      {problem && <p role="alert" className="w-full text-sm font-medium text-rose-600">{problem}</p>}
    </Panel>
  )
}
