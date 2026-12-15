import { OverlayShell } from './OverlayShell'
import SettingsView from './SettingsView'

interface SettingsOverlayProps {
  onClose: () => void
}

export function SettingsOverlay({ onClose }: SettingsOverlayProps) {
  return (
    <OverlayShell
      label="系统设置"
      placement="center"
      panelClassName="g-overlay-settings"
      onClose={onClose}
    >
      <div className="g-overlay-head">
        <div className="g-overlay-title">
          <p className="eyebrow">工具</p>
          <strong>系统设置</strong>
          <span className="muted">本地存储位置与 AI 模型提供方</span>
        </div>
        <button
          type="button"
          className="g-overlay-close"
          onClick={onClose}
          aria-label="关闭系统设置"
          data-autofocus
        >
          关闭 <span aria-hidden="true">✕</span>
        </button>
      </div>
      <div className="g-overlay-body g-settings-body">
        <SettingsView />
      </div>
    </OverlayShell>
  )
}
