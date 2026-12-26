'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import Link from 'next/link'
import { Archive, ArrowLeft, WarningCircle } from '@phosphor-icons/react'
import { useTranslation } from 'react-i18next'
import {
  Button, DashPage, DashPageHeader, EmptyState, INPUT, Panel, Skeleton, StatusPill,
  SubTabPanel, SubTabs, Toolbar, buttonClass, type Status,
} from '@/design'
import { searchMatchesAny } from '@/lib/search/normalize'
import { getUriWithOrg } from '@services/config/config'
import {
  coursePackageClient, PackageRequestError, type PackageCatalog, type PackageCommand,
  type PackageCourse, type PackageOperation, type PackageVersion,
} from '@services/courses/coursePackages'

type Props = {
  orgId: number
  orgslug: string
  token: string | undefined
  actorId: number | string
  onClose: (_accessLost?: boolean) => void
}

type Tab = 'history' | 'settings' | 'operations'
type Notice = { key: string; error?: boolean }
type Selection = { version: PackageVersion; name: string; checkId?: string; checkGeneration?: number }
type CheckAttempt = { revision: number; version: string; name: string; generation: number }
type Translate = (_key: string, _values?: Record<string, string | number>) => string

const POLL_MS = 3000
const heading = 'text-lh-section-title font-semibold text-lh-fg'
const muted = 'text-lh-ui text-lh-fg-muted'
const labelClass = 'flex min-w-0 flex-col gap-1.5 text-lh-ui font-medium'
const active = (status: string) => status === 'queued' || status === 'running'
const nowInSeconds = () => Date.now() / 1000

const reasons: Record<string, string> = {
  classification_missing: 'classification',
  classification_required: 'classification',
  year_missing: 'classification',
  invalid_year: 'classification',
  destination_missing: 'destination',
  destination_changed: 'destination',
  permission_denied: 'destination',
  storage_full: 'destination',
  snapshot_unavailable: 'snapshot',
  unsupported_asset: 'unsupported',
  settings_changed: 'settingsChanged',
  autosave_disabled: 'autosaveDisabled',
  check_required: 'checkRequired',
  version_changed: 'checkRequired',
  transfer_failed: 'transfer',
  transfer_timeout: 'transfer',
  missing_file: 'transfer',
  archive_mismatch: 'archive',
  invalid_definition: 'archive',
  organization_mismatch: 'archive',
  scope_mismatch: 'archive',
  not_found: 'notFound',
  invalid_draft_name: 'invalidInput',
  not_retryable: 'failed',
  permission_revoked: 'access',
}

const reviewKeys = ['calendar', 'deadlines', 'groups', 'external_grading', 'auto_grading', 'ai_grading', 'notifications', 'sync', 'publication']
const excludedKeys = ['enrollments', 'progress', 'submissions', 'grades', 'credentials', 'permissions']
const countKeys = ['chapters', 'activities', 'tasks', 'assets', 'assignments', 'required', 'languages']

function statusInfo(status: string, save: boolean): [string, Status] {
  switch (status) {
    case 'preparing':
    case 'candidate': return ['candidate', 'warning']
    case 'queued':
    case 'running': return [save ? 'savePending' : 'pending', 'info']
    case 'completed': return [save ? 'saved' : 'completed', 'success']
    case 'verified': return ['verified', 'success']
    case 'expired': return ['expired', 'warning']
    case 'unsaved': return ['unsaved', 'warning']
    case 'failed': return ['failed', 'danger']
    default: return ['unknown', 'warning']
  }
}

function PackageStatus({ status, save = false, t }: { status: string; save?: boolean; t: Translate }) {
  const [key, tone] = statusInfo(status, save)
  return <StatusPill status={tone} dot>{t(`status.${key}`)}</StatusPill>
}

function OperationId({ id, t }: { id: string; t: Translate }) {
  return (
    <details className={muted}>
      <summary className="w-fit cursor-pointer">{t('operations.id')}</summary>
      <code className="mt-1 block select-all break-all">{id}</code>
    </details>
  )
}

function reasonKey(reason: string | null | undefined) {
  return `errors.${reason && Object.hasOwn(reasons, reason) ? reasons[reason] : 'failed'}`
}

function versionCategory(version: Pick<PackageVersion, 'category' | 'year'>, t: Translate) {
  const category = version.category === 'newhire' || version.category === 'annual' ? version.category : 'unclassified'
  return [t(`category.${category}`), version.year == null ? null : t('category.year', { year: version.year })]
    .filter(Boolean).join(' · ')
}

const localizedList = (items: string[], known: string[], namespace: string, t: Translate) =>
  items.filter((item) => known.includes(item)).map((item) => t(`${namespace}.${item}`))

function RestoreSummary({ operation, t }: { operation: PackageOperation; t: Translate }) {
  const summary = operation.summary
  const counts = summary?.counts ?? {}
  const details = (summary?.review_items ?? []).filter(({ setting }) => reviewKeys.includes(setting))
  const review = details.length ? details.map(({ setting, chapter, activity }) => {
    const label = t(`review.${setting}`)
    if (!chapter) return label
    return activity ? t('review.activity', { chapter, activity, label }) : t('review.chapter', { chapter, label })
  }) : localizedList(summary?.review ?? [], reviewKeys, 'review', t)
  const excluded = localizedList(
    Array.from(new Set([...(summary?.excluded ?? []), 'enrollments', 'grades'])), excludedKeys, 'excluded', t
  )
  return (
    <div className="space-y-4 text-lh-body">
      <p className="font-medium">{t('restore.verified')}</p>
      {typeof summary?.published === 'boolean' && (
        <dl>
          <dt className={muted}>{t('restore.original')}</dt>
          <dd>
            {t(summary.published ? 'restore.published' : 'restore.draft')}
            {typeof summary.public === 'boolean' && ` · ${t(summary.public ? 'restore.public' : 'restore.private')}`}
          </dd>
        </dl>
      )}
      <div>
        <h3 className="mb-2 font-medium">{t('restore.counts')}</h3>
        <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          {countKeys.filter((key) => typeof counts[key] === 'number').map((key) => (
            <div key={key} className="min-w-0 rounded-lh-control bg-lh-surface-muted p-2">
              <dt className={muted}>{t(`counts.${key}`)}</dt>
              <dd className="font-semibold tabular-nums">{counts[key]}</dd>
            </div>
          ))}
        </dl>
      </div>
      {review.length > 0 && (
        <div>
          <h3 className="font-medium">{t('restore.review')}</h3>
          <ul className="list-disc ps-5 text-lh-fg-secondary">{review.map((item) => <li key={item}>{item}</li>)}</ul>
        </div>
      )}
      <div>
        <h3 className="font-medium">{t('restore.excluded')}</h3>
        <ul className="list-disc ps-5 text-lh-fg-secondary">{excluded.map((item) => <li key={item}>{item}</li>)}</ul>
      </div>
    </div>
  )
}

function CourseSettings({ courses, busy, blocked, t, submit }: {
  courses: PackageCourse[]
  busy: PackageCommand['action'] | null
  blocked: boolean
  t: Translate
  submit: (_command: PackageCommand) => void
}) {
  const [courseId, setCourseId] = useState('')
  const course = courses.find((item) => item.course_uuid === courseId)
  return (
    <Panel padded className="space-y-4">
      <div>
        <h2 className={heading}>{t('settings.classificationTitle')}</h2>
        <p className={muted}>{t('settings.classificationDetail')}</p>
      </div>
      {courses.length === 0 ? <p className={muted}>{t('settings.noCourses')}</p> : (
        <label className={labelClass}>
          {t('settings.course')}
          <select className={`${INPUT} sm:max-w-md`} value={courseId} onChange={(event) => setCourseId(event.target.value)}>
            <option value="">{t('settings.chooseCourse')}</option>
            {courses.map((item) => <option key={item.course_uuid} value={item.course_uuid}>{item.name}</option>)}
          </select>
        </label>
      )}
      {course && <ClassificationForm
        key={`${course.course_uuid}:${course.category}:${course.year}`}
        course={course} busy={busy} blocked={blocked} t={t} submit={submit}
      />}
    </Panel>
  )
}

function ClassificationForm({ course, busy, blocked, t, submit }: {
  course: PackageCourse
  busy: PackageCommand['action'] | null
  blocked: boolean
  t: Translate
  submit: (_command: PackageCommand) => void
}) {
  const [category, setCategory] = useState(course.category === 'annual' || course.category === 'newhire' ? course.category : '')
  const [year, setYear] = useState(course.year == null ? '' : String(course.year))
  const validYear = /^\d{4}$/.test(year) && Number(year) >= 1900 && Number(year) <= 9999
  const classified = category === 'annual' || category === 'newhire'
  const missingYear = category === 'newhire' && !validYear
  const changed = category !== (course.category ?? '') ||
    (category === 'newhire' ? Number(year) : null) !== (course.year ?? null)
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <StatusPill>{versionCategory(course, t)}</StatusPill>
        <StatusPill>{t(course.published ? 'restore.published' : 'restore.draft')}</StatusPill>
      </div>
      <form className="space-y-3" onSubmit={(event) => {
        event.preventDefault()
        if (classified && !missingYear && changed && !blocked) {
          submit({ action: 'classify', course_uuid: course.course_uuid, category, year: category === 'newhire' ? Number(year) : null })
        }
      }}>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className={labelClass}>
            {t('settings.category')}
            <select className={INPUT} value={category} onChange={(event) => {
              const value = event.target.value
              setCategory(value === 'annual' || value === 'newhire' ? value : '')
            }}>
              <option value="">{t('settings.chooseCategory')}</option>
              <option value="annual">{t('category.annual')}</option>
              <option value="newhire">{t('category.newhire')}</option>
            </select>
          </label>
          {category === 'newhire' && (
            <label className={labelClass}>
              {t('settings.year')}
              <input className={INPUT} type="text" inputMode="numeric" maxLength={4} required value={year}
                aria-invalid={!!year && missingYear || undefined}
                onChange={(event) => setYear(event.target.value)} />
              {missingYear && <span className="text-lh-danger-ink">{t('settings.invalidYear')}</span>}
            </label>
          )}
        </div>
        <Button type="submit" loading={busy === 'classify'} disabled={blocked || !changed || !classified || missingYear}>
          {t('settings.saveClassification')}
        </Button>
      </form>
      <div className="space-y-2 border-t border-lh-border pt-4">
        <p className={muted}>{t('settings.saveDetail')}</p>
        {(!classified || changed || missingYear) && <p className={muted}>{t('settings.requiresClassification')}</p>}
        <Button variant="primary" loading={busy === 'save'} disabled={blocked || changed || !classified || missingYear}
          onClick={() => submit({ action: 'save', course_uuid: course.course_uuid })}>
          {t('settings.saveVersion')}
        </Button>
      </div>
    </div>
  )
}

function newestOperations(items: PackageOperation[]) {
  const operations = new Map<string, PackageOperation>()
  for (const item of items) {
    const previous = operations.get(item.operation_id)
    if (!previous || previous.updated_at <= item.updated_at) operations.set(item.operation_id, item)
  }
  return [...operations.values()].sort((a, b) => b.created_at - a.created_at)
}

export default function CoursePackages({ orgId, orgslug, token, actorId, onClose }: Props) {
  const { t: translate, i18n } = useTranslation()
  const t: Translate = (key, values) => translate(`imagepit.packages.${key}`, values ?? {})
  const client = useMemo(() => coursePackageClient(orgId, token, actorId), [orgId, token, actorId])
  const [tab, setTab] = useState<Tab>('history')
  const [catalog, setCatalog] = useState<PackageCatalog | null>(null)
  const [tracked, setTracked] = useState<PackageOperation[]>([])
  const [selection, setSelection] = useState<Selection | null>(null)
  const [accessLost, setAccessLost] = useState(false)
  const [loadFailed, setLoadFailed] = useState(false)
  const [notice, setNotice] = useState<Notice | null>(null)
  const [checkingRecovery, setCheckingRecovery] = useState(false)
  const [recoveryNeeded, setRecoveryNeeded] = useState(false)
  const [busy, setBusy] = useState<PackageCommand['action'] | null>(null)
  const [moreBusy, setMoreBusy] = useState(false)
  const [search, setSearch] = useState('')
  const [category, setCategory] = useState('')
  const [year, setYear] = useState('')
  const [now, setNow] = useState(nowInSeconds)

  const headingRef = useRef<HTMLSpanElement>(null)
  const restoreHeading = useRef<HTMLHeadingElement>(null)
  const selectButton = useRef<HTMLButtonElement | null>(null)
  const epoch = useRef(0)
  const revoked = useRef(false)
  const commandLock = useRef(false)
  const refreshing = useRef(false)
  const wantedPages = useRef(1)
  const older = useRef<{ cursor: number; pages: number; rows: PackageVersion[]; next: number | null } | null>(null)
  const revision = useRef(0)
  const recovery = useRef<CheckAttempt | null>(null)

  const owns = useCallback((id: number) => epoch.current === id && !revoked.current, [])

  const handleError = useCallback((error: unknown, id: number) => {
    if (!owns(id)) return
    if (error instanceof PackageRequestError && (error.status === 401 || error.status === 403)) {
      revoked.current = true
      recovery.current = null
      selectButton.current = null
      older.current = null
      setCatalog(null)
      setTracked([])
      setSelection(null)
      setNotice(null)
      setSearch('')
      setCategory('')
      setYear('')
      setAccessLost(true)
    }
  }, [owns])

  const refresh = useCallback(async (id: number, poll = false) => {
    if (!owns(id) || refreshing.current) return
    refreshing.current = true
    try {
      const first = await client.list()
      if (!owns(id)) return
      const versions = [...first.versions]
      let before = first.next_before
      // Reuse settled pages while the first page still ends at the same cursor.
      // Read the requested depth after each await to honor clicks during polling.
      let page = 1
      const cached = older.current
      if (poll && cached && cached.cursor === before && cached.rows.every(row => row.status === 'completed')) {
        versions.push(...cached.rows)
        before = cached.next
        page = cached.pages
      }
      for (; page < wantedPages.current && before != null; page++) {
        const next = await client.list(before)
        if (!owns(id)) return
        versions.push(...next.versions)
        before = next.next_before
      }
      older.current = first.next_before == null ? null : {
        cursor: first.next_before, pages: page, rows: versions.slice(first.versions.length), next: before,
      }
      setCatalog({ ...first, versions, next_before: before })
      setNow(nowInSeconds())
      setLoadFailed(false)
    } catch (error) {
      handleError(error, id)
      if (owns(id)) setLoadFailed(true)
    } finally {
      if (owns(id)) {
        refreshing.current = false
        setMoreBusy(false)
      }
    }
  }, [client, handleError, owns])

  const showTab = useCallback((next: Tab) => {
    setTab(next)
    window.requestAnimationFrame(() => document.getElementById(`course-packages-tab-${next}`)?.focus())
  }, [])

  const record = useCallback((result: PackageOperation, attempt?: CheckAttempt | null) => {
    if (result.kind === 'restore' || result.kind === 'check') {
      setTracked((items) => newestOperations([...items, result]).slice(0, 30))
    }
    if (result.kind === 'check' && attempt && revision.current === attempt.revision &&
        attempt.version === result.version && attempt.name === result.draft_name) {
      setSelection((current) => current && {
        ...current, checkId: result.operation_id, checkGeneration: attempt.generation,
      })
    }
    if (result.kind === 'restore') showTab('operations')
  }, [showTab])

  const resume = useCallback(async (id: number, requested = false) => {
    if (!owns(id) || commandLock.current) return
    commandLock.current = true
    setCheckingRecovery(true)
    try {
      const result = await client.resume()
      if (!owns(id)) return
      if (result) record(result, recovery.current)
      else if (requested) setNotice({ key: 'errors.resumeNone' })
      setRecoveryNeeded(false)
      recovery.current = null
      if (requested) void refresh(id)
    } catch (error) {
      handleError(error, id)
      if (owns(id)) setRecoveryNeeded(true)
    } finally {
      if (owns(id)) {
        commandLock.current = false
        setBusy(null)
        setCheckingRecovery(false)
      }
    }
  }, [client, handleError, owns, record, refresh])

  useEffect(() => {
    const id = ++epoch.current
    void refresh(id)
    void resume(id)
    const timer = window.setInterval(() => void refresh(id, true), POLL_MS)
    return () => {
      epoch.current = id + 1
      refreshing.current = false
      commandLock.current = false
      window.clearInterval(timer)
    }
  }, [refresh, resume])

  useEffect(() => { headingRef.current?.focus() }, [])

  const operations = newestOperations([...(catalog?.operations ?? []), ...tracked])
  const check = operations.find((operation) => operation.operation_id === selection?.checkId)
  const restorePending = operations.find((operation) => operation.kind === 'restore' && active(operation.status))
  const operationId = check && active(check.status) ? check.operation_id : restorePending?.operation_id
  useEffect(() => {
    if (!operationId || accessLost) return
    const id = epoch.current
    let stopped = false
    let polling = false
    const poll = async () => {
      if (polling || !owns(id)) return
      polling = true
      try {
        const result = await client.operation(operationId)
        if (!stopped && owns(id)) {
          setTracked((items) => newestOperations([...items, result]).slice(0, 30))
        }
      } catch (error) {
        if (!stopped) handleError(error, id)
      } finally {
        polling = false
      }
    }
    const timer = window.setInterval(() => void poll(), POLL_MS)
    return () => {
      stopped = true
      window.clearInterval(timer)
    }
  }, [accessLost, client, handleError, operationId, owns])

  const expires = check?.expires_at
  useEffect(() => {
    if (!expires) return
    const tick = () => setNow(nowInSeconds())
    tick()
    const timer = window.setTimeout(tick, Math.max(0, expires * 1000 - Date.now()) + 10)
    return () => window.clearTimeout(timer)
  }, [expires])

  const formatter = useMemo(() => new Intl.DateTimeFormat(i18n.resolvedLanguage ?? i18n.language, {
    dateStyle: 'medium', timeStyle: 'short',
  }), [i18n.language, i18n.resolvedLanguage])
  const date = (seconds: number) => formatter.format(seconds * 1000)

  const clearSelection = (returnFocus = false) => {
    revision.current++
    setSelection(null)
    if (returnFocus) selectButton.current?.focus()
    selectButton.current = null
  }

  const submit = async (command: PackageCommand) => {
    const id = epoch.current
    if (!owns(id) || commandLock.current || recoveryNeeded || loadFailed) return
    commandLock.current = true
    const attempt = command.action === 'check' && catalog ? {
      revision: revision.current, version: command.version, name: command.draft_name, generation: catalog.settings.generation,
    } : null
    setBusy(command.action)
    setNotice(null)
    try {
      const result = await client.submit(command)
      if (!owns(id)) return
      record(result, attempt)
      if (command.action === 'restore') {
        clearSelection()
        setNotice({ key: 'restore.queued' })
      } else if (command.action === 'save' || command.action === 'retry') {
        showTab('history')
        const key = command.action === 'save' ? 'settings.saveQueued' : 'settings.retryQueued'
        const reason = result.reason === 'destination_missing' && catalog?.settings.destination_assigned
          ? 'settings.applyDestination' : reasonKey(result.reason)
        setNotice(result.reason ? { key: reason, error: true } : { key })
      } else if (command.action === 'classify' || command.action === 'settings') {
        setNotice({ key: command.action === 'classify' ? 'settings.classificationSaved' : 'settings.settingsSaved' })
      }
      await refresh(id)
    } catch (error) {
      handleError(error, id)
      if (!owns(id)) return
      if (!(error instanceof PackageRequestError) || error.status <= 0 || error.status >= 500) {
        recovery.current = attempt
        setRecoveryNeeded(true)
        if (command.action === 'restore') clearSelection()
      } else {
        if (command.action === 'restore' && (error.code === 'check_required' || error.code === 'version_changed')) {
          setSelection((current) => current && { ...current, checkId: undefined })
        }
        setNotice({ key: error.status === 422 ? 'errors.invalidInput' : reasonKey(error.code), error: true })
      }
    } finally {
      if (owns(id)) {
        commandLock.current = false
        setBusy(null)
      }
    }
  }

  const versions = catalog?.versions ?? []
  const selectedVersion = versions.find((version) => version.version === selection?.version.version)
  const sameVersion = !!selectedVersion && selectedVersion.status === 'completed' && selectedVersion.sha256 === selection?.version.sha256
  const draftName = selection?.name.trim() ?? ''
  const validName = !!draftName && Array.from(draftName).length <= 150 &&
    !/^[/\\~]|:\/\/|[\p{Cc}\p{Cs}\p{Zl}\p{Zp}]/u.test(draftName)
  const expired = check?.status === 'verified' && (!expires || expires <= now)
  const settingsChanged = !!check && selection?.checkGeneration !== catalog?.settings.generation
  const ready = check?.status === 'verified' && !!check.summary?.restore_operation_id &&
    check.version === selectedVersion?.version && check.draft_name === draftName && !expired && !settingsChanged
  const blocked = !!busy || checkingRecovery || recoveryNeeded || loadFailed
  const categories = new Set(versions.map((version) => version.category ?? ''))
  const years = [...new Set(versions.flatMap((version) => version.year == null ? [] : [version.year]))].sort((a, b) => b - a)
  const displayed = versions.filter((version) =>
    (!category || version.category === category) && (!year || String(version.year) === year) &&
    (!search.trim() || searchMatchesAny([version.course_name, version.version], search))
  )
  const latestByCourse = new Map<string, string>()
  for (const version of versions) {
    if (version.status === 'completed' && !latestByCourse.has(version.course_uuid)) {
      latestByCourse.set(version.course_uuid, version.version)
    }
  }

  const more = () => {
    if (moreBusy || !catalog?.next_before) return
    wantedPages.current++
    setMoreBusy(true)
    void refresh(epoch.current)
  }

  const startRestore = (version: PackageVersion, button: HTMLButtonElement) => {
    revision.current++
    selectButton.current = button
    setNotice(null)
    setSelection({ version, name: version.course_name })
    window.requestAnimationFrame(() => restoreHeading.current?.focus())
  }

  const createDraft = () => {
    const expiration = nowInSeconds()
    if (!expires || expires <= expiration) {
      setNow(expiration)
      return
    }
    const operationId = check?.summary?.restore_operation_id
    if (!selection || !check || !operationId || !ready || !sameVersion || blocked) return
    void submit({
      action: 'restore', version: selection.version.version, sha256: selection.version.sha256,
      draft_name: draftName, check_id: check.operation_id, operation_id: operationId,
    })
  }

  return (
    <DashPage bottom="xl" className="w-full">
      <DashPageHeader
        atlas={false}
        breadcrumbs={[{ label: translate('courses.courses'), href: '/dash/courses' }]}
        title={<span ref={headingRef} tabIndex={-1}>{t('title')}</span>}
        subtitle={t('intro')}
        actions={<Button icon={<ArrowLeft size={16} className="rtl:rotate-180" />} onClick={() => onClose(accessLost)}>
          {t('back')}
        </Button>}
      />
      {accessLost ? (
        <Panel><EmptyState icon={<WarningCircle size={22} />} title={t('errors.access')} /></Panel>
      ) : (
        <>
          {loadFailed && (
            <Panel>
              <div role="alert">
                <EmptyState icon={<WarningCircle size={22} />} title={t('errors.load')}
                  action={<Button onClick={() => void refresh(epoch.current)}>{t('refresh')}</Button>} />
              </div>
            </Panel>
          )}
          {recoveryNeeded && (
            <Panel padded className="space-y-3">
              <p role="alert">{t('errors.recovery')}</p>
              <Button loading={checkingRecovery} onClick={() => {
                setNotice(null)
                void resume(epoch.current, true)
              }}>{t('errors.resume')}</Button>
            </Panel>
          )}
          {notice && <p role={notice.error ? 'alert' : 'status'} className={notice.error ? 'text-lh-danger-ink' : muted}>{t(notice.key)}</p>}
          {!catalog && !loadFailed && (
            <Panel padded className="space-y-3" role="status" aria-label={t('loading')}>
              <Skeleton className="h-4 w-40" />
              <Skeleton className="h-10 w-full" />
              <Skeleton className="h-10 w-full" />
            </Panel>
          )}
          {catalog && (
            <SubTabs<Tab> value={tab} onChange={setTab} idPrefix="course-packages" ariaLabel={t('title')}
              items={[
                { key: 'history', label: t('tabs.history') },
                { key: 'settings', label: t('tabs.settings') },
                { key: 'operations', label: t('tabs.operations') },
              ]}>
              <SubTabPanel tab="history" unmountWhenHidden>
                {selection && (
                  <Panel padded className="space-y-4">
                    <div>
                      <h2 ref={restoreHeading} tabIndex={-1} className={heading}>{t('restore.title')}</h2>
                      <p className={muted}>{t('restore.intro')}</p>
                      <p className="mt-2 break-words font-medium">{selection.version.course_name}</p>
                      <p className="break-all text-lh-ui text-lh-fg-muted">{t('history.version', { version: selection.version.version })}</p>
                    </div>
                    <form className="space-y-4" onSubmit={(event) => {
                      event.preventDefault()
                      if (!blocked && validName && sameVersion && !ready && !(check && active(check.status))) {
                        void submit({ action: 'check', version: selection.version.version, sha256: selection.version.sha256, draft_name: draftName })
                      }
                    }}>
                      <label className={labelClass}>
                        {t('restore.name')}
                        <input className={`${INPUT} sm:max-w-md`} value={selection.name} required
                          aria-invalid={!!selection.name && !validName || undefined}
                          disabled={busy === 'restore'}
                          onChange={(event) => {
                            revision.current++
                            setSelection({ version: selection.version, name: event.target.value })
                            setNotice(null)
                          }} />
                        {!!selection.name && !validName && <span className="text-lh-danger-ink">{t('restore.invalidName')}</span>}
                      </label>
                      {check && active(check.status) && <p role="status" className={muted}>{t('restore.checking')}</p>}
                      {check?.status === 'failed' && <p role="alert" className="text-lh-danger-ink">{t(reasonKey(check.reason))}</p>}
                      {expired && <p role="status" className="text-lh-warning-ink">{t('restore.expired')}</p>}
                      {(!sameVersion || settingsChanged) && <p role="alert" className="text-lh-danger-ink">{t('errors.checkRequired')}</p>}
                      {ready && sameVersion && check && (
                        <>
                          <RestoreSummary operation={check} t={t} />
                          {expires && <p className={muted}>{t('restore.expires', { date: date(expires) })}</p>}
                        </>
                      )}
                      <div className="flex flex-wrap gap-2">
                        <Button type="submit" variant={ready ? 'secondary' : 'primary'} loading={busy === 'check'}
                          disabled={blocked || !validName || !sameVersion || ready || !!check && active(check.status)}>
                          {t('restore.check')}
                        </Button>
                        <Button variant="ghost" onClick={() => { clearSelection(true); setNotice(null) }} disabled={busy === 'restore'}>
                          {t('restore.cancel')}
                        </Button>
                        {ready && sameVersion && check?.summary?.restore_operation_id && (
                          <Button variant="primary" loading={busy === 'restore'} disabled={blocked} onClick={createDraft}>
                            {t('restore.create')}
                          </Button>
                        )}
                      </div>
                    </form>
                  </Panel>
                )}
                {versions.length === 0 ? (
                  <Panel><EmptyState icon={<Archive size={22} />} title={t('history.noVersions')}
                    description={t('history.noVersionsDetail')} /></Panel>
                ) : (
                  <>
                    <Toolbar>
                      <input className={`${INPUT} min-w-0 xl:max-w-md`} type="search" aria-label={t('history.search')}
                        placeholder={t('history.search')} value={search} onChange={(event) => setSearch(event.target.value)} />
                      <div className="grid min-w-0 gap-2 sm:grid-cols-2">
                        <select className={INPUT} aria-label={t('settings.category')} value={category} onChange={(event) => setCategory(event.target.value)}>
                          <option value="">{t('history.allCategories')}</option>
                          {(['annual', 'newhire'] as const).filter((item) => categories.has(item)).map((item) =>
                            <option key={item} value={item}>{t(`category.${item}`)}</option>
                          )}
                        </select>
                        <select className={INPUT} aria-label={t('history.allYears')} value={year} onChange={(event) => setYear(event.target.value)}>
                          <option value="">{t('history.allYears')}</option>
                          {years.map((item) => <option key={item} value={item}>{t('category.year', { year: item })}</option>)}
                        </select>
                      </div>
                    </Toolbar>
                    {displayed.length === 0 ? (
                      <Panel><EmptyState icon={<Archive size={22} />} title={t('history.noMatches')}
                        description={t('history.noMatchesDetail')} action={<Button onClick={() => { setSearch(''); setCategory(''); setYear('') }}>
                          {t('history.clear')}
                        </Button>} /></Panel>
                    ) : (
                      <Panel as="ul" divided>
                        {displayed.map((version) => (
                          <li key={version.version} className="flex min-w-0 flex-wrap items-start justify-between gap-3 px-4 py-4 sm:px-5">
                            <div className="min-w-0 max-w-full space-y-1.5">
                              <h2 className="break-words text-lh-card-title font-semibold">{version.course_name}</h2>
                              <div className="flex flex-wrap items-center gap-2">
                                <PackageStatus t={t} status={version.status} save />
                                {version.status === 'completed' && <StatusPill>
                                  {t(latestByCourse.get(version.course_uuid) === version.version ? 'history.latestVersion' : 'history.previousVersion')}
                                </StatusPill>}
                                <span className={muted}>{versionCategory(version, t)}</span>
                              </div>
                              <dl className="flex flex-wrap gap-x-4 gap-y-1 text-lh-ui text-lh-fg-secondary">
                                <div className="flex flex-wrap gap-x-1.5">
                                  <dt className={muted}>{t('history.savedAt')}</dt><dd>{date(version.created_at)}</dd>
                                </div>
                                <div className="flex flex-wrap gap-x-1.5">
                                  <dt className={muted}>{t('history.origin')}</dt>
                                  <dd>{t(`origin.${['manual', 'publish', 'edit', 'collab', 'recovered'].includes(version.origin) ? version.origin : 'unknown'}`)}</dd>
                                </div>
                              </dl>
                              <p className="break-all text-lh-meta text-lh-fg-muted">{t('history.version', { version: version.version })}</p>
                              {version.operation_id && <OperationId id={version.operation_id} t={t} />}
                              {version.reason && <p className="text-lh-ui text-lh-warning-ink">{
                                version.reason === 'snapshot_unavailable' ? t('history.noSnapshot') :
                                  version.reason === 'destination_missing' && catalog.settings.destination_assigned
                                    ? t('settings.applyDestination') : t(reasonKey(version.reason))
                              }</p>}
                            </div>
                            {version.status === 'completed' && (
                              <Button size="sm" aria-pressed={selection?.version.version === version.version}
                                disabled={busy === 'restore'} onClick={(event) => startRestore(version, event.currentTarget)}>
                                {t('history.select')}
                              </Button>
                            )}
                            {(version.status === 'failed' || version.status === 'unsaved') && version.operation_id &&
                              version.reason !== 'snapshot_unavailable' && version.reason !== 'unsupported_asset' && (
                                <Button size="sm" disabled={blocked} onClick={() => {
                                  if (version.operation_id) void submit({ action: 'retry', target_operation_id: version.operation_id })
                                }}>{t('history.retrySave')}</Button>
                              )}
                          </li>
                        ))}
                      </Panel>
                    )}
                    {catalog.next_before != null && <Button loading={moreBusy} onClick={more}>{t('history.more')}</Button>}
                  </>
                )}
              </SubTabPanel>
              <SubTabPanel tab="settings" unmountWhenHidden>
                <Panel padded className="space-y-3">
                  <h2 className={heading}>{t('settings.title')}</h2>
                  <p className={muted}>{t('settings.description')}</p>
                  {!catalog.settings.destination_ready && <p className="text-lh-ui text-lh-warning-ink">
                    {t(catalog.settings.destination_assigned ? 'settings.applyDestination' : 'settings.destinationMissing')}
                  </p>}
                  {catalog.settings.needs_approval && <p className="text-lh-ui text-lh-warning-ink">{t('settings.approvalNeeded')}</p>}
                  <div className="flex flex-wrap items-center gap-3">
                    <StatusPill dot status={catalog.settings.enabled ? 'success' : 'neutral'}>
                      {t(catalog.settings.enabled ? 'settings.enabled' : 'settings.disabled')}
                    </StatusPill>
                    {(catalog.settings.needs_approval || (!catalog.settings.destination_ready && catalog.settings.destination_assigned)) && (
                      <Button disabled={blocked} loading={busy === 'settings'}
                        onClick={() => void submit({ action: 'settings', enabled: catalog.settings.enabled })}>
                        {t('settings.apply')}
                      </Button>
                    )}
                    <Button disabled={blocked} loading={busy === 'settings'}
                      onClick={() => void submit({ action: 'settings', enabled: !catalog.settings.enabled })}>
                      {t(catalog.settings.enabled ? 'settings.disable' : 'settings.enable')}
                    </Button>
                  </div>
                </Panel>
                <CourseSettings courses={catalog.courses} busy={busy} blocked={blocked} t={t} submit={submit} />
              </SubTabPanel>
              <SubTabPanel tab="operations" unmountWhenHidden>
                {operations.length === 0 ? (
                  <Panel><EmptyState icon={<Archive size={22} />} title={t('operations.empty')}
                    description={t('operations.emptyDetail')} /></Panel>
                ) : (
                  <Panel as="ul" divided aria-live="polite">
                    {operations.map((operation) => {
                      const expired = operation.status === 'verified' && (operation.expires_at ?? 0) <= now
                      const operationTitle = t(operation.kind === 'restore' ? 'operations.restore' : 'operations.check')
                      const canEdit = operation.kind === 'restore' && operation.status === 'completed' && operation.course_uuid
                      return (
                        <li key={operation.operation_id} className="space-y-2 px-4 py-4 sm:px-5">
                          <div className="flex flex-wrap items-center gap-2">
                            <h2 className="text-lh-card-title font-semibold">{operationTitle}</h2>
                            <PackageStatus t={t} status={expired ? 'expired' : operation.status} />
                          </div>
                          {operation.draft_name && <p className="break-words text-lh-body">{operation.draft_name}</p>}
                          {operation.version && <p className="break-all text-lh-meta text-lh-fg-muted">{t('history.version', { version: operation.version })}</p>}
                          <OperationId id={operation.operation_id} t={t} />
                          <p className={muted}>{t('operations.updatedAt')} {date(operation.updated_at)}</p>
                          {operation.reason && <p className="text-lh-ui text-lh-danger-ink">{t(reasonKey(operation.reason))}</p>}
                          {canEdit && <Link className={buttonClass('secondary', 'sm')} prefetch={false}
                            href={getUriWithOrg(orgslug, `/dash/courses/course/${encodeURIComponent(canEdit.replace(/^course_/, ''))}/content`)}>
                            {t('restore.openDraft')}
                          </Link>}
                        </li>
                      )
                    })}
                  </Panel>
                )}
              </SubTabPanel>
            </SubTabs>
          )}
        </>
      )}
    </DashPage>
  )
}
