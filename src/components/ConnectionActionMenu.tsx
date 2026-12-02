import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { Check, ChevronDown } from 'lucide-react'

export default function ConnectionActionMenu<T extends string>({ options, value, disabled, onChange, triggerLabel, ariaLabel = "Connection action", menuLabel = "Connection actions" }: {
  options: readonly { value: T; label: string }[]
  value: T
  disabled: boolean
  onChange: (value: T) => void
  triggerLabel?: string
  ariaLabel?: string
  menuLabel?: string
}) {
  const [open, setOpen] = useState(false)
  const [previousDisabled, setPreviousDisabled] = useState(disabled)
  // A disabled menu must stay closed when permissions/busy state recover.
  // Adjust state with the prop transition instead of a cascading effect.
  if (previousDisabled !== disabled) {
    setPreviousDisabled(disabled)
    if (disabled) setOpen(false)
  }
  const rootRef = useRef<HTMLDivElement>(null)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const itemsRef = useRef<Array<HTMLButtonElement | null>>([])
  const selectedIndex = Math.max(0, options.findIndex(option => option.value === value))

  useEffect(() => {
    if (!open) return
    itemsRef.current[selectedIndex]?.focus()
    const outside = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false)
    }
    document.addEventListener('pointerdown', outside)
    return () => document.removeEventListener('pointerdown', outside)
  }, [open, selectedIndex])

  function close() {
    setOpen(false)
    triggerRef.current?.focus()
  }

  function handleKey(event: KeyboardEvent<HTMLDivElement>) {
    if (!open) return
    const index = itemsRef.current.findIndex(item => item === document.activeElement)
    if (event.key === 'Escape') {
      event.preventDefault()
      event.stopPropagation()
      close()
      return
    }
    const next = event.key === 'ArrowDown' ? (index + 1) % options.length
      : event.key === 'ArrowUp' ? (index - 1 + options.length) % options.length
      : event.key === 'Home' ? 0 : event.key === 'End' ? options.length - 1 : -1
    if (next >= 0) {
      event.preventDefault()
      itemsRef.current[next]?.focus()
    }
  }

  return (
    <div ref={rootRef} className="allscan-connection-action-menu" onKeyDown={handleKey}
      onBlur={event => {
        if (!event.currentTarget.contains(event.relatedTarget as Node)) setOpen(false)
      }}>
      <button ref={triggerRef} type="button" className="allscan-action-button allscan-connection-action-trigger"
        aria-label={ariaLabel} aria-haspopup="menu" aria-expanded={open}
        disabled={disabled} onClick={() => setOpen(current => !current)}
        onKeyDown={event => {
          if (!open && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
            event.preventDefault()
            setOpen(true)
          }
        }}>
        <span>{triggerLabel ?? options[selectedIndex]?.label}</span><ChevronDown aria-hidden="true" />
      </button>
      {open && !disabled ? (
        <div className="allscan-connection-action-options" role="menu" aria-label={menuLabel}>
          {options.map((option, index) => (
            <button key={option.value} ref={element => { itemsRef.current[index] = element }}
              type="button" role="menuitemradio" aria-checked={option.value === value}
              tabIndex={-1} onClick={() => { onChange(option.value); close() }}>
              <span className="allscan-connection-action-check">{option.value === value ? <Check aria-hidden="true" /> : null}</span>
              <span>{option.label}</span>
            </button>
          ))}
        </div>
      ) : null}
    </div>
  )
}
