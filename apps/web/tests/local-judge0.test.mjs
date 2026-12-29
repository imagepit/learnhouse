import { afterEach, expect, spyOn, test } from 'bun:test'
import { sleep } from 'bun'
import { Window } from 'happy-dom'
import { checkLocalRuntime, requestLocalJudge0Key, runLocalCode, runLocalPython } from '../services/code/localJudge0'
import { LIMITS } from '../components/Objects/Editor/Extensions/CodePlayground/playground/runner'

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

test('asks for a key only with a message and otherwise uses the one kept in this tab', () => {
  const values = new Map()
  const { sessionStorage: storage, window } = globalThis
  const prompts = []
  globalThis.sessionStorage = {
    getItem: name => values.get(name) ?? null,
    setItem: (name, value) => values.set(name, value),
    removeItem: name => values.delete(name),
  }
  globalThis.window = { prompt: message => { prompts.push(message); return key } }
  try {
    expect(requestLocalJudge0Key(null)).toBeNull()
    expect(prompts).toEqual([])
    expect(requestLocalJudge0Key('Enter the key')).toBe(key)
    expect(requestLocalJudge0Key(null)).toBe(key)
    expect(prompts).toEqual(['Enter the key'])
  } finally {
    globalThis.sessionStorage = storage
    globalThis.window = window
  }
})

const compiledLanguages = [
  [62, 'Java (OpenJDK 13.0.1)', 'class Main { public static void main(String[] args) { System.out.println(42); } }'],
  [60, 'Go (1.13.5)', 'package main\nimport "fmt"\nfunc main() { fmt.Println(42) }'],
  [73, 'Rust (1.40.0)', 'fn main() { println!("42"); }'],
  [51, 'C# (Mono 6.6.0.161)', 'System.Console.WriteLine(42);'],
]

test.each(compiledLanguages)('checks and submits the selected compiled language %i', async (id, name, sample) => {
  const request = spyOn(globalThis, 'fetch').mockImplementation(async (url, init) => {
    if (url.endsWith(`/languages/${id}`)) return Response.json({ id, name })
    if (init.method === 'POST') return Response.json({ token: submission })
    return Response.json({ status: { id: 3, description: 'Accepted' }, stdout: btoa('42\n') })
  })
  expect(await checkLocalRuntime(id, key)).toBe('ready')
  const code = sample + '\n// 編集'
  const [result] = await runLocalCode(id, {
    code, key, outputLabel: 'Output', tests: [{ id: 'test', label: '', stdin: '21', expectedStdout: '42' }],
  })
  expect(result.passed).toBe(true)
  expect(request.mock.calls.filter(([, init]) => init.method === 'POST').map(([, init]) => JSON.parse(init.body))).toEqual([
    { language_id: id, source_code: btoa(sample), stdin: '' },
    { language_id: id, source_code: Buffer.from(code).toString('base64'), stdin: btoa('21') },
  ])
})

test('does not accept JavaScript as Java', async () => {
  const request = spyOn(globalThis, 'fetch').mockResolvedValueOnce(Response.json({ id: 62, name: 'JavaScript (Node.js)' }))
  expect(await checkLocalRuntime(62, key)).toBe('unsupported')
  expect(request).toHaveBeenCalledTimes(1)
})

test.each([
  ['This local worker supports only Python (71) and TypeScript (74).', 'unsupported'],
  ['Internal error: This local worker supports only Python (71).', 'disconnected'],
  ['Worker unavailable', 'disconnected'],
])('recognizes an old worker only by its rejection message (%#)', async (message, expected) => {
  spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(Response.json({ id: 62, name: 'Java (OpenJDK 13.0.1)' }))
    .mockResolvedValueOnce(Response.json({ token: submission }))
    .mockResolvedValueOnce(Response.json({
      status: { id: 13, description: 'Internal Error' }, message: btoa(message),
      stderr: btoa('This local worker supports only Python (71).'),
    }))
  expect(await checkLocalRuntime(62, key)).toBe(expected)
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

const publicTest = { id: 'example', label: 'Example', stdin: '21', expectedStdout: '42' }
const hiddenTest = { id: 'private', label: 'Private', stdin: 'secret input', expectedStdout: 'secret output', hidden: true }
const starterCode = 'print(int(input()) * 2)'
const assignmentUuid = 'assignment_local'
const taskUuid = 'assignmenttask_local'

const browser = new Window({ url: 'http://learnhouse.local/' })
globalThis.window = browser
for (const name of ['document', 'HTMLElement', 'Element', 'Node', 'MutationObserver', 'getComputedStyle', 'sessionStorage', 'localStorage', 'requestAnimationFrame', 'cancelAnimationFrame']) {
  globalThis[name] = browser[name]
}
globalThis.IS_REACT_ACT_ENVIRONMENT = true

const { act, createElement: el } = await import('react')
const { createRoot } = await import('react-dom/client')
const { QueryClient, QueryClientProvider } = await import('@tanstack/react-query')
const { ReactNodeViewContentProvider } = await import('@tiptap/react')
const { createInstance } = await import('i18next')
const { I18nextProvider } = await import('react-i18next')
const { SessionContext } = await import('@components/Contexts/LHSessionContext')
const { AssignmentContext } = await import('@components/Contexts/Assignments/AssignmentContext')
const { AssignmentSubmissionContext, AssignmentTaskSubmissionsContext } = await import('@components/Contexts/Assignments/AssignmentSubmissionContext')
const { AssignmentsTaskContext, AssignmentsTaskDispatchContext } = await import('@components/Contexts/Assignments/AssignmentsTaskContext')
const { AssignmentDirtyTasksProvider, useAssignmentDirtyTasks } = await import('@components/Contexts/Assignments/AssignmentDirtyTasksContext')
const { EditorProviderContext } = await import('@components/Contexts/Editor/EditorContext')
const { CourseContext } = await import('@components/Contexts/CourseContext')
const { default: TaskCodeObject } = await import('../app/orgs/[orgslug]/dash/assignments/[assignmentuuid]/_components/TaskEditor/Subs/TaskTypes/TaskCodeObject')
const { default: CodePlaygroundComponent } = await import('@components/Objects/Editor/Extensions/CodePlayground/CodePlaygroundComponent')

const i18n = createInstance()
await i18n.init({ lng: 'en', resources: { en: { translation: { local_judge0: {
  connect: 'Connect', run: 'Run on this PC', run_tests: 'Run Tests', practice: 'Local practice',
} } } } })

async function mount(component, verify) {
  const host = document.body.appendChild(document.createElement('div'))
  const root = createRoot(host)
  const queryClient = new QueryClient()
  try {
    await act(async () => root.render(
      el(I18nextProvider, { i18n }, el(QueryClientProvider, { client: queryClient },
        el(SessionContext.Provider, { value: { status: 'authenticated', data: { tokens: { access_token: 'learnhouse-token' } } } }, component)))
    ))
    await verify(host)
  } finally {
    await act(async () => root.unmount())
    host.remove()
    queryClient.clear()
  }
}

function findButton(host, label) {
  return [...host.querySelectorAll('button')].find(button => button.textContent.trim() === label)
}

function assignmentTask(overrides = {}, children = null) {
  const contents = {
    language_id: 71, starter_code: starterCode, run_on_student_pc: true,
    test_cases: [publicTest, hiddenTest], ...overrides,
  }
  return el(AssignmentContext.Provider, { value: {
    assignment_object: { assignment_uuid: assignmentUuid },
    assignment_tasks: [{ assignment_task_uuid: taskUuid, contents }],
  } }, el(AssignmentSubmissionContext.Provider, { value: [{ submission_status: 'PENDING' }] },
    el(AssignmentTaskSubmissionsContext.Provider, { value: {} },
      el(AssignmentsTaskContext.Provider, { value: { assignmentTask: {} } },
        el(AssignmentsTaskDispatchContext.Provider, { value: () => {} },
          el(AssignmentDirtyTasksProvider, null, el(TaskCodeObject, { view: 'student', assignmentTaskUUID: taskUuid }), children))))))
}

function localResponse(url, init) {
  for (const [id, name] of compiledLanguages) {
    if (url.pathname === `/languages/${id}`) return Response.json({ id, name })
  }
  if (url.pathname === '/languages/71') return Response.json({ id: 71, name: 'Python (3.8.1)' })
  if (url.pathname === '/languages/74') return Response.json(typeScript)
  return init.method === 'POST'
    ? Response.json({ token: submission })
    : Response.json({ status: { id: 3, description: 'Accepted' }, stdout: btoa('42') })
}

async function connectPython(host, request) {
  await act(async () => findButton(host, 'Connect').click())
  expect(request).toHaveBeenCalledTimes(3)
  expect(JSON.parse(request.mock.calls[1][1].body)).toEqual({
    language_id: 71, source_code: btoa('print(42)'), stdin: '',
  })
  request.mockClear()
}

test('runs only permitted Python assignment tests locally and leaves practice results out of submission', async () => {
  sessionStorage.setItem('learnhouse.localJudge0.key', key)
  const request = spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = new URL(String(input), browser.location.href)
    if (url.host === '127.0.0.1:2358') return localResponse(url, init)
    if (url.pathname.endsWith('/code/execute-batch')) return Response.json({ results: [] })
    if (url.pathname.endsWith(`/tasks/${taskUuid}/submissions`)) return Response.json({ task_submission: {} })
    throw new Error(`Unexpected request to ${url.pathname}`)
  })

  let dirtyTasks
  function CaptureDirtyTasks() {
    dirtyTasks = useAssignmentDirtyTasks()
    return null
  }

  await mount(assignmentTask({}, el(CaptureDirtyTasks)), async host => {
    const { EditorView } = await import('@codemirror/view')
    await act(async () => {
      await import('@uiw/react-codemirror')
      await sleep(30)
    })
    const editor = EditorView.findFromDOM(host.querySelector('.cm-editor'))
    expect(editor).toBeTruthy()
    const revisedCode = `${starterCode}\n# revised`
    await act(async () => editor.dispatch({ changes: { from: 0, to: editor.state.doc.length, insert: revisedCode } }))
    await connectPython(host, request)
    await act(async () => findButton(host, 'Run Tests').click())
    expect(host.textContent).toContain('Local practice')
    expect(request).toHaveBeenCalledTimes(3)
    expect(JSON.parse(request.mock.calls[1][1].body)).toEqual({
      language_id: 71, source_code: btoa(revisedCode), stdin: btoa(publicTest.stdin),
    })

    await act(async () => expect(await dirtyTasks.flushAll()).toBe(true))
    const writes = request.mock.calls.slice(3)
    expect(writes.length).toBeGreaterThan(0)
    for (const [url, init] of writes) {
      expect(String(url)).toEndWith(`/tasks/${taskUuid}/submissions`)
      expect(init.method).toBe('PUT')
      expect(JSON.parse(init.body).task_submission).toEqual({ source_code: revisedCode, language_id: 71, results: [] })
    }
  })

  for (const overrides of [
    { run_on_student_pc: false }, { language_id: 63 }, { require_passing_to_submit: true },
    { test_cases: [hiddenTest] }, { allow_student_run: false },
  ]) {
    request.mockClear()
    await mount(assignmentTask(overrides), async host => {
      expect(findButton(host, 'Connect')).toBeUndefined()
      const run = findButton(host, 'Run Tests')
      if (overrides.allow_student_run === false) expect(run).toBeUndefined()
      else await act(async () => run.click())
      const usesServer = overrides.allow_student_run !== false && !overrides.test_cases
      expect(request).toHaveBeenCalledTimes(usesServer ? 1 : 0)
      if (usesServer) expect(String(request.mock.calls[0][0])).toEndWith('/code/execute-batch')
      expect(host.textContent).not.toContain('Local practice')
    })
  }
})

test('offers blank practice only for a saved local language ID', async () => {
  for (const language_id of [undefined, 63, 62, 74]) {
    await mount(assignmentTask({
      format: 'code_blanks', version: 'v1', language_id,
      template: '{{answer}}', blanks: [{ id: 'answer' }],
    }), host => {
      expect(Boolean(findButton(host, 'Connect'))).toBe(language_id === 62 || language_id === 74)
    })
  }
})

function playground(attrs) {
  return el(CourseContext.Provider, { value: {} },
    el(EditorProviderContext.Provider, { value: { isEditable: false } },
      el(ReactNodeViewContentProvider, { content: null }, el(CodePlaygroundComponent, {
        node: { attrs: { languageId: 71, starterCode, testCases: [publicTest, hiddenTest], ...attrs } },
        extension: { options: { activity: { activity_uuid: 'activity_local' } } },
      }))))
}

function mockPlaygroundRunner() {
  sessionStorage.setItem('learnhouse.localJudge0.key', key)
  return spyOn(globalThis, 'fetch').mockImplementation(async (input, init) =>
    localResponse(new URL(String(input)), init))
}

async function enterStdin(host, value) {
  await act(async () => findButton(host, 'Output').click())
  const field = host.querySelector('textarea[aria-label="Input for Run (stdin)"]')
  await act(async () => {
    Object.getOwnPropertyDescriptor(browser.HTMLTextAreaElement.prototype, 'value').set.call(field, value)
    field.dispatchEvent(new browser.Event('input', { bubbles: true }))
  })
}

test('sends typed stdin for all six local playground languages', async () => {
  const request = mockPlaygroundRunner()
  for (const [languageId, code] of [
    ...compiledLanguages.map(([id, , sample]) => [id, sample]),
    [71, starterCode],
    [74, "console.log(require('node:fs').readFileSync(0, 'utf8'))"],
  ]) {
    await mount(playground({ languageId, starterCode: code, testCases: [] }), async host => {
      await enterStdin(host, '21\n')
      await act(async () => findButton(host, 'Connect').click())
      request.mockClear()
      await act(async () => findButton(host, 'Run on this PC').click())
      const posts = request.mock.calls.filter(([, init]) => init?.method === 'POST')
      expect(posts).toHaveLength(1)
      const body = JSON.parse(posts[0][1].body)
      expect(body.language_id).toBe(languageId)
      expect(atob(body.stdin)).toBe('21\n')
      expect(host.querySelector('textarea[aria-label="Input for Run (stdin)"]').value).toBe('21\n')
    })
  }
})

test('rejects oversized playground stdin before contacting the local runner', async () => {
  const request = mockPlaygroundRunner()
  await mount(playground({ testCases: [] }), async host => {
    await connectPython(host, request)
    await enterStdin(host, 'x'.repeat(LIMITS.stdinChars + 1))
    await act(async () => findButton(host, 'Run on this PC').click())
    expect(request).not.toHaveBeenCalled()
    expect(host.querySelector('[role="alert"]').textContent).toContain('An input is longer')
  })
})

test('keeps playground local practice out of history and excludes hidden tests and multifile code', async () => {
  const request = mockPlaygroundRunner()

  await mount(playground({}), async host => {
    await enterStdin(host, 'ignored for tests')
    await connectPython(host, request)
    await act(async () => findButton(host, 'Run on this PC').click())
    expect(host.textContent).toContain('Local practice')
    expect(request).toHaveBeenCalledTimes(3)
    expect(request.mock.calls.every(([url]) => new URL(String(url)).host === '127.0.0.1:2358')).toBe(true)
    expect(JSON.parse(request.mock.calls[1][1].body).stdin).toBe(btoa(publicTest.stdin))
  })

  for (const attrs of [{ languageId: 63 }, { testCases: [hiddenTest] }, { additionalFiles: [{ name: 'extra.py', content: '' }] }]) {
    await mount(playground(attrs), host => {
      expect(findButton(host, 'Connect')).toBeUndefined()
      expect(findButton(host, 'Run on this PC')).toBeUndefined()
    })
  }
})
