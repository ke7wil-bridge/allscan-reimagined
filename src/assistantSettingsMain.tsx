import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import AssistantEmbed from './components/AssistantEmbed.tsx'

// Settings > ASR Assist (a PHP Settings page) mounts the assistant settings here, inline in the page.
const root = document.getElementById('asr-assistant-root')
if (root) createRoot(root).render(<StrictMode><AssistantEmbed /></StrictMode>)
