/** Helpers for the short-lived Docker stack created by run-local-runtime.sh. */
import { execFileSync } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { lstatSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import type { BrowserContext } from '@playwright/test'
import { ADMIN_EMAIL, ADMIN_PASSWORD, API_URL, BASE_URL, makeStudent } from '../../core/instance'

type Runtime = { run: string; id: string; grader: string; port: number }
type Course = { org: { id: number }; courseId: number }
const invalid = 'Not the isolated code-blanks runtime'

function docker(...args: string[]): string {
  return execFileSync('docker', args, { encoding: 'utf8', timeout: 15_000, stdio: ['ignore', 'pipe', 'pipe'] }).trimEnd()
}

// Never trust an operator-supplied load target, including one matching E2E_BASE_URL.
export function verifyTarget(runtime: Runtime, origin: string, api: string, inspect: typeof docker) {
  const { run, id, grader, port } = runtime
  if (typeof run !== 'string' || !/^[a-f0-9]{32}$/.test(run) || typeof id !== 'string' ||
      !/^[a-f0-9]{64}$/.test(id) || typeof grader !== 'string' || !/^[a-f0-9]{64}$/.test(grader) ||
      !Number.isInteger(port) || port < 1024 || port > 65535 ||
      origin !== `http://localhost:${port}` || api !== `${origin}/api/v1`) throw new Error(invalid)
  const prefix = `lh-local-runtime-${run}`
  // Read just the identity and port. The full inspect result includes credentials.
  const identity = inspect('inspect', '--type=container', '--format',
    '{{.Id}} {{.Name}} {{.State.Running}} {{index .Config.Labels "imagepit.blanks.run"}}', id)
  if (identity !== `${id} /${prefix}-app true ${run}` ||
      inspect('port', id, '80/tcp') !== `127.0.0.1:${port}`) throw new Error(invalid)
  const service = inspect('inspect', '--type=container', '--format',
    '{{.Id}} {{.Name}} {{.State.Running}} {{index .Config.Labels "imagepit.blanks.run"}}', grader)
  if (service !== `${grader} /${prefix}-grader true ${run}`) throw new Error(invalid)
  return prefix
}

function runtime() {
  const file = process.env.E2E_CODE_BLANKS_RUNTIME
  if (!file || process.env.E2E_CODE_BLANKS_LIVE !== '1') throw new Error(invalid)
  for (const path of [file, dirname(file)]) {
    const st = lstatSync(path)
    if ((path === file ? !st.isFile() : !st.isDirectory()) || st.uid !== process.getuid?.() || st.mode & 0o077)
      throw new Error(invalid)
  }
  if (process.env.DOCKER_HOST || !docker('context', 'inspect', '--format', '{{.Endpoints.docker.Host}}').startsWith('unix:///'))
    throw new Error(invalid)
  const record: Runtime = JSON.parse(readFileSync(file, 'utf8'))
  const prefix = verifyTarget(record, BASE_URL, API_URL, docker)
  return { ...record, prefix, directory: dirname(file) }
}

export function isolatedFetch(origin: string, send: typeof fetch) {
  return (async (input: Parameters<typeof fetch>[0], options?: RequestInit) => {
    const url = new URL(input instanceof Request ? input.url : String(input))
    if (url.origin !== origin || url.username || url.password) throw new Error(invalid)
    return send(input, { ...options, redirect: 'error' })
  }) as typeof fetch
}

let guarded = false
export function assertIsolatedRuntime() {
  runtime()
  if (!guarded) {
    globalThis.fetch = isolatedFetch(BASE_URL, globalThis.fetch)
    guarded = true
  }
}

export async function loginContext(context: BrowserContext, email: string, password: string) {
  assertIsolatedRuntime()
  // APIRequestContext bypasses browser routes. Use the verified login URL
  // and never forward credentials to a redirect target.
  const response = await context.request.post(`${BASE_URL}/api/auth/login`, {
    headers: { origin: BASE_URL }, form: { username: email, password },
    maxRedirects: 0, timeout: 20_000,
  })
  try {
    if (!response.ok() || !(await context.cookies(BASE_URL)).some(cookie => cookie.name === 'LH_session'))
      throw new Error(`Test login failed (HTTP ${response.status()})`)
  } finally {
    await response.dispose()
  }
}

export default async function setupIsolatedGrading() {
  assertIsolatedRuntime()
  const { chromium } = await import('@playwright/test')
  const { login, getOrg, createStudent } = await import('../../core/client')
  const { ADMIN_STATE, STUDENT_STATE, writeSharedStudent } = await import('../../core/sharedAuth')
  const admin = await login(ADMIN_EMAIL, ADMIN_PASSWORD)
  const student = makeStudent('shared')
  const id = await createStudent(admin, (await getOrg()).id, student)
  writeSharedStudent({ ...student, id })
  const browser = await chromium.launch()
  try {
    for (const [email, password, path] of [
      [ADMIN_EMAIL, ADMIN_PASSWORD, ADMIN_STATE],
      [student.email, student.password, STUDENT_STATE],
    ]) {
      const context = await browser.newContext({ serviceWorkers: 'block' })
      await loginContext(context, email, password)
      await context.storageState({ path })
      await context.close()
    }
  } finally {
    await browser.close()
  }
}

export async function guardContext(context: BrowserContext) {
  await context.route('**/*', async route => {
    const request = route.request()
    if (new URL(request.url()).origin !== BASE_URL) return route.abort('blockedbyclient')
    // A notification stream never finishes. Do not buffer it in route.fetch.
    if (request.headers().accept === 'text/event-stream') return route.abort('blockedbyclient')
    // Playwright does not call a route handler again for a redirected request.
    try {
      const response = await route.fetch({ maxRedirects: 0, timeout: 120_000 })
      try {
        const location = response.headers().location
        if (location && new URL(location, request.url()).origin !== BASE_URL)
          return await route.abort('blockedbyclient')
        await route.fulfill({ response })
      } finally {
        await response.dispose()
      }
    } catch {
      // A disposed context may include request headers in the Playwright error.
      await route.abort('failed').catch(() => {})
    }
  })
  await context.routeWebSocket('**/*', socket => {
    if (new URL(socket.url()).origin === BASE_URL.replace(/^http:/, 'ws:')) socket.connectToServer()
    else void socket.close()
  })
}

export function allowCourses(courses: Course[]) {
  const { directory } = runtime()
  const root = join(directory, 'secret')
  const allowed_courses = courses.map(({ org, courseId }) => {
    if (![org.id, courseId].every(n => Number.isSafeInteger(n) && n > 0)) throw new Error(invalid)
    return { org_id: org.id, course_id: courseId }
  })
  const server_sha256 = readFileSync(join(directory, 'server.sha256'), 'utf8').trim()
  if (!/^[a-f0-9]{64}$/.test(server_sha256)) throw new Error('Missing test server fingerprint')
  // The test certificate set is immutable. Rename just the complete settings
  // file, as Docker Desktop can cache a replaced bind-mounted symlink.
  const temp = join(root, 'test', randomUUID())
  writeFileSync(temp, JSON.stringify({
    enabled: true, server_url: 'https://judge0-e2e.invalid:9444', server_sha256, allowed_courses,
  }), { mode: 0o600 })
  renameSync(temp, join(root, 'test', 'settings.json'))
}

export function setGradingConnected(connected: boolean) {
  const { grader, prefix } = runtime()
  docker('network', connected ? 'connect' : 'disconnect', prefix + '-grading', grader)
}

export function gradingConnections() {
  const { id } = runtime()
  const value = docker('exec', id, 'cat', '/tmp/connections')
  if (!/^\d+$/.test(value)) throw new Error('Missing grading connection counter')
  return Number(value)
}

export function dbAcquisitions(run: string) {
  if (!/^code-blanks-[a-z0-9-]+$/.test(run)) throw new Error(invalid)
  const { id } = runtime()
  // Only extract this trial's timings, never application logs or request data.
  const samples = docker('exec', id, 'grep', '-oE',
    `db_acquire run=${run} route=[^ ]+ result=[a-z_]+ ms=[0-9.]+ checked_out=[0-9]+`,
    '/root/.pm2/logs/learnhouse-api-error.log').split('\n')
  return samples.map(line => {
    const match = line.match(/result=(\w+) ms=([\d.]+) checked_out=(\d+)$/)
    if (!match) throw new Error('DB acquisition metric missing')
    return { result: match[1], ms: Number(match[2]), checkedOut: Number(match[3]) }
  })
}

export function dbQuery(sql: string) {
  const { prefix } = runtime()
  if (!/^\s*select\b/i.test(sql) || /[;\\]/.test(sql)) throw new Error('Expected a single SELECT')
  return docker('exec', '-e', 'PGOPTIONS=-c default_transaction_read_only=on', prefix + '-db',
    'psql', '-XAtq', '-F', '\t', '-v', 'ON_ERROR_STOP=1', '-U', 'learnhouse', '-d', 'learnhouse', '-c', sql)
}

// Prepare synthetic members only inside the verified, disposable stack. Public
// signup is rate-limited to ten per hour, and is not part of the grading trial.
export function seedLearners(orgId: number, students: { username: string; email: string; password: string }[]): number[] {
  const { id } = runtime()
  if (!Number.isSafeInteger(orgId) || orgId < 1 || students.length < 1 || students.length > 20)
    throw new Error(invalid)
  const seed = `
import asyncio, json, sys
from datetime import datetime
from uuid import uuid4
from src.core.events.database import _async_session_factory
from src.db.users import User
from src.db.user_organizations import UserOrganization
from src.security.security import security_hash_password

async def seed():
    org_id, students = json.load(sys.stdin)
    now = datetime.now().isoformat()
    ids = []
    async with _async_session_factory() as session, session.begin():
        for student in students:
            user = User(username=student["username"], email=student["email"], first_name="Test", last_name="Learner",
                        password=security_hash_password(student["password"]), user_uuid="user_" + str(uuid4()),
                        creation_date=now, update_date=now, signup_method="email", email_verified=True)
            session.add(user)
            await session.flush()
            session.add(UserOrganization(user_id=user.id, org_id=org_id, role_id=4, creation_date=now, update_date=now))
            ids.append(user.id)
    print(json.dumps(ids))
asyncio.run(seed())`
  const output = execFileSync('docker', ['exec', '-i', '-w', '/app/api', id, '.venv/bin/python', '-c', seed], {
    input: JSON.stringify([orgId, students]), stdio: ['pipe', 'pipe', 'ignore'], encoding: 'utf8', timeout: 60_000,
  })
  const ids = JSON.parse(output.trim().split('\n').at(-1)!)
  if (!Array.isArray(ids) || ids.length !== students.length || ids.some(n => !Number.isSafeInteger(n) || n <= 0))
    throw new Error('Unexpected test roster')
  return ids
}
