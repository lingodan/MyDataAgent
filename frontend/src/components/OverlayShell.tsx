import { useEffect, useRef, type ReactNode } from 'react'

interface OverlayShellProps {
  label: string
  placement?: 'right' | 'center'
  panelClassName?: string
  onClose: () => void
  children: ReactNode
}

export function OverlayShell({
  label,
  placement = 'right',
  panelClassName = '',
  onClose,
  children,
}: OverlayShellProps) {
  const panelRef = useRef<HTMLDivElement | null>(null)
  const onCloseRef = useRef(onClose)
  onCloseRef.current = onClose

  useEffect(() => {
    const previousFocus =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null
    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        onCloseRef.current()
      }
    }
    window.addEventListener('keydown', handleKeyDown)

    const panel = panelRef.current
    const target =
      panel?.querySelector<HTMLElement>('[data-autofocus]') ?? panel
    target?.focus()

    return () => {
      window.removeEventListener('keydown', handleKeyDown)
      document.body.style.overflow = previousOverflow
      if (previousFocus && previousFocus.isConnected) {
        previousFocus.focus()
      }
    }
  }, [])

  return (
    <div
      className={`g-overlay g-overlay-${placement}`}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <div
        ref={panelRef}
        className={`g-overlay-panel ${panelClassName}`.trim()}
        role="dialog"
        aria-modal="true"
        aria-label={label}
        tabIndex={-1}
      >
        {children}
      </div>
    </div>
  )
}
