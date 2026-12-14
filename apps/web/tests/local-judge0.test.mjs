import { afterEach, expect, spyOn, test } from 'bun:test'
import { sleep } from 'bun'
import { Window } from 'happy-dom'
import { runLocalPython } from '../services/code/localJudge0'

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
  run: 'Run on this PC', run_tests: 'Run Tests', practice: 'Local practice',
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

test('runs only permitted Python assignment tests locally and leaves practice results out of submission', async () => {
  sessionStorage.setItem('learnhouse.localJudge0.key', key)
  const request = spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = new URL(String(input), browser.location.href)
    if (url.host === '127.0.0.1:2358') {
      return init.method === 'POST'
        ? Response.json({ token: submission })
        : Response.json({ status: { id: 3, description: 'Accepted' }, stdout: btoa('42') })
    }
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
    await act(async () => findButton(host, 'Run Tests').click())
    expect(host.textContent).toContain('Local practice')
    expect(request).toHaveBeenCalledTimes(2)
    expect(JSON.parse(request.mock.calls[0][1].body)).toEqual({
      language_id: 71, source_code: btoa(revisedCode), stdin: btoa(publicTest.stdin),
    })

    await act(async () => expect(await dirtyTasks.flushAll()).toBe(true))
    const writes = request.mock.calls.slice(2)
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

test('keeps playground local practice out of history and excludes hidden tests and multifile code', async () => {
  sessionStorage.setItem('learnhouse.localJudge0.key', key)
  const request = spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(Response.json({ token: submission }))
    .mockResolvedValueOnce(Response.json({ status: { id: 3, description: 'Accepted' }, stdout: btoa('42') }))
  const playground = attrs => el(CourseContext.Provider, { value: {} },
    el(EditorProviderContext.Provider, { value: { isEditable: false } },
      el(ReactNodeViewContentProvider, { content: null }, el(CodePlaygroundComponent, {
        node: { attrs: { languageId: 71, starterCode, testCases: [publicTest, hiddenTest], ...attrs } },
        extension: { options: { activity: { activity_uuid: 'activity_local' } } },
      }))))

  await mount(playground({}), async host => {
    await act(async () => findButton(host, 'Run on this PC').click())
    expect(host.textContent).toContain('Local practice')
    expect(request).toHaveBeenCalledTimes(2)
    expect(request.mock.calls.every(([url]) => new URL(String(url)).host === '127.0.0.1:2358')).toBe(true)
    expect(JSON.parse(request.mock.calls[0][1].body).stdin).toBe(btoa(publicTest.stdin))
  })

  for (const attrs of [{ languageId: 63 }, { testCases: [hiddenTest] }, { additionalFiles: [{ name: 'extra.py', content: '' }] }]) {
    await mount(playground(attrs), host => expect(findButton(host, 'Run on this PC')).toBeUndefined())
  }
})
