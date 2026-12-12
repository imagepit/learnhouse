'use client'

import { createContext, useContext, useEffect, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  LOCAL_PYTHON_LANGUAGE_ID, LOCAL_TYPESCRIPT_LANGUAGE_ID, localResultStatus, type runLocalCode,
} from '@services/code/localJudge0'
import { useLocalRuntime } from '@services/code/useLocalRuntime'

type Example = {
  id: string
  language: string
  source: string
  stdin: string
  runtimeVersion: string
  output: string | null
  sha256: string
}

const fields = ['id', 'language', 'source', 'stdin', 'runtimeVersion', 'output', 'sha256'] as const
const unpairedSurrogate = /[\uD800-\uDFFF]/u

export function parseExecutableExample(raw: string): Example | null {
  let value: unknown
  try {
    value = JSON.parse(raw, (_key, data: unknown) =>
      typeof data === 'string' ? data.replace(/\r\n?/g, '\n') : data)
  } catch {
    return null
  }
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const pair = value as Record<string, unknown>
  if (Object.keys(pair).length !== fields.length || fields.some(field => {
    const value = pair[field]
    return !(field === 'output' && value === null) &&
      (typeof value !== 'string' || unpairedSurrogate.test(value))
  })) return null
  const example = pair as Example
  if (!/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}$/.test(example.id) ||
      !/^[a-z][a-z0-9_+-]{0,31}$/.test(example.language) ||
      !example.source.trim() || !example.runtimeVersion.trim() ||
      !/^[a-f0-9]{64}$/.test(example.sha256)) return null
  return example
}

export async function verifyExecutableExample(example: Example): Promise<boolean> {
  const canonical = JSON.stringify(fields.slice(0, -1).map(field => example[field]))
  try {
    const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(canonical))
    const hex = Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('')
    return hex === example.sha256
  } catch {
    return false
  }
}

export function ExampleOutput({ text }: { text: string }) {
  return <pre className="lh-exec-output">{text}</pre>
}

export function InvalidExecutableExample() {
  const { t } = useTranslation()
  return <p role="status">{t('lesson_example.invalid')}</p>
}

type RunResult = Awaited<ReturnType<typeof runLocalCode>>[number]
export type ExampleDraft = { code: string; stdin: string }
export const LessonExampleDrafts = createContext<Map<string, ExampleDraft> | null>(null)

export default function ExecutableExample({ example }: { example: Example }) {
  const { t } = useTranslation()
  const languageId = example.language === 'typescript' ? LOCAL_TYPESCRIPT_LANGUAGE_ID :
    example.language === 'python' ? LOCAL_PYTHON_LANGUAGE_ID : null
  const runtime = useLocalRuntime(languageId)
  const drafts = useContext(LessonExampleDrafts)
  const draftKey = useMemo(() => JSON.stringify(fields.map(field => example[field])), [example])
  const [{ code, stdin }, setDraft] = useState<ExampleDraft>(() =>
    drafts?.get(draftKey) ?? { code: example.source, stdin: example.stdin })
  const [verified, setVerified] = useState<boolean | null>(null)
  const [replaying, setReplaying] = useState(false)
  const [running, setRunning] = useState(false)
  const [result, setResult] = useState<RunResult | null>(null)
  const ready = runtime.status === 'ready'
  const checking = runtime.status === 'checking'
  const status = languageId === null ? 'unsupported' : runtime.status

  useEffect(() => {
    let current = true
    verifyExecutableExample(example).then(valid => {
      if (current) setVerified(valid)
    })
    return () => { current = false }
  }, [example])

  async function run() {
    setRunning(true)
    setResult(null)
    try {
      const results = await runtime.run({
        code,
        tests: [{ id: example.id, label: '', stdin, expectedStdout: '' }],
        outputLabel: '',
      })
      setResult(results?.[0] ?? null)
    } finally {
      setRunning(false)
    }
  }

  function updateDraft(code: string, stdin: string) {
    const draft = { code, stdin }
    if (code === example.source && stdin === example.stdin) drafts?.delete(draftKey)
    else drafts?.set(draftKey, draft)
    setDraft(draft)
    setResult(null)
  }

  function reset() {
    updateDraft(example.source, example.stdin)
  }

  const edited = code !== example.source || stdin !== example.stdin
  const canReplay = verified === true && example.output !== null
  const runFailure = result && result.status.id !== 3 ? localResultStatus(result) : null
  return <section className="lh-exec-example" aria-label={t('lesson_example.label', { id: example.id })}>
    <div className="lh-exec-header">
      <strong>{example.language}</strong>
      <span>{t('lesson_example.recorded_runtime', { version: example.runtimeVersion })}</span>
    </div>
    <label>
      {t('lesson_example.source')}
      <textarea rows={4} value={code} readOnly={!ready || running} spellCheck={false}
        autoCapitalize="off" onChange={event => updateDraft(event.target.value, stdin)} />
    </label>
    {(ready || stdin !== '' || example.stdin !== '') && <label>
      {t('lesson_example.stdin')}
      <textarea rows={2} value={stdin} readOnly={!ready || running} spellCheck={false}
        autoCapitalize="off" onChange={event => updateDraft(code, event.target.value)} />
    </label>}
    <div className="lh-exec-actions">
      <button type="button" disabled={!canReplay} aria-expanded={canReplay && replaying}
        onClick={() => setReplaying(value => !value)}>
        {t(replaying ? 'lesson_example.hide_recording' : 'lesson_example.replay')}
      </button>
      {languageId !== null && (ready || checking
        ? <button type="button" onClick={runtime.disconnect}>{t('local_judge0.disconnect')}</button>
        : <button type="button" disabled={running}
            onClick={() => runtime.connect(t('local_judge0.key_prompt'))}>{t('local_judge0.connect')}</button>)}
      {ready && <>
        <button type="button" disabled={running} onClick={reset}>{t('lesson_example.reset')}</button>
        <button type="button" disabled={running || !code.trim()} onClick={run}>{t('local_judge0.run')}</button>
      </>}
    </div>
    <p className="lh-exec-status" data-ready={ready} role="status">
      {t(running ? 'local_judge0.running' :
        status === 'idle' ? 'lesson_example.offline' : `local_judge0.${status}`)}
    </p>
    {verified === false && <InvalidExecutableExample />}
    {verified !== false && example.output === null && <p>{t('lesson_example.unrecorded')}</p>}
    {canReplay && replaying && <div className="lh-exec-recorded">
      <strong>{t('lesson_example.recorded_output')}</strong>
      {edited && <p>{t('lesson_example.draft_differs')}</p>}
      <ExampleOutput text={example.output || t('local_judge0.empty_output')} />
      {edited && <details>
        <summary>{t('lesson_example.view_original')}</summary>
        <ExampleOutput text={example.source} />
        <strong>{t('lesson_example.stdin')}</strong>
        <ExampleOutput text={example.stdin || t('lesson_example.empty_stdin')} />
      </details>}
    </div>}
    {result && <div className="lh-exec-local" role="status">
      <strong>{t('lesson_example.local_output')}</strong>
      {runFailure && <p>{t(`local_judge0.${runFailure}`)}</p>}
      <ExampleOutput text={result.actual_stdout || t('local_judge0.empty_output')} />
      {result.stderr && <ExampleOutput text={result.stderr} />}
      {result.compile_output && <ExampleOutput text={result.compile_output} />}
    </div>}
  </section>
}
