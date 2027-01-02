'use client'

import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ListChecks } from '@phosphor-icons/react'
import { Button, Modal, Skeleton } from '@/design'
import { chapterLabel } from '@components/Pages/Activity/imagepitCourseOutline'
import { Checkbox } from '@components/ui/checkbox'
import { useCourseMeta } from '@/hooks/queries/useCourses'
import type { PathCourseCard } from '@services/paths/paths'

type Chapter = {
  chapter_uuid: string
  name: string
  drip_rule?: { require_previous?: boolean; require_chapters?: string[] } | null
}

type Props = {
  course: PathCourseCard
  selection: string[] | null
  saving: boolean
  onSave: (_selection: string[] | null) => Promise<boolean>
}

export default function ImagepitPathChapters({ course, selection, saving, onSave }: Props) {
  const { t } = useTranslation()
  const { data, isError, refetch } = useCourseMeta(course.course_uuid.replace(/^course_/, ''))
  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState<string[] | null>(null)
  const chapters: Chapter[] = data?.chapters ?? []
  const ids = chapters.map((ch) => ch.chapter_uuid)
  const total = ids.length
  const blocked = chapters.some((ch) => ch.drip_rule?.require_previous || ch.drip_rule?.require_chapters?.length)
  const summary = (value: string[] | null) => value === null
    ? t('imagepit.path_chapters.all', { total })
    : t('imagepit.path_chapters.selected', { total, used: ids.filter((id) => value.includes(id)).length })

  if (isError) {
    return <Button size="sm" variant="danger-ghost" onClick={() => refetch()}>
      {t('imagepit.path_chapters.retry')}
    </Button>
  }
  if (!data) return <Skeleton className="mt-1 h-5 w-24 max-w-full" />

  return (
    <>
      <Button
        variant="ghost"
        size="sm"
        className="-ms-2.5 max-w-full flex-wrap h-auto py-1 justify-start"
        disabled={saving || (!total && selection === null)}
        onClick={() => {
          setDraft(selection === null ? null : ids.filter((id) => selection.includes(id)))
          setOpen(true)
        }}
      >
        <span className="text-neutral-600">{summary(selection)}</span>
        <span className="text-sky-700">{t('imagepit.path_chapters.choose')}</span>
      </Button>
      <Modal
        size="md"
        icon={<ListChecks size={20} />}
        isDialogOpen={open}
        onOpenChange={setOpen}
        preventClose={saving}
        dialogTitle={t('imagepit.path_chapters.title')}
        dialogDescription={course.name}
        dialogContent={
          <div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-sm font-semibold" aria-live="polite">{summary(draft)}</span>
              <Button size="sm" disabled={saving} onClick={() => setDraft(null)}>
                {t('imagepit.path_chapters.select_all')}
              </Button>
            </div>
            <p className="mt-1 mb-3 text-xs leading-5 text-neutral-500">
              {t(blocked ? 'imagepit.path_chapters.blocked' : 'imagepit.path_chapters.hint')}
            </p>
            <div className="divide-y divide-neutral-100">
              {chapters.map(({ chapter_uuid: id, name }, index) => {
                const label = chapterLabel(name, index + 1)
                return (
                  <label key={id} className="flex cursor-pointer items-center gap-3 rounded-lg px-2 py-3 text-sm hover:bg-neutral-50">
                    <Checkbox
                      checked={draft === null || draft.includes(id)}
                      disabled={saving || blocked}
                      onCheckedChange={(checked) => setDraft(
                        ids.filter((uuid) => uuid === id ? checked === true : draft === null || draft.includes(uuid))
                      )}
                    />
                    <span className="tabular-nums text-neutral-400">{label.number}</span>
                    <span className="break-words min-w-0">{label.title}</span>
                  </label>
                )
              })}
            </div>
            {draft?.length === 0 && <p role="alert" className="text-sm text-rose-700">{t('imagepit.path_chapters.empty')}</p>}
          </div>
        }
        footer={
          <div className="flex justify-end gap-2">
            <Button disabled={saving} onClick={() => setOpen(false)}>
              {t('common.cancel')}
            </Button>
            <Button
              variant="primary"
              loading={saving}
              disabled={draft?.length === 0}
              onClick={async () => { if (await onSave(draft)) setOpen(false) }}
            >
              {t('common.save')}
            </Button>
          </div>
        }
      />
    </>
  )
}
