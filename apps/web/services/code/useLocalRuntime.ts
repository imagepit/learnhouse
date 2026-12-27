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

const disconnectEvent = 'learnhouse:local-judge0-disconnect'

export function useLocalRuntime(languageId: number | null) {
  const operation = useRef<AbortController | null>(null)
  const key = useRef<string | null>(null)
  const [connection, setConnection] = useState<{ languageId: number; status: LocalRuntimeStatus } | null>(null)
  const status = connection && connection.languageId === languageId ? connection.status : 'idle'

  useEffect(() => {
    if (languageId === null) return

    function resetConnection() {
      operation.current?.abort()
      operation.current = null
      key.current = null
      setConnection(null)
    }

    window.addEventListener(disconnectEvent, resetConnection)
    return () => {
      window.removeEventListener(disconnectEvent, resetConnection)
      resetConnection()
    }
  }, [languageId])

  /** Without a prompt, connects only when this tab already holds a key. */
  async function connect(prompt: string | null) {
    if (languageId === null || operation.current) return
    try {
      key.current = requestLocalJudge0Key(prompt)
    } catch (error) {
      if (prompt !== null) setConnection({ languageId, status: localRuntimeFailure(error) })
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
    forgetLocalJudge0Key()
    window.dispatchEvent(new Event(disconnectEvent))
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

  /** Stops waiting for the current run and keeps the connection. */
  function cancelRun() {
    if (status !== 'ready') return
    operation.current?.abort()
    operation.current = null
  }

  return { status, connect, disconnect, run, cancelRun }
}
