import { useEffect, useRef, useState } from 'react'
import {
  checkLocalRuntime,
  forgetLocalJudge0Key,
  localRuntimeFailure,
  requestLocalJudge0Key,
  runLocalCode,
  type LocalExecution,
  type LocalRuntimeStatus,
} from './localJudge0'

export function useLocalRuntime(languageId: number | null) {
  const operation = useRef<AbortController | null>(null)
  const key = useRef<string | null>(null)
  const [connection, setConnection] = useState<{ languageId: number; status: LocalRuntimeStatus } | null>(null)
  const status = connection && connection.languageId === languageId ? connection.status : 'idle'

  useEffect(() => () => {
    operation.current?.abort()
    operation.current = null
    key.current = null
    setConnection(null)
  }, [languageId])

  async function connect(prompt: string) {
    if (languageId === null || operation.current) return
    try {
      key.current = requestLocalJudge0Key(prompt)
    } catch (error) {
      setConnection({ languageId, status: localRuntimeFailure(error) })
      return
    }
    if (!key.current) return

    const controller = new AbortController()
    operation.current = controller
    setConnection({ languageId, status: 'checking' })
    const status = await checkLocalRuntime(languageId, key.current, controller.signal)
    if (controller.signal.aborted) return
    operation.current = null
    if (status !== 'ready') key.current = null
    setConnection({ languageId, status })
  }

  function disconnect() {
    operation.current?.abort()
    operation.current = null
    key.current = null
    forgetLocalJudge0Key()
    setConnection(null)
  }

  async function run(execution: Omit<LocalExecution, 'key'>) {
    if (languageId === null || status !== 'ready' || !key.current || operation.current) return null
    const controller = new AbortController()
    operation.current = controller
    try {
      const results = await runLocalCode(languageId, { ...execution, key: key.current }, controller.signal)
      if (controller.signal.aborted) return null
      if (results.some(result => result.status.id === 13 || result.status.id === 14)) {
        key.current = null
        setConnection({ languageId, status: 'disconnected' })
      }
      return results
    } catch (error) {
      if (!controller.signal.aborted) {
        key.current = null
        setConnection({ languageId, status: localRuntimeFailure(error) })
      }
      return null
    } finally {
      if (operation.current === controller) operation.current = null
    }
  }

  return { status, connect, disconnect, run }
}
