'use client'

import { Fragment, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'
import { toJsxRuntime } from 'hast-util-to-jsx-runtime'
import type { Element, Root } from 'hast'
import { useTranslation } from 'react-i18next'
import { localResultStatus, type runLocalCode } from '@services/code/localJudge0'
import { LessonRuntime, isLocalExample, type ExampleDraft } from './LessonRuntime'
import { parseAnnotations } from './vendor/annotations'
import { AnnotatedCode } from './vendor/blocks'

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

/** The highlighter's lines as inline text, so they wrap exactly like the plain source. */
export function inlineCodeTree(tree: Root): Root {
  const pre = tree.children[0] as Element
  const lines = (pre.children[0] as Element).children
  return { type: 'root', children: lines.flatMap((line, index) =>
    index === 0 ? [line] : [{ type: 'text' as const, value: '\n' }, line]) }
}

function ColoredSource({ source, language }: { source: string; language: string }) {
  const [colored, setColored] = useState<{ source: string; language: string; tree: Root }>()
  useEffect(() => {
    let current = true
    import('./vendor/highlight').then(({ highlightCode }) => highlightCode(source, language)).then(tree => {
      if (current) setColored({ source, language, tree: inlineCodeTree(tree) })
    }).catch(() => {
      // The source remains readable if a language grammar cannot load.
    })
    return () => { current = false }
  }, [source, language])
  return colored?.source === source && colored.language === language
    ? toJsxRuntime(colored.tree, { Fragment, jsx, jsxs }) : source
}

// Not a <pre>: lesson code listings scroll sideways on narrow screens, and this must wrap.
function OriginalText({ label, text, language }: { label: string; text: string; language?: string }) {
  return <div className="lh-exec-field" role="group" aria-label={label}>
    <span aria-hidden="true">{label}</span>
    <div className="lh-exec-code">{language ? <ColoredSource source={text} language={language} /> : text}</div>
  </div>
}

export function InvalidExecutableExample() {
  const { t } = useTranslation()
  return <p role="status">{t('lesson_example.invalid')}</p>
}

type RunResult = Awaited<ReturnType<typeof runLocalCode>>[number]

/** Line highlights and callouts are for reading; the code that runs leaves them out. */
export function runnableSource(source: string): string {
  return parseAnnotations(source, { callouts: true, turnCallouts: true }).code
}

/** The local worker compiles Java against the standard library only. */
export function needsExternalLibrary({ language, source }: Pick<Example, 'language' | 'source'>): boolean {
  return language === 'java' && /^[ \t]*import\b(?!\s+(?:static\s+)?javax?\.)/m.test(source)
}

const stdinReaders: Record<string, RegExp> = {
  python: /\binput\s*\(|\bstdin\b|\bopen\s*\(\s*0\b/,
  typescript: /\bstdin\b|\breadFileSync\s*\(\s*0\b/,
  java: /\bSystem\s*\.\s*in\b/,
  go: /\bos\.Stdin\b|\bfmt\.Scan/,
  rust: /\bstdin\b/,
  csharp: /\bConsole\s*\.\s*(?:Read|In\b|OpenStandardInput)|\bReadLine\s*\(/,
}

/** Whether the code reads standard input, judged by each language's usual ways to do so. */
export function readsStdin(language: string, code: string): boolean {
  return stdinReaders[language]?.test(code) ?? false
}

export default function ExecutableExample({ example, title }: { example: Example; title?: string }) {
  const { t } = useTranslation()
  const lesson = useContext(LessonRuntime)
  const language = isLocalExample(example.language) && !needsExternalLibrary(example) ? example.language : null
  const runtime = lesson && language ? lesson.runtimes[language] : null
  const status = runtime?.status ?? 'idle'
  const ready = status === 'ready'
  const checking = status === 'checking'
  const source = useMemo(() => runnableSource(example.source), [example.source])
  const original: ExampleDraft = { code: source, stdin: example.stdin }
  const draftKey = useMemo(() => JSON.stringify(fields.map(field => example[field])), [example])
  const [draft, setDraft] = useState(() => lesson?.drafts.get(draftKey) ?? original)
  const [verified, setVerified] = useState<boolean | null>(null)
  const [replayed, setReplayed] = useState(false)
  const [running, setRunning] = useState(false)
  const [attempted, setAttempted] = useState(false)
  const [result, setResult] = useState<RunResult | null>(null)
  const codeField = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    let current = true
    verifyExecutableExample(example).then(valid => {
      if (current) setVerified(valid)
    })
    return () => { current = false }
  }, [example])

  const show = lesson?.show
  useEffect(() => language ? show?.(language) : undefined, [language, show])

  // Leaving the section stops waiting for this example's run.
  const cancelRun = useRef<(() => void) | null>(null)
  useEffect(() => {
    cancelRun.current = running && runtime ? runtime.cancelRun : null
  })
  useEffect(() => () => cancelRun.current?.(), [])

  async function runLocally() {
    if (!lesson || !language) return
    setReplayed(false)
    setAttempted(true)
    setResult(null)
    setRunning(true)
    try {
      const results = await lesson.run(language, {
        code: draft.code,
        tests: [{ id: example.id, label: '', stdin: draft.stdin, expectedStdout: '' }],
        outputLabel: '',
      })
      const outcome = results?.[0]
      setResult(outcome && localResultStatus(outcome) !== 'disconnected' ? outcome : null)
    } finally {
      setRunning(false)
    }
  }

  function replay() {
    setAttempted(false)
    setReplayed(true)
  }

  function updateDraft(next: ExampleDraft) {
    if (next.code === original.code && next.stdin === original.stdin) lesson?.drafts.delete(draftKey)
    else lesson?.drafts.set(draftKey, next)
    setDraft(next)
    setResult(null)
  }

  function reset() {
    updateDraft(original)
    codeField.current?.focus()
  }

  const edited = draft.code !== original.code || draft.stdin !== original.stdin
  const showStdin = original.stdin !== '' || draft.stdin !== '' || readsStdin(example.language, draft.code)
  const canReplay = verified === true && example.output !== null
  const canRun = ready ? !lesson?.busy && draft.code.trim() !== '' : canReplay && !checking
  const failure = !ready && attempted && status !== 'idle' && !checking ? status :
    ready && result && result.status.id !== 3 ? localResultStatus(result) : null
  return <section className="lh-exec-example" aria-label={t('lesson_example.label', { id: example.id })}>
    <div className="lh-exec-header">
      <strong>{title || example.language}</strong>
      <span>{t('lesson_example.recorded_runtime', { version: example.runtimeVersion })}</span>
    </div>
    {ready ? <>
      <label>
        {t('lesson_example.source')}
        <span className="lh-exec-editor">
          <span className="lh-exec-paint" aria-hidden="true"><ColoredSource source={draft.code} language={example.language} /></span>
          <textarea ref={codeField} rows={draft.code.split('\n').length} value={draft.code} readOnly={running}
            spellCheck={false} autoCapitalize="off"
            onChange={event => updateDraft({ ...draft, code: event.target.value })} />
        </span>
      </label>
      {showStdin && <label>
        {t('lesson_example.stdin')}
        <textarea rows={draft.stdin.split('\n').length} value={draft.stdin} readOnly={running}
          spellCheck={false} autoCapitalize="off"
          onChange={event => updateDraft({ ...draft, stdin: event.target.value })} />
      </label>}
    </> : <>
      {source === example.source
        ? <OriginalText label={t('lesson_example.source')} text={source} language={example.language} />
        // `bash` frames a terminal command. An example is a script, framed like other program code.
        : <AnnotatedCode source={example.source} language={example.language === 'bash' ? 'sh' : example.language} copy />}
      {example.stdin !== '' && <OriginalText label={t('lesson_example.stdin')} text={example.stdin} />}
    </>}
    <div className="lh-exec-actions">
      <button type="button" className="lh-exec-run" disabled={!canRun} onClick={ready ? runLocally : replay}>
        {t('lesson_example.run')}
      </button>
      <span className="lh-exec-status">
        {t(running ? 'local_judge0.running' :
          ready ? 'lesson_example.runs_here' :
          checking ? 'local_judge0.checking' :
          verified === false ? 'lesson_example.invalid' :
          example.output === null ? 'lesson_example.unrecorded' : 'lesson_example.shows_recording')}
      </span>
      {ready && edited && !running && <button type="button" className="lh-exec-reset" onClick={reset}>
        {t('lesson_example.reset')}
      </button>}
    </div>
    {!ready && edited && <p className="lh-exec-status">{t('lesson_example.draft_kept')}</p>}
    <div className="lh-exec-result" role="status">
      {failure && <p>{t(`local_judge0.${failure}`)}</p>}
      {!ready && replayed && <div className="lh-exec-recorded">
        <strong>{t('lesson_example.recorded_output')}</strong>
        <ExampleOutput text={example.output || t('local_judge0.empty_output')} />
      </div>}
      {ready && result && <div className="lh-exec-local">
        <strong>{t('lesson_example.local_output')}</strong>
        <ExampleOutput text={result.actual_stdout || t('local_judge0.empty_output')} />
        {result.stderr && <ExampleOutput text={result.stderr} />}
        {result.compile_output && <ExampleOutput text={result.compile_output} />}
      </div>}
    </div>
  </section>
}
