import type { ImportState } from '../types'
import { statusLabel } from '../format'

export function StatusBadge({ status }: { status: ImportState }) {
  return (
    <span className={`status-badge status-${status}`} role="status">
      <span className="status-dot" aria-hidden="true" />
      {statusLabel(status)}
    </span>
  )
}

export function Spinner({ label = '加载中' }: { label?: string }) {
  return (
    <span className="inline-spinner" role="status">
      <span className="spinner" aria-hidden="true" />
      {label}
    </span>
  )
}
