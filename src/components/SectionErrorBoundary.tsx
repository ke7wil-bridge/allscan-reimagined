import { Component, type ErrorInfo, type ReactNode } from 'react'

type Props = {
  // Plain-language name of the section, shown in the fallback message.
  section: string
  onClose?: () => void
  children: ReactNode
}

type State = { failed: boolean }

// Contains a render error to one section so a bad API response cannot blank
// the whole dashboard (#590). The pre-release gate checks this stays wired in.
export default class SectionErrorBoundary extends Component<Props, State> {
  state: State = { failed: false }

  static getDerivedStateFromError(): State {
    return { failed: true }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error(`ASR: ${this.props.section} failed to render`, error, info.componentStack)
  }

  render() {
    if (!this.state.failed) return this.props.children
    return (
      <div role="alert" className="asr-section-error" style={{
        margin: '12px auto', maxWidth: 420, padding: '12px 16px', borderRadius: 8,
        border: '1px solid #b45309', background: '#fff7ed', color: '#7c2d12', textAlign: 'center',
        position: this.props.onClose ? 'fixed' : undefined, left: 0, right: 0, top: this.props.onClose ? '20%' : undefined, zIndex: 1000,
      }}>
        <p style={{ margin: '0 0 8px' }}>{this.props.section} couldn't load. Try refreshing the page.</p>
        <button type="button" onClick={() => window.location.reload()}>Refresh</button>
        {this.props.onClose ? <button type="button" style={{ marginLeft: 8 }} onClick={this.props.onClose}>Close</button> : null}
      </div>
    )
  }
}
