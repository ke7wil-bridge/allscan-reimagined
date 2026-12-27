import { createContext, useContext, useEffect, useRef, useState } from 'react'
import { fetchAsrUpdateJob, queueAsrRollback, queueAsrUpdate, type UpdateJob, type UpdateOffer } from './allscanLive'

export const STORED_JOB = 'asrUpdateJobId.v1'
const terminal = (job: UpdateJob) => job.state === 'complete' || job.state === 'failed'

export function readJobId() {
  try { return window.localStorage.getItem(STORED_JOB) || '' } catch { return '' }
}

function writeJobId(jobId: string) {
  try {
    if (jobId) window.localStorage.setItem(STORED_JOB, jobId)
    else window.localStorage.removeItem(STORED_JOB)
  } catch { /* In-memory tracking still protects this tab. */ }
}

// Owned by RuntimeBootstrap, not the dialog: closing/reopening the UI must
// never discard the update guard or stop polling during service restarts.
export function useBrowserUpdateJobState() {
  const [jobId, setJobId] = useState(readJobId)
  const [job, setJob] = useState<UpdateJob | null>(null)
  const [terminalRevision, setTerminalRevision] = useState(0)
  const [queueing, setQueueing] = useState(false)
  const [connectionMessage, setConnectionMessage] = useState('')
  const queueInFlight = useRef(false)

  useEffect(() => {
    const sync = (event: StorageEvent) => {
      if (event.key !== STORED_JOB || !event.newValue) return
      setJob(null)
      setJobId(event.newValue)
    }
    window.addEventListener('storage', sync)
    return () => window.removeEventListener('storage', sync)
  }, [])

  useEffect(() => {
    if (!jobId) return
    let cancelled = false
    let timer: number | undefined
    const poll = async () => {
      try {
        const next = await fetchAsrUpdateJob(jobId)
        if (cancelled) return
        if (next.jobId !== jobId || typeof next.state !== 'string' || !next.state) {
          throw new Error('Invalid update job status.')
        }
        setJob(next)
        setConnectionMessage('')
        if (terminal(next)) {
          // Do not erase a newer job recorded by another tab.
          if (readJobId() === jobId) writeJobId('')
          setTerminalRevision(revision => revision + 1)
          setJobId('')
          return
        }
      } catch (cause) {
        if (cancelled) return
        // A failed request (including the first poll after reload) cannot
        // establish that installation or restoration has finished.
        const detail = cause instanceof Error ? cause.message : ''
        setConnectionMessage(
          'ASR is reconnecting. Update completion is not yet confirmed. ' +
          (detail ? 'Status: ' + detail + '. ' : '') +
          'If this persists, check System & Recovery.',
        )
      }
      if (!cancelled) timer = window.setTimeout(() => void poll(), 2500)
    }
    void poll()
    return () => { cancelled = true; window.clearTimeout(timer) }
  }, [jobId])

  const start = async (offer: UpdateOffer | 'rollback') => {
    if (queueInFlight.current || jobId || readJobId()) return
    queueInFlight.current = true
    setQueueing(true)
    setJob(null)
    setConnectionMessage('')
    try {
      const next = offer === 'rollback' ? await queueAsrRollback() : await queueAsrUpdate(offer)
      if (!next.jobId) throw new Error('Invalid update job ID.')
      writeJobId(next.jobId)
      setJobId(next.jobId)
      setJob(next)
    } finally {
      queueInFlight.current = false
      setQueueing(false)
    }
  }

  const clearFinished = () => {
    if (!jobId && job && terminal(job)) setJob(null)
  }

  return { job, jobId, connectionMessage, start, clearFinished, terminalRevision, running: queueing || Boolean(jobId) }
}

const BrowserUpdateJobContext = createContext<ReturnType<typeof useBrowserUpdateJobState> | null>(null)
export const BrowserUpdateJobProvider = BrowserUpdateJobContext.Provider
export function useBrowserUpdateJob() {
  const state = useContext(BrowserUpdateJobContext)
  if (!state) throw new Error('Browser update job provider is missing.')
  return state
}
