import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import './node-diagnostics.css'
import RuntimeBootstrap from './RuntimeBootstrap.tsx'
import SectionErrorBoundary from './components/SectionErrorBoundary.tsx'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <SectionErrorBoundary section="The dashboard">
      <RuntimeBootstrap />
    </SectionErrorBoundary>
  </StrictMode>,
  )
