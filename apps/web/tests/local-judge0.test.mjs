import { afterEach, expect, spyOn, test } from 'bun:test'
import { checkLocalRuntime, runLocalCode, runLocalPython } from '../services/code/localJudge0'

const key = 'f'.repeat(48)
const submission = '017f61e8-74aa-4d6f-82de-db1782601241'

afterEach(() => {
  globalThis.fetch = originalFetch
})
const originalFetch = globalThis.fetch

test('sends only the source and public input to loopback, then compares the result locally', async () => {
  const request = spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(Response.json({ token: submission }, { status: 201 }))
    .mockResolvedValueOnce(Response.json({
      status: { id: 3, description: 'Accepted' },
      stdout: btoa('42  \r\n'),
    }))

  const [out] = await runLocalPython({
    code: 'print(int(input()) * 2)',
    tests: [{ id: 'example', label: 'example', stdin: '21', expectedStdout: '42' }],
    outputLabel: 'Output',
    key,
  })
  expect(request.mock.calls.map(([url]) => new URL(String(url)).origin)).toEqual([
    'http://127.0.0.1:2358',
    'http://127.0.0.1:2358',
  ])
  expect(request.mock.calls[0][1]).toMatchObject({
    headers: { 'X-Auth-Token': key, 'Content-Type': 'application/json' },
    credentials: 'omit',
    redirect: 'error',
    body: JSON.stringify({ language_id: 71, source_code: btoa('print(int(input()) * 2)'), stdin: btoa('21') }),
  })
  expect(out).toMatchObject({ id: 'example', passed: true, actual_stdout: '42  \r\n' })
})

test('an accepted run with the wrong output fails the public test', async () => {
  spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(Response.json({ token: submission }))
    .mockResolvedValueOnce(Response.json({ status: { id: 3, description: 'Accepted' }, stdout: btoa('43') }))

  const [out] = await runLocalPython({
    code: 'print(43)',
    tests: [{ id: 'example', label: 'example', stdin: '', expectedStdout: '42' }],
    outputLabel: 'Output',
    key,
  })
  expect(out.passed).toBe(false)
})

test('rejects a token that could change the destination', async () => {
  const request = spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(Response.json({ token: '../invalid?unsafe=true' }))
  await expect(runLocalPython({ code: 'print(42)', tests: [], outputLabel: 'Output', key }))
    .rejects.toMatchObject({ reason: 'response' })
  expect(request).toHaveBeenCalledTimes(1)
})

const typeScript = { id: 74, name: 'TypeScript (3.7.4)', is_archived: false }

test('verifies language metadata and runs one typed sample before declaring TypeScript ready', async () => {
  const request = spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(Response.json(typeScript))
    .mockResolvedValueOnce(Response.json({ token: submission }))
    .mockResolvedValueOnce(Response.json({ status: { id: 3, description: 'Accepted' }, stdout: btoa('42\n') }))

  expect(await checkLocalRuntime(74, key)).toBe('ready')
  expect(request.mock.calls.map(([url]) => new URL(url).pathname)).toEqual([
    '/languages/74', '/submissions', `/submissions/${submission}`,
  ])
  const body = JSON.parse(request.mock.calls[1][1].body)
  expect(body).toEqual({ language_id: 74, source_code: expect.any(String), stdin: '' })
  expect(atob(body.source_code)).toContain(': number')
})

test.each([
  [new Response(null, { status: 404 }), 'unsupported'],
  [Response.json({ ...typeScript, id: 71 }), 'unsupported'],
  [Response.json({ ...typeScript, name: 'JavaScript (Node.js)' }), 'unsupported'],
  [Response.json({ ...typeScript, is_archived: true }), 'unsupported'],
  [new Response(null, { status: 401 }), 'auth'],
  [new Response(null, { status: 403 }), 'auth'],
  [new Response(null, { status: 503 }), 'disconnected'],
])('rejects an unavailable or conflicting language before submitting a sample (%#)', async (response, status) => {
  const request = spyOn(globalThis, 'fetch').mockResolvedValueOnce(response)
  expect(await checkLocalRuntime(74, key)).toBe(status)
  expect(request).toHaveBeenCalledTimes(1)
})

test.each([
  [{ id: 3, description: 'Accepted' }, { stdout: btoa('41') }, 'mismatch'],
  [{ id: 6, description: 'Compilation Error' }, {}, 'compile_error'],
  [{ id: 6, description: 'Compilation Error' }, { compile_output: btoa('Compilation time limit exceeded.') }, 'timeout'],
  [{ id: 5, description: 'Time Limit Exceeded' }, {}, 'timeout'],
  [{ id: 11, description: 'Runtime Error (NZEC)' }, {}, 'runtime_error'],
  [{ id: 13, description: 'Internal Error' }, {}, 'disconnected'],
])('distinguishes a failed sample from a successful API response (%#)', async (status, output, expected) => {
  spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(Response.json(typeScript))
    .mockResolvedValueOnce(Response.json({ token: submission }))
    .mockResolvedValueOnce(Response.json({ status, ...output }))
  expect(await checkLocalRuntime(74, key)).toBe(expected)
})

test('separates a refused connection from a request that times out', async () => {
  spyOn(globalThis, 'fetch')
    .mockRejectedValueOnce(new TypeError('Failed to fetch'))
    .mockImplementationOnce((_url, { signal }) => new Promise((_resolve, reject) => {
      signal.addEventListener('abort', () => reject(signal.reason), { once: true })
    }))
  expect(await checkLocalRuntime(74, key)).toBe('disconnected')
  spyOn(AbortSignal, 'timeout').mockReturnValueOnce(AbortSignal.timeout(10))
  expect(await checkLocalRuntime(74, key)).toBe('timeout')
})

test('does not contact the PC for languages outside the allowlist', async () => {
  const request = spyOn(globalThis, 'fetch')
  expect(await checkLocalRuntime(63, key)).toBe('unsupported')
  await expect(runLocalCode(63, { code: '', tests: [], outputLabel: 'Output', key }))
    .rejects.toMatchObject({ reason: 'unsupported' })
  expect(request).toHaveBeenCalledTimes(0)
})

test('sends TypeScript and public stdin as UTF-8 without sending the expected output', async () => {
  const request = spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(Response.json(typeScript))
    .mockResolvedValueOnce(Response.json({ token: submission }))
    .mockResolvedValueOnce(Response.json({ status: { id: 3, description: 'Accepted' }, stdout: Buffer.from('答え\n').toString('base64') }))
  const code = 'const answer: string = "答え"; console.log(answer);'
  const [result] = await runLocalCode(74, {
    code,
    tests: [{ id: 'public', label: 'example', stdin: '入力', expectedStdout: '答え' }],
    outputLabel: 'Output',
    key,
  })
  expect(result).toMatchObject({ passed: true, actual_stdout: '答え\n' })
  expect(JSON.parse(request.mock.calls[1][1].body)).toEqual({
    language_id: 74,
    source_code: Buffer.from(code).toString('base64'),
    stdin: Buffer.from('入力').toString('base64'),
  })
})
