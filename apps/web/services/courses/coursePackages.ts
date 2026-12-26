import { getAPIUrl } from '@services/config/config'
import { RequestBodyWithAuthHeader, secureFetch } from '@services/utils/ts/requests'

type Category = 'annual' | 'newhire'
type Classification = { category: Category | null; year: number | null }

export type PackageCourse = Classification & {
  course_uuid: string
  name: string
  published: boolean
}

export type PackageVersion = Classification & {
  version: string
  course_uuid: string
  course_name: string
  created_at: number
  origin: string
  size: number
  sha256: string
  status: string
  reason: string | null
  ready_at: number
  operation_id: string | null
}

type Selection = { version: string; sha256: string; draft_name: string }
export type PackageCommand =
  | { action: 'settings'; enabled: boolean }
  | { action: 'classify'; course_uuid: string; category: Category; year: number | null }
  | { action: 'save'; course_uuid: string }
  | { action: 'retry'; target_operation_id: string }
  | ({ action: 'check' } & Selection)
  | ({ action: 'restore'; check_id: string; operation_id: string } & Selection)

export type PackageOperation = {
  operation_id: string
  kind: PackageCommand['action']
  version: string | null
  status: string
  reason: string | null
  created_at: number
  updated_at: number
  expires_at: number | null
  draft_name: string | null
  course_uuid: string | null
  summary: {
    enabled?: boolean
    generation?: number
    category?: Category
    year?: number | null
    version?: string
    counts?: Record<string, number>
    review?: string[]
    review_items?: { setting: string; chapter?: number; activity?: number }[]
    excluded?: string[]
    published?: boolean
    public?: boolean
    operation_id?: string
    restore_operation_id?: string
  } | null
}

export type PackageCatalog = {
  settings: { enabled: boolean; scope: 'published'; generation: number; destination_ready: boolean; destination_assigned?: boolean; needs_approval?: boolean }
  courses: PackageCourse[]
  versions: PackageVersion[]
  next_before: number | null
  operations: PackageOperation[]
}

// The dashboard also admits maintainers. Packages require an actual Admin membership.
export function isPackageAdmin(sessionData: unknown, orgId: number | undefined): boolean {
  const roles = (sessionData as { roles?: unknown } | null)?.roles
  return !!orgId && Number.isSafeInteger(orgId) && orgId > 0 && Array.isArray(roles)
    && roles.some(entry => entry?.org?.id === orgId && entry?.role?.id === 1)
}

export function packageAdminScope(status: string | undefined, session: unknown, orgSlug: string | undefined,
  routeSlug: string, orgId: number | undefined, actorId: unknown) {
  if (status !== 'authenticated' || orgSlug !== routeSlug || !actorId ||
    (typeof actorId !== 'number' && typeof actorId !== 'string') || !isPackageAdmin(session, orgId)) return null
  return JSON.stringify([routeSlug, orgId, actorId])
}

export class PackageRequestError extends Error {
  readonly status: number
  readonly code: string

  constructor(status: number, code: string) {
    super(code)
    this.status = status
    this.code = code
  }
}

const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
const messages = new Set([
  'admin_required', 'not_found', 'operation_conflict', 'invalid_year', 'version_changed',
  'destination_changed', 'check_required', 'not_retryable', 'snapshot_unavailable',
  'autosave_disabled', 'classification_required',
])

export function coursePackageClient(orgId: number, token: string | undefined, actorId: number | string) {
  if (!Number.isSafeInteger(orgId) || orgId < 1 || !actorId) throw new PackageRequestError(403, 'admin_required')
  const base = getAPIUrl() + 'course-packages/' + orgId
  const key = 'course-packages:' + orgId + ':' + actorId
  let pending: string | null = null
  let submitting = false

  // No token, name or course content goes into storage. Storage may be disabled.
  function remember(id: string | null) {
    pending = id
    try {
      if (id) sessionStorage.setItem(key, id)
      else sessionStorage.removeItem(key)
    } catch { /* Keep the in-memory ID for this session. */ }
  }

  async function request<T>(path: string, data?: PackageCommand & { operation_id: string }): Promise<T> {
    try {
      const options = RequestBodyWithAuthHeader(data ? 'POST' : 'GET', data ?? null, null, token)
      const response = await secureFetch(base + path, { ...options, redirect: 'error' })
      if (response.ok) return await response.json()
      const code = (await response.json().catch(() => null))?.detail
      throw new PackageRequestError(response.status, messages.has(code) ? code : 'request_failed')
    } catch (error) {
      if (error instanceof PackageRequestError) throw error
      throw new PackageRequestError(0, 'network')
    }
  }

  async function operation(id: string) {
    if (!uuid.test(id)) throw new PackageRequestError(422, 'invalid_operation')
    const result = await request<PackageOperation>('/operations/' + id)
    if (result.operation_id !== id) throw new PackageRequestError(409, 'operation_conflict')
    return result
  }

  async function resume() {
    let id = pending
    try { id = sessionStorage.getItem(key) ?? id } catch { /* Storage disabled. */ }
    if (!id || !uuid.test(id)) return null
    try {
      const result = await operation(id)
      remember(null)
      return result
    } catch (error) {
      if (error instanceof PackageRequestError && [401, 403, 404].includes(error.status)) {
        remember(null)
        if (error.status === 404) return null
      }
      throw error
    }
  }

  async function submit(command: PackageCommand) {
    if (submitting) throw new PackageRequestError(409, 'operation_pending')
    submitting = true
    try {
      if (command.action === 'classify' && (command.category === 'newhire'
        ? !Number.isInteger(command.year) || Number(command.year) < 1900 || Number(command.year) > 9999
        : command.year !== null)) throw new PackageRequestError(422, 'invalid_year')
      const id = command.action === 'restore' ? command.operation_id : crypto.randomUUID()
      if (!uuid.test(id)) throw new PackageRequestError(422, 'invalid_operation')
      // Resolve a previous uncertain submission before accepting a new request.
      if (pending) {
        const prior = await resume()
        if (prior?.operation_id === id) return prior
        if (prior) throw new PackageRequestError(409, 'operation_conflict')
      }
      remember(id)
      try {
        const result = await request<PackageOperation>('', { ...command, operation_id: id })
        if (result.operation_id !== id) throw new PackageRequestError(409, 'operation_conflict')
        remember(null)
        return result
      } catch (error) {
        if (error instanceof PackageRequestError && error.status >= 400 && error.status < 500) {
          remember(null)
        } else {
          // POST may have committed. Never replay it automatically.
          const recovered = await resume()
          if (recovered) return recovered
        }
        throw error
      }
    } finally {
      submitting = false
    }
  }

  async function list(before?: number) {
    if (before !== undefined && (!Number.isSafeInteger(before) || before < 1)) {
      throw new PackageRequestError(422, 'invalid_cursor')
    }
    return request<PackageCatalog>(before === undefined ? '' : '?before=' + before)
  }

  return { list, operation, submit, resume }
}
