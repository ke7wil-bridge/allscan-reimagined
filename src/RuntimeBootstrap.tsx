import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import App from './App.tsx'
import { BrowserUpdateJobProvider, readJobId, useBrowserUpdateJobState } from './lib/browserUpdateJob'
import {
  ASR_BUILD_VERSION_LABEL,
  bridgeConfigSignature,
  defaultRuntimeConfig,
  fetchRuntimeConfig,
  type RuntimeConfig,
} from './lib/allscanLive'

export default function RuntimeBootstrap() {
  const updateJob = useBrowserUpdateJobState()
  const [config, setConfig] = useState<RuntimeConfig>(defaultRuntimeConfig)
  const [attempted, setAttempted] = useState(false)
  const [verified, setVerified] = useState(false)
  const [checkedRevision, setCheckedRevision] = useState(0)
  const [installedVersion, setInstalledVersion] = useState('')
  const inFlight = useRef(false)
  const lastCheck = useRef(0)

  const checkRuntime = useCallback(async (force = false) => {
    if (inFlight.current || (!force && Date.now() - lastCheck.current < 15_000)) return
    inFlight.current = true
    lastCheck.current = Date.now()
    try {
      const next = await fetchRuntimeConfig()
      setInstalledVersion(next.versionLabel)
      setCheckedRevision(updateJob.terminalRevision)
      if (!verified) {
        setConfig(next)
        setVerified(true)
      } else {
        // A bridge removed or edited in Settings must not linger as a card,
        // connection label or diagnostics row in a dashboard tab left open.
        setConfig((current) => bridgeConfigSignature(current) === bridgeConfigSignature(next) ? current : next)
      }
    } catch {
      // Keep recovery/setup usable and retry when the tab becomes active.
    } finally {
      setAttempted(true)
      inFlight.current = false
    }
  }, [verified, updateJob.terminalRevision])

  useEffect(() => {
    const initial = window.setTimeout(() => { void checkRuntime(true) }, 0)
    const retry = verified && checkedRevision === updateJob.terminalRevision ? undefined : window.setInterval(() => { void checkRuntime(true) }, 5_000)
    const onFocus = () => { void checkRuntime() }
    const onVisibility = () => { if (document.visibilityState === 'visible') void checkRuntime() }
    window.addEventListener('focus', onFocus)
    window.addEventListener('pageshow', onFocus)
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      window.clearTimeout(initial)
      if (retry !== undefined) window.clearInterval(retry)
      window.removeEventListener('focus', onFocus)
      window.removeEventListener('pageshow', onFocus)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [checkRuntime, verified, checkedRevision, updateJob.running, updateJob.terminalRevision])

  const bridgeSignature = useMemo(() => bridgeConfigSignature(config), [config])
  const displayConfig = useMemo(() => ({
    ...config,
    versionLabel: verified ? ASR_BUILD_VERSION_LABEL : defaultRuntimeConfig.versionLabel,
  }), [config, verified])
  const refreshRequired = !updateJob.running && checkedRevision === updateJob.terminalRevision && verified && installedVersion !== '' && installedVersion !== ASR_BUILD_VERSION_LABEL

  function refreshPage() {
    if (!refreshRequired || readJobId()) return
    const url = new URL(window.location.href)
    url.searchParams.set('asr-refresh', String(Date.now()))
    window.location.replace(url.toString())
  }

  return <BrowserUpdateJobProvider value={updateJob}>
    {refreshRequired ? <div className="allscan-version-refresh" role="alert">
      <span>This tab is running {ASR_BUILD_VERSION_LABEL}; the node has {installedVersion}.</span>
      <button type="button" onClick={refreshPage}>Refresh now</button>
    </div> : null}
    {attempted ? <App key={`${displayConfig.node}:${displayConfig.versionLabel}:${bridgeSignature}`} config={displayConfig} /> : null}
  </BrowserUpdateJobProvider>
}
