import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import './node-diagnostics.css'
import RuntimeBootstrap from './RuntimeBootstrap.tsx'
import SectionErrorBoundary from './components/SectionErrorBoundary.tsx'
import AssistantEmbedLazy from './components/AssistantEmbedLazy.tsx'

// Settings > My Account shows the ASR Assist settings in a frame at /asr/?assistant=embed (no dashboard).
const assistantEmbed = new URLSearchParams(window.location.search).get('assistant') === 'embed'
if (assistantEmbed) document.documentElement.setAttribute('data-asr-assistant-embed', '')

createRoot(document.getElementById('root')!).render(
  assistantEmbed ? <StrictMode><AssistantEmbedLazy /></StrictMode> :
  <StrictMode>
    <SectionErrorBoundary section="The dashboard">
      <RuntimeBootstrap />
    </SectionErrorBoundary>
  </StrictMode>,
  )
