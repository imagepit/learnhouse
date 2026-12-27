'use client'

import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { LOCAL_PYTHON_LANGUAGE_ID, LOCAL_TYPESCRIPT_LANGUAGE_ID } from '@services/code/localJudge0'
import { useLocalRuntime } from '@services/code/useLocalRuntime'

type Runtime = ReturnType<typeof useLocalRuntime>
type LocalLanguage = 'typescript' | 'python'
export type ExampleDraft = { code: string; stdin: string }

type Lesson = {
  runtimes: Record<LocalLanguage, Runtime>
  /** Edits last as long as the lesson is open. */
  drafts: Map<string, ExampleDraft>
  /** Languages of the examples on screen, one entry per example. */
  shown: readonly LocalLanguage[]
  show: (language: LocalLanguage) => () => void
  /** One example runs at a time. */
  busy: boolean
  run: (language: LocalLanguage, execution: Parameters<Runtime['run']>[0]) => ReturnType<Runtime['run']>
}

export const LessonRuntime = createContext<Lesson | null>(null)

export function isLocalExample(language: string): language is LocalLanguage {
  return language === 'typescript' || language === 'python'
}

/** Shares one local Judge0 connection between all examples in a lesson. */
export function LessonRuntimeProvider({ children }: { children: ReactNode }) {
  const typescript = useLocalRuntime(LOCAL_TYPESCRIPT_LANGUAGE_ID)
  const python = useLocalRuntime(LOCAL_PYTHON_LANGUAGE_ID)
  const runtimes = { typescript, python }
  const [drafts] = useState(() => new Map<string, ExampleDraft>())
  const [shown, setShown] = useState<readonly LocalLanguage[]>([])
  const [busy, setBusy] = useState(false)

  const show = useCallback((language: LocalLanguage) => {
    setShown(languages => [...languages, language])
    return () => setShown(languages => languages.filter((_, index) => index !== languages.indexOf(language)))
  }, [])

  // A key kept in this tab reconnects each lesson. Nothing is sent without one.
  useEffect(() => {
    for (const language of shown) {
      const runtime = { typescript, python }[language]
      if (runtime.status === 'idle') void runtime.connect(null)
    }
  }, [shown, typescript, python])

  async function run(language: LocalLanguage, execution: Parameters<Runtime['run']>[0]) {
    setBusy(true)
    try {
      return await runtimes[language].run(execution)
    } finally {
      setBusy(false)
    }
  }

  return <LessonRuntime.Provider value={{ runtimes, drafts, shown, show, busy, run }}>
    {children}
  </LessonRuntime.Provider>
}

/** The only place in a lesson to connect or disconnect. */
export function LessonRuntimeBar() {
  const { t } = useTranslation()
  const lesson = useContext(LessonRuntime)
  if (!lesson?.shown.length) return null

  const runtimes = [...new Set(lesson.shown)].map(language => lesson.runtimes[language])
  const status = runtimes.find(runtime => runtime.status !== 'ready')?.status ?? 'ready'
  // A language that lost its connection can reconnect while another stays connected.
  const active = runtimes.filter(runtime => runtime.status === 'ready' || runtime.status === 'checking')
  const failed = runtimes.filter(runtime => !active.includes(runtime))
  const connected = active.length > 0 && failed.every(runtime => runtime.status === 'unsupported')

  function connect() {
    const [first, ...rest] = failed
    void first.connect(t('local_judge0.key_prompt'))
    for (const runtime of rest) void runtime.connect(null)
  }

  return <div className="lh-lesson-runtime" data-ready={status === 'ready'}>
    <span role="status">
      {t(status === 'idle' ? 'lesson_example.offline' :
        status === 'ready' ? 'lesson_example.connected' : `local_judge0.${status}`)}
    </span>
    <button type="button" onClick={connected ? runtimes[0].disconnect : connect}>
      {t(connected ? 'local_judge0.disconnect' : 'local_judge0.connect')}
    </button>
  </div>
}
