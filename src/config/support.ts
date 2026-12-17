export const SUPPORT_ASR_URL = 'https://paypal.me/jdjcaz' as const

// Public URL of the central ASR Support & Feedback service. It holds no
// credentials; the service files public GitHub issues on ASR's behalf. A build-time
// VITE_ASR_SUPPORT_ENDPOINT or an installed support-config.json overrides it.
export const SUPPORT_FEEDBACK_ENDPOINT = 'https://asr-support.ke7wil.workers.dev/' as const
