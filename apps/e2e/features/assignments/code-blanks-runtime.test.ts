import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, mkdirSync, readFileSync, symlinkSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { test } from 'node:test'
import type { BrowserContext, Route, WebSocketRoute } from '@playwright/test'
import setupIsolatedGrading, { allowCourses, assertIsolatedRuntime, guardContext, isolatedFetch, loginContext, verifyTarget } from './code-blanks-runtime'

const identity = { run: 'a'.repeat(32), id: 'b'.repeat(64), grader: 'c'.repeat(64), port: 18043 }
const prefix = `lh-local-runtime-${identity.run}`
const dockerIdentity = `${identity.id} /${prefix}-app true ${identity.run}`
const graderIdentity = `${identity.grader} /${prefix}-grader true ${identity.run}`
const loopbackPort = `127.0.0.1:${identity.port}`
const origin = `http://localhost:${identity.port}`
const api = `${origin}/api/v1`
const external = 'https://outside.invalid'
const otherPort = 'http://localhost:18044'
const probe = '/api/v1/isolated-write-probe'
const invalidRuntime = /Not the isolated code-blanks runtime/

function dockerProbe(inspection = dockerIdentity, publishedPort = loopbackPort, grader = graderIdentity) {
  const calls: string[] = []
  return {
    calls,
    inspect: (command: string, ...args: string[]) => {
      calls.push(command)
      if (command === 'inspect') {
        if (args.at(-1) === identity.grader) return grader
        assert.equal(args.at(-1), identity.id)
        return inspection
      }
      assert.equal(command, 'port')
      assert.deepEqual(args, [identity.id, '80/tcp'])
      return publishedPort
    },
  }
}

function isolatedProcess(scenario: string) {
  const directory = mkdtempSync(join(tmpdir(), 'lh-code-blanks-guard-'))
  try {
    const record = join(directory, 'identity.json')
    writeFileSync(record, JSON.stringify(identity), { mode: 0o600 })
    mkdirSync(join(directory, 'secret'), { mode: 0o700 })
    mkdirSync(join(directory, 'secret', 'test'), { mode: 0o700 })
    symlinkSync('test', join(directory, 'secret', '..data'))
    writeFileSync(join(directory, 'server.sha256'), 'c'.repeat(64), { mode: 0o600 })
    // Restrict the child's PATH to this fixture, which never invokes a Docker daemon.
    writeFileSync(join(directory, 'docker'), `#!/bin/sh
case "$1" in
  context) printf '%s\n' 'unix:///synthetic.sock' ;;
  inspect)
    if [ "$5" = "$FIXTURE_GRADER_ID" ]; then
      printf '%s\n' "$FIXTURE_GRADER_IDENTITY"
    else
      printf '%s\n' "$FIXTURE_DOCKER_IDENTITY"
    fi ;;
  port) printf '%s\n' "$FIXTURE_DOCKER_PORT" ;;
  *) exit 70 ;;
esac
`, { mode: 0o700 })
    const result = spawnSync(process.execPath, [import.meta.filename, '--runtime-fixture', scenario], {
      encoding: 'utf8', timeout: 10_000,
      env: {
        PATH: directory,
        E2E_BASE_URL: origin,
        E2E_API_URL: api,
        E2E_CODE_BLANKS_LIVE: '1',
        E2E_CODE_BLANKS_RUNTIME: record,
        FIXTURE_GRADER_ID: identity.grader,
        FIXTURE_GRADER_IDENTITY: graderIdentity,
        FIXTURE_DOCKER_IDENTITY: dockerIdentity,
        FIXTURE_DOCKER_PORT: loopbackPort,
      },
    })
    assert.ifError(result.error)
    assert.equal(result.status, 0, result.stderr || `Runtime fixture failed: ${scenario}`)
  } finally {
    rmSync(directory, { recursive: true, force: true })
  }
}

async function checkRuntime() {
  const sends: string[] = []
  const send: typeof fetch = async input => {
    sends.push(String(input))
    return new Response(null, { status: 204 })
  }
  globalThis.fetch = send
  const record = process.env.E2E_CODE_BLANKS_RUNTIME!
  const write = async (url: string) => {
    assertIsolatedRuntime()
    return fetch(url, { method: 'POST' })
  }

  delete process.env.E2E_CODE_BLANKS_RUNTIME
  await assert.rejects(write(origin + probe), invalidRuntime)
  process.env.E2E_CODE_BLANKS_RUNTIME = record
  delete process.env.E2E_CODE_BLANKS_LIVE
  await assert.rejects(write(origin + probe), invalidRuntime)
  process.env.E2E_CODE_BLANKS_LIVE = '1'
  writeFileSync(record, JSON.stringify({ id: identity.id, grader: identity.grader, port: identity.port }))
  await assert.rejects(write(origin + probe), invalidRuntime)
  writeFileSync(record, JSON.stringify(identity))
  process.env.FIXTURE_DOCKER_IDENTITY = `${identity.id} /${prefix}-app true ${'d'.repeat(32)}`
  await assert.rejects(write(origin + probe), invalidRuntime)
  assert.equal(globalThis.fetch, send)
  assert.deepEqual(sends, [])

  process.env.FIXTURE_DOCKER_IDENTITY = dockerIdentity
  assertIsolatedRuntime()
  const guarded = globalThis.fetch
  assert.notEqual(guarded, send)
  await assert.rejects(write(otherPort + probe), invalidRuntime)
  assert.deepEqual(sends, [])
  assert.equal((await write(origin + probe)).status, 204)
  assert.deepEqual(sends, [origin + probe])
  assert.equal(globalThis.fetch, guarded)
}

async function checkLoginGuard() {
  const sends: string[] = []
  const context = {
    request: {
      async post(url: string, opts: { maxRedirects?: number }) {
        sends.push(url)
        if (opts.maxRedirects !== 0) sends.push(external)
        return { ok: () => false, status: () => 307, dispose: async () => {} }
      },
    },
  } as unknown as BrowserContext
  process.env.FIXTURE_DOCKER_PORT = '127.0.0.1:18044'
  await assert.rejects(setupIsolatedGrading(), invalidRuntime)
  await assert.rejects(loginContext(context, 'test', 'test'), invalidRuntime)
  assert.deepEqual(sends, [])
  process.env.FIXTURE_DOCKER_PORT = loopbackPort
  await assert.rejects(loginContext(context, 'test', 'test'), /HTTP 307/)
  assert.deepEqual(sends, [origin + '/api/auth/login'])
}

function checkAllowlist() {
  const root = join(dirname(process.env.E2E_CODE_BLANKS_RUNTIME!), 'secret', '..data')
  const readCourses = () => JSON.parse(readFileSync(join(root, 'settings.json'), 'utf8')).allowed_courses
  allowCourses([{ org: { id: 2 }, courseId: 3 }, { org: { id: 4 }, courseId: 5 }])
  assert.deepEqual(readCourses(), [{ org_id: 2, course_id: 3 }, { org_id: 4, course_id: 5 }])

  const initial = readCourses()
  for (const incomplete of [
    { org: { id: 0 }, courseId: 3 },
    { org: { id: 2 }, courseId: Number.NaN },
    { org: {}, courseId: 3 },
    { org: { id: 2 } },
  ]) {
    const invalidCourse = incomplete as Parameters<typeof allowCourses>[0][number]
    assert.throws(() => allowCourses([{ org: { id: 6 }, courseId: 7 }, invalidCourse]), invalidRuntime)
    assert.deepEqual(readCourses(), initial)
  }
  process.env.FIXTURE_DOCKER_PORT = '127.0.0.1:18044'
  assert.throws(() => allowCourses([]), invalidRuntime)
  assert.deepEqual(readCourses(), initial)

  process.env.FIXTURE_DOCKER_PORT = loopbackPort
  allowCourses([{ org: { id: 4 }, courseId: 5 }])
  assert.deepEqual(readCourses(), [{ org_id: 4, course_id: 5 }])
  allowCourses([])
  assert.deepEqual(readCourses(), [])
}

async function checkBrowserGuard() {
  let handleRoute: Parameters<BrowserContext['route']>[1] | undefined
  let handleSocket: Parameters<BrowserContext['routeWebSocket']>[1] | undefined
  const dispose = async () => {}
  await guardContext({
    async route(pattern, handler) {
      assert.equal(pattern, '**/*')
      handleRoute = handler
      return { dispose, [Symbol.asyncDispose]: dispose }
    },
    async routeWebSocket(pattern, handler) {
      assert.equal(pattern, '**/*')
      handleSocket = handler
    },
  } satisfies Pick<BrowserContext, 'route' | 'routeWebSocket'> as BrowserContext)
  assert.ok(handleRoute)
  assert.ok(handleSocket)
  for (const { url, location, expectedSends } of [
    { url: external + probe, expectedSends: [] },
    { url: otherPort + probe, expectedSends: [] },
    { url: origin + probe, location: external + probe, expectedSends: [origin + probe] },
    { url: origin + probe, location: otherPort + probe, expectedSends: [origin + probe] },
    { url: origin + probe, expectedSends: [origin + probe] },
  ]) {
    const sends: string[] = []
    const actions: string[] = []
    const request = { url: () => url, headers: () => ({}) } as ReturnType<Route['request']>
    const response = { headers: () => location ? { location } : {}, dispose }
    const route = {
      request: () => request,
      async fetch(options?: Parameters<Route['fetch']>[0]) {
        sends.push(url)
        if (location && options?.maxRedirects !== 0) sends.push(location)
        return response
      },
      async abort() { actions.push('abort') },
      async fulfill() {
        actions.push('fulfill')
        if (location) sends.push(location)
      },
    } as unknown as Route
    await handleRoute(route, request)
    assert.deepEqual(sends, expectedSends)
    assert.deepEqual(actions, [url === origin + probe && !location ? 'fulfill' : 'abort'])
  }

  for (const [url, expected] of [
    [origin.replace('http:', 'ws:'), 'connect'],
    [otherPort.replace('http:', 'ws:'), 'close'],
    [external.replace('https:', 'wss:'), 'close'],
  ]) {
    const actions: string[] = []
    await handleSocket({
      url: () => url,
      connectToServer() { actions.push('connect') },
      async close() { actions.push('close') },
    } as unknown as WebSocketRoute)
    assert.deepEqual(actions, [expected])
  }
}

if (import.meta.main && process.argv[2] === '--runtime-fixture') {
  globalThis.fetch = async () => { throw new Error('Unexpected real fetch in isolated unit tests') }
  switch (process.argv[3]) {
    case 'loginContext':
      await checkLoginGuard()
      break
    case 'assertIsolatedRuntime':
      await checkRuntime()
      break
    case 'allowCourses':
      checkAllowlist()
      break
    case 'guardContext':
      await checkBrowserGuard()
      break
    default:
      throw new Error('Unknown runtime fixture')
  }
} else {
  test('verifyTarget accepts a matching container identity and loopback binding', () => {
    const { calls, inspect } = dockerProbe()
    assert.equal(verifyTarget(identity, origin, api, inspect), prefix)
    assert.deepEqual(calls, ['inspect', 'port', 'inspect'])
    for (const grader of [dockerIdentity, graderIdentity.replace('true', 'false'), graderIdentity + 'wrong']) {
      assert.throws(() => verifyTarget(identity, origin, api, dockerProbe(dockerIdentity, loopbackPort, grader).inspect), invalidRuntime)
    }
  })

  test('verifyTarget rejects matching external URLs, other ports, and missing identifiers before Docker inspection', () => {
    const { calls, inspect } = dockerProbe()
    for (const [base, apiUrl] of [[external, external + '/api/v1'], [otherPort, otherPort + '/api/v1'], [origin, otherPort + '/api/v1']]) {
      assert.throws(() => verifyTarget(identity, base, apiUrl, inspect), invalidRuntime)
    }
    const incompleteRecords: Partial<typeof identity>[] = [
      { id: identity.id, grader: identity.grader, port: identity.port },
      { run: identity.run, grader: identity.grader, port: identity.port },
      { run: identity.run, id: identity.id, port: identity.port },
    ]
    for (const incomplete of incompleteRecords) {
      assert.throws(() => verifyTarget(incomplete as typeof identity, origin, api, inspect), invalidRuntime)
    }
    assert.deepEqual(calls, [])
  })

  test('verifyTarget rejects Docker identity, label, status, and port mismatches', () => {
    for (const inspection of [
      dockerIdentity.replace(identity.id, 'd'.repeat(64)),
      dockerIdentity.replace(`${prefix}-app`, `${prefix}-db`),
      dockerIdentity.replace('true', 'false'),
      dockerIdentity.replace(`true ${identity.run}`, 'true wrong-label'),
    ]) {
      const { calls, inspect } = dockerProbe(inspection)
      assert.throws(() => verifyTarget(identity, origin, api, inspect), invalidRuntime)
      assert.deepEqual(calls, ['inspect'])
    }
    for (const port of ['0.0.0.0:18043', '127.0.0.1:18044', `${loopbackPort}\n[::]:18043`]) {
      const { calls, inspect } = dockerProbe(dockerIdentity, port)
      assert.throws(() => verifyTarget(identity, origin, api, inspect), invalidRuntime)
      assert.deepEqual(calls, ['inspect', 'port'])
    }
  })

  test('isolatedFetch makes zero sends for an external origin, alternate port, or embedded credentials', async () => {
    const sends: string[] = []
    const guarded = isolatedFetch(origin, async input => {
      sends.push(String(input))
      return new Response(null, { status: 204 })
    })
    for (const url of [external + probe, otherPort + probe, origin.replace('://', '://synthetic@') + probe]) {
      await assert.rejects(guarded(url, { method: 'POST' }), invalidRuntime)
    }
    assert.deepEqual(sends, [])
    assert.equal((await guarded(new URL(origin + probe), { method: 'POST' })).status, 204)
    assert.deepEqual(sends, [origin + probe])
  })

  test('isolatedFetch overrides redirect following and sends nothing to the redirect destination', async () => {
    const sends: string[] = []
    const guarded = isolatedFetch(origin, async (input, options) => {
      assert.ok(input instanceof Request)
      sends.push(input.url)
      if (options?.redirect === 'error') throw new TypeError('Rejected redirect')
      sends.push(external + probe)
      return new Response(null, { status: 204 })
    })
    const request = new Request(origin + probe, { method: 'POST', redirect: 'follow' })
    await assert.rejects(guarded(request, { redirect: 'follow' }), /Rejected redirect/)
    assert.deepEqual(sends, [origin + probe])
  })

  test('guardContext blocks external HTTP and WebSocket destinations and cross-origin redirects', () => {
    isolatedProcess('guardContext')
  })

  test('live setup verifies isolation before login and never redirects credentials', () => {
    isolatedProcess('loginContext')
  })

  test('only a complete group releases submissions and a late arrival cannot reopen it', async () => {
    const { submissionBarrier } = await import('./load/code-blanks-load')
    const join = submissionBarrier(3)
    const first = join()
    const second = join()
    assert.equal(await Promise.race([first, second, Promise.resolve('waiting')]), 'waiting')
    assert.deepEqual(await Promise.all([first, second, join()]), [true, true, true])
    const incomplete = submissionBarrier(2, 10)
    assert.equal(await incomplete(), false)
    assert.equal(await incomplete(), false)
  })

  test('assertIsolatedRuntime blocks writes before installing the guard when identity checks fail', () => {
    isolatedProcess('assertIsolatedRuntime')
  })

  test('allowCourses writes only explicit organization and course pairs, replaces entries and clears them', () => {
    isolatedProcess('allowCourses')
  })
}
