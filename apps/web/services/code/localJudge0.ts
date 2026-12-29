export const LOCAL_PYTHON_LANGUAGE_ID = 71
export const LOCAL_TYPESCRIPT_LANGUAGE_ID = 74

export const localLanguageIds = {
  python: LOCAL_PYTHON_LANGUAGE_ID,
  typescript: LOCAL_TYPESCRIPT_LANGUAGE_ID,
  java: 62,
  go: 60,
  rust: 73,
  csharp: 51,
} as const

// Judge0 1.13.1 advertises its original versions even with the ARM64 worker.
const compiledTimeouts = { checkTimeout: 15_000, runTimeout: 20_000 }
const runtimes = {
  [LOCAL_PYTHON_LANGUAGE_ID]: {
    name: /^Python \(3\./,
    sample: 'print(42)',
    checkTimeout: 8_000,
    runTimeout: 30_000,
  },
  [LOCAL_TYPESCRIPT_LANGUAGE_ID]: {
    name: /^TypeScript \(/,
    sample: 'const answer: number = 42; console.log(answer);',
    ...compiledTimeouts,
  },
  [localLanguageIds.java]: {
    name: /^Java \(OpenJDK 13\.0\.1\)$/,
    sample: 'class Main { public static void main(String[] args) { System.out.println(42); } }',
    ...compiledTimeouts,
  },
  [localLanguageIds.go]: {
    name: /^Go \(1\.13\.5\)$/,
    sample: 'package main\nimport "fmt"\nfunc main() { fmt.Println(42) }',
    ...compiledTimeouts,
  },
  [localLanguageIds.rust]: {
    name: /^Rust \(1\.40\.0\)$/,
    sample: 'fn main() { println!("42"); }',
    ...compiledTimeouts,
  },
  [localLanguageIds.csharp]: {
    name: /^C# \(Mono 6\.6\.0\.161\)$/,
    sample: 'System.Console.WriteLine(42);',
    ...compiledTimeouts,
  },
}

type LocalLanguageId = keyof typeof runtimes
type LocalRuntimeCheck = 'ready' | 'auth' | 'unsupported' |
  'disconnected' | 'timeout' | 'mismatch' | 'compile_error' | 'runtime_error'
export type LocalRuntimeStatus = 'idle' | 'checking' | LocalRuntimeCheck

const endpoint = 'http://127.0.0.1:2358'
const keyName = 'learnhouse.localJudge0.key'

type PublicTest = { id: string; label: string; stdin: string; expectedStdout: string }
export type LocalExecution = {
  code: string
  stdin?: string
  tests: readonly PublicTest[]
  outputLabel: string
  key: string
}

export class LocalJudge0Error extends Error {
  constructor(readonly reason: 'key' | 'connection' | 'response' | 'timeout' | 'unsupported') {
    super(reason)
  }
}

export function isLocalLanguage(languageId: number): languageId is LocalLanguageId {
  return Object.hasOwn(runtimes, languageId)
}

export function forgetLocalJudge0Key() {
  globalThis.sessionStorage?.removeItem(keyName)
}

/** Without a message, only a key already stored in this tab is used. */
export function requestLocalJudge0Key(message: string | null): string | null {
  const input = sessionStorage.getItem(keyName) ?? (message === null ? null : window.prompt(message))
  if (!input?.trim()) return null
  const key = input.trim().replace(/^Local run key:\s*/i, '')
  if (!/^[a-f0-9]{48}$/.test(key)) {
    forgetLocalJudge0Key()
    throw new LocalJudge0Error('key')
  }
  sessionStorage.setItem(keyName, key)
  return key
}

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new LocalJudge0Error('response')
  }
  return Object.fromEntries(Object.entries(value))
}

function encode(value: string): string {
  return btoa(Array.from(new TextEncoder().encode(value), byte => String.fromCharCode(byte)).join(''))
}

function decode(value: unknown): string | null {
  if (value == null) return null
  if (typeof value !== 'string') throw new LocalJudge0Error('response')
  try {
    return new TextDecoder().decode(Uint8Array.from(atob(value), char => char.charCodeAt(0)))
  } catch {
    throw new LocalJudge0Error('response')
  }
}

function normalizeOutput(value: string) {
  return value.replace(/\r\n?/g, '\n').split('\n').map(line => line.trimEnd()).join('\n').trimEnd()
}

async function request(path: string, key: string, signal: AbortSignal, body?: object) {
  let response: Response
  try {
    response = await fetch(endpoint + path, {
      method: body ? 'POST' : 'GET',
      headers: {
        'X-Auth-Token': key,
        ...(body ? { 'Content-Type': 'application/json' } : {}),
      },
      body: body ? JSON.stringify(body) : undefined,
      credentials: 'omit',
      redirect: 'error',
      signal,
    })
  } catch {
    throw new LocalJudge0Error(signal.aborted ? 'timeout' : 'connection')
  }

  if (response.status === 401 || response.status === 403) {
    forgetLocalJudge0Key()
    throw new LocalJudge0Error('key')
  }
  if (response.status === 404 && path.startsWith('/languages/')) throw new LocalJudge0Error('unsupported')
  if (!response.ok) throw new LocalJudge0Error('response')
  let value: unknown
  try {
    value = await response.json()
  } catch {
    throw new LocalJudge0Error(signal.aborted ? 'timeout' : 'response')
  }
  return record(value)
}

async function executeCase(
  languageId: LocalLanguageId,
  { code, key, outputLabel, stdin = '' }: LocalExecution,
  signal: AbortSignal,
  test: PublicTest | null,
) {
  const { token } = await request('/submissions?base64_encoded=true&wait=false', key, signal, {
    language_id: languageId,
    source_code: encode(code),
    stdin: encode(test ? test.stdin : stdin),
  })
  if (typeof token !== 'string' || !/^[0-9a-f-]{36}$/i.test(token)) {
    throw new LocalJudge0Error('response')
  }

  const path = `/submissions/${token}?base64_encoded=true&fields=status,stdout,stderr,compile_output,message,time,memory`
  while (!signal.aborted) {
    const data = await request(path, key, signal)
    const status = record(data.status)
    if (typeof status.id !== 'number' || typeof status.description !== 'string') {
      throw new LocalJudge0Error('response')
    }
    if (status.id === 1 || status.id === 2) {
      await new Promise(resolve => setTimeout(resolve, 250))
      continue
    }
    const message = decode(data.message)
    const stdout = decode(data.stdout)
    const expected = test?.expectedStdout ?? ''
    return {
      id: test?.id ?? 'single',
      label: test?.label ?? outputLabel,
      passed: status.id === 3 && (!test || normalizeOutput(stdout ?? '') === normalizeOutput(expected)),
      actual_stdout: stdout,
      expected_stdout: expected,
      stderr: decode(data.stderr) ?? message,
      message,
      compile_output: decode(data.compile_output),
      status: { id: status.id, description: status.description },
      time: typeof data.time === 'string' ? data.time : null,
      memory: typeof data.memory === 'number' ? data.memory : null,
    }
  }
  throw new LocalJudge0Error('timeout')
}

async function executeTests(languageId: LocalLanguageId, execution: LocalExecution, caseSignal: () => AbortSignal) {
  if (!execution.tests.length) {
    return [await executeCase(languageId, execution, caseSignal(), null)]
  }

  const results = []
  for (const test of execution.tests) {
    results.push(await executeCase(languageId, execution, caseSignal(), test))
  }
  return results
}

export function runLocalPython(execution: LocalExecution) {
  const signal = AbortSignal.timeout(30_000)
  return executeTests(LOCAL_PYTHON_LANGUAGE_ID, execution, () => signal)
}

async function verifyLanguage(languageId: LocalLanguageId, key: string, signal: AbortSignal) {
  const language = await request(`/languages/${languageId}`, key, signal)
  if (language.id !== languageId || language.is_archived === true ||
      typeof language.name !== 'string' || !runtimes[languageId].name.test(language.name)) {
    throw new LocalJudge0Error('unsupported')
  }
}

export async function runLocalCode(languageId: number, execution: LocalExecution, cancel?: AbortSignal) {
  if (!isLocalLanguage(languageId)) throw new LocalJudge0Error('unsupported')
  const runtime = runtimes[languageId]
  await verifyLanguage(languageId, execution.key, deadline(runtime.checkTimeout, cancel))
  return executeTests(languageId, execution, () => deadline(runtime.runTimeout, cancel))
}

function deadline(ms: number, cancel?: AbortSignal): AbortSignal {
  const timeout = AbortSignal.timeout(ms)
  return cancel ? AbortSignal.any([timeout, cancel]) : timeout
}

export function localRuntimeFailure(error: unknown): LocalRuntimeCheck {
  if (error instanceof LocalJudge0Error) {
    if (error.reason === 'key') return 'auth'
    if (error.reason === 'unsupported' || error.reason === 'timeout') return error.reason
  }
  return 'disconnected'
}

export function localResultStatus(result: { status: { id: number } | null; passed: boolean; compile_output: string | null }) {
  switch (result.status?.id) {
    case 3: return result.passed ? 'ready' : 'mismatch'
    case 5: return 'timeout'
    case 6: return result.compile_output?.trim() === 'Compilation time limit exceeded.' ? 'timeout' : 'compile_error'
    case 13:
    case 14: return 'disconnected'
    default: return 'runtime_error'
  }
}

export async function checkLocalRuntime(languageId: number, key: string, cancel?: AbortSignal): Promise<LocalRuntimeCheck> {
  if (!isLocalLanguage(languageId)) return 'unsupported'
  const runtime = runtimes[languageId]
  const signal = deadline(runtime.checkTimeout, cancel)
  try {
    await verifyLanguage(languageId, key, signal)
    const result = await executeCase(languageId, { code: runtime.sample, tests: [], key, outputLabel: '' }, signal,
      { id: 'probe', label: '', stdin: '', expectedStdout: '42' })
    if (result.status.id === 13 && result.message?.startsWith('This local worker supports only')) {
      return 'unsupported'
    }
    return localResultStatus(result)
  } catch (error) {
    return localRuntimeFailure(error)
  }
}
