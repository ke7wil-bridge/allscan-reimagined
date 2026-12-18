// Plain-language steps for the browser updater (#629). Each step covers the
// updater states that belong to it; native and container installs share them.
export const UPDATE_STEPS: ReadonlyArray<{ label: string; states: readonly string[] }> = [
  { label: 'Get ready', states: ['queued', 'preflight'] },
  { label: 'Download', states: ['downloading'] },
  { label: 'Check the download', states: ['verifying'] },
  { label: 'Prepare the install', states: ['staging', 'building'] },
  { label: 'Back up', states: ['backup', 'authority-stopping'] },
  { label: 'Install', states: ['installing', 'authority-restoring'] },
  { label: 'Test', states: ['health'] },
]

export function updateStepIndex(state: string) {
  if (state === 'complete') return UPDATE_STEPS.length
  return UPDATE_STEPS.findIndex((step) => step.states.includes(state))
}

// Job IDs begin with the UTC start time: YYYYMMDD-HHMMSS-xxxxxxxx.
export function jobStartedAt(jobId: string) {
  const match = /^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})-[0-9a-f]{8}$/.exec(jobId)
  if (!match) return null
  const [, y, mo, d, h, mi, s] = match.map(Number)
  return Date.UTC(y, mo - 1, d, h, mi, s)
}

export function formatElapsed(ms: number) {
  const total = Math.floor(ms / 1000)
  const minutes = Math.floor(total / 60)
  const seconds = String(total % 60).padStart(2, '0')
  return `${minutes}:${seconds}`
}
