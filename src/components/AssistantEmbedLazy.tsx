import { lazy, Suspense } from 'react'

const AssistantEmbed = lazy(() => import('./AssistantEmbed'))

/** Loads the Settings-page version of the ASR Assist settings only when that page is opened. */
export default function AssistantEmbedLazy() {
  return <Suspense fallback={null}><AssistantEmbed /></Suspense>
}
