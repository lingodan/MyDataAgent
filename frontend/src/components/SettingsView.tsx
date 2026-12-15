import { useCallback, useEffect, useMemo, useState } from 'react'
import './SettingsView.css'

type ProviderKind = 'deepseek' | 'minimax' | 'custom'

interface ParquetSettings {
  currentDir: string
  defaultDir: string
  selectedBaseDir: string | null
  usingDefault: boolean
  writable: boolean
  message: string | null
}

interface AiProviderStatus {
  id: string
  label: string
  kind: string
  model: string
  baseUrl: string
  available: boolean
  hasApiKey: boolean
  source: string
}

interface AiOverrideStatus {
  enabled: boolean
  provider: string
  providerId: string
  label: string
  baseUrl: string | null
  model: string | null
  hasApiKey: boolean
  apiKeyMasked: string | null
  defaultProvider: string | null
}

interface AiSettings {
  enabled: boolean
  defaultProvider: string | null
  providers: AiProviderStatus[]
  overrideEnabled: boolean
  override: AiOverrideStatus | null
  tomlConfigured: boolean
  message: string | null
  privacyNotes: string[]
}

interface SystemSettings {
  parquet: ParquetSettings
  ai: AiSettings
}

interface ErrorBody {
  message?: string
}

const PROVIDER_PRESETS: Record<
  ProviderKind,
  { label: string; baseUrl: string; model: string }
> = {
  deepseek: {
    label: 'DeepSeek',
    baseUrl: 'https://api.deepseek.com',
    model: 'deepseek-flash',
  },
  minimax: {
    label: 'MiniMax',
    baseUrl: 'https://api.minimax.io/v1',
    model: 'MiniMax-M3.1-Flash',
  },
  custom: {
    label: '自定义 OpenAI 兼容服务',
    baseUrl: '',
    model: '',
  },
}

const PRIVACY_FALLBACK = [
  '自然语言生成 SQL 仅发送问题与 dataset_N 合成别名、字段名及 DuckDB 类型；不发送数据集名称、文件名或行内容。',
  'AI 分析与人员报告仅发送问题及本地计算的聚合统计证据；不发送原始行、ID/标识符、姓名、联系方式或文本原文。',
  '保存设置或停用覆盖不会自动调用任何模型；只有用户主动预览或生成时才会发起网络请求。',
  '界面覆盖不会修改 TOML 配置；停用或清除覆盖后立即恢复原有 TOML 配置。',
]

class SettingsError extends Error {
  status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'SettingsError'
    this.status = status
  }
}

async function settingsRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, { cache: 'no-store', ...init })
  if (!response.ok) {
    let message = `请求失败（HTTP ${response.status}）`
    try {
      const text = await response.text()
      if (text) {
        try {
          const parsed = JSON.parse(text) as ErrorBody
          if (parsed && typeof parsed.message === 'string' && parsed.message) {
            message = parsed.message
          }
        } catch {
          // Server error bodies are normally JSON; keep the generic status text.
        }
      }
    } catch {
      // Keep the fallback message.
    }
    throw new SettingsError(response.status, message)
  }
  return (await response.json()) as T
}

function jsonInit(method: 'PUT' | 'POST' | 'DELETE', body?: unknown): RequestInit {
  if (body === undefined) {
    return { method }
  }
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }
}

function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message) return error.message
  return '操作失败，请稍后重试'
}

function isProviderKind(value: string): value is ProviderKind {
  return value === 'deepseek' || value === 'minimax' || value === 'custom'
}

export default function SettingsView() {
  const [settings, setSettings] = useState<SystemSettings | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)

  const [parquetInput, setParquetInput] = useState('')
  const [parquetBusy, setParquetBusy] = useState(false)
  const [parquetError, setParquetError] = useState<string | null>(null)
  const [parquetSuccess, setParquetSuccess] = useState<string | null>(null)

  const [providerKind, setProviderKind] = useState<ProviderKind>('deepseek')
  const [providerId, setProviderId] = useState('custom')
  const [baseUrl, setBaseUrl] = useState(PROVIDER_PRESETS.deepseek.baseUrl)
  const [modelName, setModelName] = useState(PROVIDER_PRESETS.deepseek.model)
  const [apiKey, setApiKey] = useState('')
  const [defaultProvider, setDefaultProvider] = useState('deepseek')
  const [aiBusy, setAiBusy] = useState(false)
  const [aiError, setAiError] = useState<string | null>(null)
  const [aiSuccess, setAiSuccess] = useState<string | null>(null)

  const applyAiForm = useCallback((ai: AiSettings) => {
    const override = ai.override
    if (override) {
      const kind: ProviderKind = isProviderKind(override.provider)
        ? override.provider
        : 'custom'
      setProviderKind(kind)
      setProviderId(override.providerId || (kind === 'custom' ? 'custom' : kind))
      setBaseUrl(
        override.baseUrl || (kind === 'custom' ? '' : PROVIDER_PRESETS[kind].baseUrl),
      )
      setModelName(
        override.model || (kind === 'custom' ? '' : PROVIDER_PRESETS[kind].model),
      )
      setDefaultProvider(
        override.defaultProvider ||
          ai.defaultProvider ||
          override.providerId ||
          kind,
      )
      setApiKey('')
      return
    }
    const preferred = ai.providers.find(
      (item) => item.id === ai.defaultProvider,
    )
    const kind: ProviderKind =
      preferred && isProviderKind(preferred.kind) ? preferred.kind : 'deepseek'
    setProviderKind(kind)
    setProviderId(kind === 'custom' ? preferred?.id || 'custom' : kind)
    setBaseUrl(PROVIDER_PRESETS[kind].baseUrl)
    setModelName(
      preferred && kind !== 'custom'
        ? preferred.model || PROVIDER_PRESETS[kind].model
        : PROVIDER_PRESETS[kind].model,
    )
    setDefaultProvider(ai.defaultProvider || kind)
    setApiKey('')
  }, [])

  const loadSettings = useCallback(async () => {
    setLoading(true)
    setLoadError(null)
    try {
      const next = await settingsRequest<SystemSettings>('/api/settings')
      setSettings(next)
      setParquetInput(next.parquet.selectedBaseDir ?? next.parquet.defaultDir)
      applyAiForm(next.ai)
    } catch (error) {
      setLoadError(errorMessage(error))
    } finally {
      setLoading(false)
    }
  }, [applyAiForm])

  useEffect(() => {
    void loadSettings()
  }, [loadSettings])

  const computedProviderId =
    providerKind === 'custom' ? providerId.trim() || 'custom' : providerKind

  const defaultProviderOptions = useMemo(() => {
    const entries: Array<{ id: string; label: string }> = []
    const seen = new Set<string>()
    if (settings) {
      for (const item of settings.ai.providers) {
        if (seen.has(item.id)) continue
        seen.add(item.id)
        const sourceLabel = item.source === 'ui' ? '界面覆盖' : 'TOML'
        entries.push({
          id: item.id,
          label: `${item.label} · ${item.id}（${sourceLabel}）`,
        })
      }
    }
    if (!seen.has(computedProviderId)) {
      seen.add(computedProviderId)
      entries.push({
        id: computedProviderId,
        label:
          providerKind === 'custom'
            ? `自定义 · ${computedProviderId}（待保存）`
            : `${PROVIDER_PRESETS[providerKind].label}（待保存）`,
      })
    }
    return entries
  }, [computedProviderId, providerKind, settings])

  const handleProviderChange = (next: ProviderKind) => {
    const previousKind = providerKind
    const previousPreset = PROVIDER_PRESETS[previousKind]
    const nextPreset = PROVIDER_PRESETS[next]
    setProviderKind(next)
    if (next !== 'custom') {
      if (!baseUrl.trim() || baseUrl.trim() === previousPreset.baseUrl) {
        setBaseUrl(nextPreset.baseUrl)
      }
      if (!modelName.trim() || modelName.trim() === previousPreset.model) {
        setModelName(nextPreset.model)
      }
      setProviderId(next)
      if (!defaultProvider || defaultProvider === previousKind) {
        setDefaultProvider(next)
      }
    } else {
      if (!baseUrl.trim() || baseUrl.trim() === previousPreset.baseUrl) {
        setBaseUrl('')
      }
      if (!modelName.trim() || modelName.trim() === previousPreset.model) {
        setModelName('')
      }
      if (!providerId.trim() || providerId === previousKind) {
        setProviderId('custom')
      }
      if (!defaultProvider || defaultProvider === previousKind) {
        setDefaultProvider('custom')
      }
    }
    setAiError(null)
    setAiSuccess(null)
  }

  const saveParquet = async () => {
    const directory = parquetInput.trim()
    if (!directory) {
      setParquetError('请输入 Parquet 目录的绝对路径')
      setParquetSuccess(null)
      return
    }
    setParquetBusy(true)
    setParquetError(null)
    setParquetSuccess(null)
    try {
      const updated = await settingsRequest<ParquetSettings>(
        '/api/settings/parquet',
        jsonInit('PUT', { directory }),
      )
      setSettings((previous) =>
        previous ? { ...previous, parquet: updated } : previous,
      )
      setParquetInput(updated.selectedBaseDir ?? updated.defaultDir)
      setParquetSuccess('已保存新的 Parquet 目录，新导入与查询保存将写入该位置。')
    } catch (error) {
      setParquetError(errorMessage(error))
    } finally {
      setParquetBusy(false)
    }
  }

  const resetParquet = async () => {
    setParquetBusy(true)
    setParquetError(null)
    setParquetSuccess(null)
    try {
      const updated = await settingsRequest<ParquetSettings>(
        '/api/settings/parquet/reset',
        jsonInit('POST'),
      )
      setSettings((previous) =>
        previous ? { ...previous, parquet: updated } : previous,
      )
      setParquetInput(updated.defaultDir)
      setParquetSuccess('已恢复默认 Parquet 目录；历史位置的数据仍可读取。')
    } catch (error) {
      setParquetError(errorMessage(error))
    } finally {
      setParquetBusy(false)
    }
  }

  const applyAiResponse = useCallback(
    (ai: AiSettings, keepForm: boolean) => {
      setSettings((previous) => (previous ? { ...previous, ai } : previous))
      if (keepForm) {
        setApiKey('')
      } else {
        applyAiForm(ai)
      }
    },
    [applyAiForm],
  )

  const saveAi = async () => {
    if (!baseUrl.trim()) {
      setAiError('请输入模型接口 Base URL')
      setAiSuccess(null)
      return
    }
    if (!modelName.trim()) {
      setAiError('请输入模型名称')
      setAiSuccess(null)
      return
    }
    setAiBusy(true)
    setAiError(null)
    setAiSuccess(null)
    const payload: Record<string, unknown> = {
      enabled: true,
      provider: providerKind,
      providerId: computedProviderId,
      baseUrl: baseUrl.trim(),
      model: modelName.trim(),
      defaultProvider: defaultProvider || computedProviderId,
    }
    if (apiKey.trim()) {
      payload.apiKey = apiKey.trim()
    }
    try {
      const updated = await settingsRequest<AiSettings>(
        '/api/settings/ai',
        jsonInit('PUT', payload),
      )
      applyAiResponse(updated, true)
      setDefaultProvider(
        updated.override?.defaultProvider ||
          updated.defaultProvider ||
          computedProviderId,
      )
      setAiSuccess(
        'AI 工具配置已保存并立即生效（NL-to-SQL、AI 分析与人员报告），不会自动调用模型。',
      )
    } catch (error) {
      setAiError(errorMessage(error))
    } finally {
      setAiBusy(false)
    }
  }

  const disableAiOverride = async () => {
    setAiBusy(true)
    setAiError(null)
    setAiSuccess(null)
    try {
      const updated = await settingsRequest<AiSettings>(
        '/api/settings/ai/disable',
        jsonInit('POST'),
      )
      applyAiResponse(updated, false)
      setAiSuccess('界面覆盖已停用，当前使用原有 TOML 配置（TOML 未被修改）。')
    } catch (error) {
      setAiError(errorMessage(error))
    } finally {
      setAiBusy(false)
    }
  }

  const clearAiOverride = async () => {
    setAiBusy(true)
    setAiError(null)
    setAiSuccess(null)
    try {
      const updated = await settingsRequest<AiSettings>(
        '/api/settings/ai',
        jsonInit('DELETE'),
      )
      applyAiResponse(updated, false)
      setAiSuccess('已清除本地界面覆盖与保存的 Key，当前恢复 TOML 配置。')
    } catch (error) {
      setAiError(errorMessage(error))
    } finally {
      setAiBusy(false)
    }
  }

  const clearAiKey = async () => {
    setAiBusy(true)
    setAiError(null)
    setAiSuccess(null)
    try {
      const updated = await settingsRequest<AiSettings>(
        '/api/settings/ai/key',
        jsonInit('DELETE'),
      )
      applyAiResponse(updated, true)
      setAiSuccess('已清除界面覆盖中保存的 API Key。')
    } catch (error) {
      setAiError(errorMessage(error))
    } finally {
      setAiBusy(false)
    }
  }

  if (loading && !settings) {
    return (
      <div className="settings-view">
        <div className="page-heading">
          <div>
            <p className="eyebrow">系统设置</p>
            <h2>本地存储与 AI 工具</h2>
          </div>
        </div>
        <div className="card settings-loading">正在读取设置…</div>
      </div>
    )
  }

  if (loadError && !settings) {
    return (
      <div className="settings-view">
        <div className="page-heading">
          <div>
            <p className="eyebrow">系统设置</p>
            <h2>本地存储与 AI 工具</h2>
          </div>
        </div>
        <div className="notice error" role="alert">
          <strong>读取设置失败</strong>
          <span>{loadError}</span>
          <button
            type="button"
            className="button ghost small"
            onClick={() => void loadSettings()}
          >
            重试
          </button>
        </div>
      </div>
    )
  }

  if (!settings) return null

  const parquet = settings.parquet
  const ai = settings.ai
  const override = ai.override
  const privacyNotes =
    ai.privacyNotes && ai.privacyNotes.length > 0
      ? ai.privacyNotes
      : PRIVACY_FALLBACK

  return (
    <div className="settings-view">
      <div className="page-heading">
        <div>
          <p className="eyebrow">系统设置</p>
          <h2>本地存储与 AI 工具</h2>
          <p className="muted">
            管理新数据的 Parquet 存放位置与本地 AI
            模型提供方。所有配置只保存在本机，保存设置不会自动发起任何网络请求。
          </p>
        </div>
        <div className="heading-actions">
          <span className={`pill ${parquet.writable ? 'success' : 'warning'}`}>
            Parquet {parquet.writable ? '目录可写' : '目录不可写'}
          </span>
          <span className={`pill ${ai.enabled ? 'success' : 'subtle'}`}>
            AI 工具 {ai.enabled ? '可用' : '未启用'}
          </span>
          <button
            type="button"
            className="button ghost small"
            onClick={() => void loadSettings()}
            disabled={loading}
          >
            {loading ? '刷新中…' : '刷新'}
          </button>
        </div>
      </div>

      {loadError && (
        <div className="notice error" role="alert">
          <strong>刷新设置失败</strong>
          <span>{loadError}</span>
        </div>
      )}

      <section className="card settings-card">
        <div className="section-heading">
          <div>
            <p className="eyebrow">存储</p>
            <h3>Parquet 数据目录</h3>
            <p className="muted">
              新导入的数据集与 SQL 查询保存结果会写入当前选定位置下的专用
              <code>K1-Data</code> 子目录。
            </p>
          </div>
          <span className="pill subtle">
            {parquet.usingDefault ? '默认位置' : '自定义位置'}
          </span>
        </div>

        <div className="settings-path-panel">
          <span className="settings-label">当前实际 Parquet 路径</span>
          <code className="settings-path">{parquet.currentDir}</code>
          {parquet.selectedBaseDir && (
            <span className="settings-path-note">
              用户所选基础目录：<code>{parquet.selectedBaseDir}</code>
              ，实际数据集位于其 <code>K1-Data/datasets/</code> 下。
            </span>
          )}
          <span className="settings-path-note">
            默认目录：<code>{parquet.defaultDir}</code>
            {parquet.message ? ` · ${parquet.message}` : ''}
          </span>
        </div>

        <div className="settings-form-grid">
          <label className="field settings-field-wide">
            <span>Parquet 基础目录（绝对路径）</span>
            <input
              value={parquetInput}
              onChange={(event) => setParquetInput(event.target.value)}
              placeholder={parquet.defaultDir}
              spellCheck={false}
              autoComplete="off"
              aria-describedby="parquet-path-hint"
            />
            <small id="parquet-path-hint" className="hint">
              支持 <code>~</code> 展开；目录必须可写。保存后应用只会在其中创建/使用
              <code>K1-Data</code> 专用子目录，不会把数据直接散落到所选目录根部。
            </small>
          </label>
        </div>

        {parquetError && (
          <div className="notice error" role="alert">
            <strong>保存 Parquet 目录失败</strong>
            <span>{parquetError}</span>
          </div>
        )}
        {parquetSuccess && (
          <div className="notice success" role="status">
            <strong>已保存</strong>
            <span>{parquetSuccess}</span>
          </div>
        )}

        <div className="form-actions settings-actions">
          <button
            type="button"
            className="button primary"
            onClick={() => void saveParquet()}
            disabled={parquetBusy}
          >
            {parquetBusy ? '保存中…' : '保存并切换写入位置'}
          </button>
          <button
            type="button"
            className="button ghost"
            onClick={() => void resetParquet()}
            disabled={parquetBusy || parquet.usingDefault}
          >
            恢复默认目录
          </button>
          <span className="muted">
            切换只影响之后的新导入与 SQL
            保存；已有数据集不会被移动或删除，历史位置仍保持可读。
          </span>
        </div>

        <div className="settings-explain">
          <h4>目录与暂存说明</h4>
          <ul>
            <li>
              新导入与 SQL 保存会路由到 <code>{'<所选目录>/K1-Data/datasets/<uuid>'}</code>
              ，每个数据集使用唯一目录，并原子发布。
            </li>
            <li>
              已存在的数据集（无论位于默认目录还是之前选择过的目录）都会保留原路径，
              切换位置、反复切换或重启服务后仍可查询，不会移动或删除旧数据。
            </li>
            <li>
              暂存文件只创建在应用自己的暂存子目录（默认
              <code>data_home/staging</code>，自定义位置为
              <code>K1-Data/.staging</code>）；跨文件系统发布也会先在目标文件系统内
              复制到应用自己的临时目录后再原子替换。
            </li>
            <li>
              应用不会清理用户所选目录及其中的其他文件，只清理自己的暂存临时内容。
              恢复默认仅移除“未来写入位置”偏好，不会删除任何历史目录或数据集。
            </li>
          </ul>
        </div>
      </section>

      <section className="card settings-card">
        <div className="section-heading">
          <div>
            <p className="eyebrow">AI 工具</p>
            <h3>模型提供方与本地覆盖</h3>
            <p className="muted">
              可配置 DeepSeek、MiniMax 或任意 OpenAI
              兼容服务。界面覆盖保存在本地私有目录，不修改原有 TOML 配置。
            </p>
          </div>
          <div className="settings-badges">
            <span className={`pill ${ai.overrideEnabled ? 'warning' : 'subtle'}`}>
              界面覆盖{ai.overrideEnabled ? '已启用' : '未启用'}
            </span>
            <span className="pill subtle">
              TOML {ai.tomlConfigured ? '已配置' : '未检测到提供方'}
            </span>
          </div>
        </div>

        {ai.message && (
          <div className="notice warning" role="status">
            <strong>当前状态</strong>
            <span>{ai.message}</span>
          </div>
        )}

        <div className="settings-provider-panel">
          <div className="settings-provider-head">
            <div>
              <h4>当前生效的提供方</h4>
              <p className="muted">
                默认 NL-to-SQL 提供方：
                <strong>{ai.defaultProvider ?? '未设置'}</strong>
                （AI 分析与人员报告复用同一模型配置）。
              </p>
            </div>
            {override && (
              <span className="pill subtle">
                已保存 Key：{override.hasApiKey ? override.apiKeyMasked || '••••••••' : '无'}
              </span>
            )}
          </div>

          {ai.providers.length === 0 ? (
            <p className="muted settings-empty">
              当前没有可用的模型提供方。可在下方配置界面覆盖，或保留 TOML
              配置后停用覆盖。
            </p>
          ) : (
            <div className="settings-provider-list">
              {ai.providers.map((item) => (
                <div className="settings-provider-item" key={item.id}>
                  <div className="settings-provider-main">
                    <strong>{item.label}</strong>
                    <code>{item.id}</code>
                    <span className="pill subtle">
                      {item.source === 'ui' ? '界面覆盖' : 'TOML'}
                    </span>
                    {item.id === ai.defaultProvider && (
                      <span className="pill success">默认 NL-to-SQL</span>
                    )}
                  </div>
                  <div className="settings-provider-meta">
                    <span>模型：{item.model}</span>
                    <span>接口：{item.baseUrl}</span>
                    <span
                      className={`pill ${item.available ? 'success' : 'warning'}`}
                    >
                      {item.available ? 'API Key 可用' : '缺少可用 API Key'}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="settings-form-grid settings-ai-form">
          <label className="field">
            <span>提供方类型</span>
            <select
              value={providerKind}
              onChange={(event) =>
                handleProviderChange(event.target.value as ProviderKind)
              }
            >
              <option value="deepseek">DeepSeek</option>
              <option value="minimax">MiniMax</option>
              <option value="custom">自定义 OpenAI 兼容</option>
            </select>
          </label>

          {providerKind === 'custom' && (
            <label className="field">
              <span>自定义提供方 ID</span>
              <input
                value={providerId}
                onChange={(event) => setProviderId(event.target.value)}
                placeholder="custom"
                maxLength={64}
                spellCheck={false}
                autoComplete="off"
              />
              <small className="hint">
                小写字母、数字、下划线或连字符，将作为提供方标识与默认提供方 ID。
              </small>
            </label>
          )}

          <label className="field">
            <span>Base URL</span>
            <input
              value={baseUrl}
              onChange={(event) => setBaseUrl(event.target.value)}
              placeholder={
                providerKind === 'custom'
                  ? 'https://example.com/v1 或 http://localhost:11434/v1'
                  : PROVIDER_PRESETS[providerKind].baseUrl
              }
              spellCheck={false}
              autoComplete="off"
            />
            <small className="hint">
              仅允许 <code>https://</code> 或本机
              <code>http://localhost</code>、<code>127.0.0.1</code>、
              <code>[::1]</code> 地址；不支持查询参数与 URL 内嵌凭据。
            </small>
          </label>

          <label className="field">
            <span>模型名称</span>
            <input
              value={modelName}
              onChange={(event) => setModelName(event.target.value)}
              placeholder={
                providerKind === 'custom'
                  ? '例如 llama3 或兼容模型名'
                  : PROVIDER_PRESETS[providerKind].model
              }
              spellCheck={false}
              autoComplete="off"
            />
          </label>

          <label className="field">
            <span>API Key（仅写入本地私有配置，不回显）</span>
            <input
              type="password"
              value={apiKey}
              onChange={(event) => setApiKey(event.target.value)}
              placeholder={
                override?.hasApiKey
                  ? `已保存 ${override.apiKeyMasked || '••••••••'}，留空保持不变`
                  : '输入 API Key'
              }
              autoComplete="new-password"
              spellCheck={false}
            />
            <small className="hint">
              {override?.hasApiKey
                ? '已保存的 Key 不会返回或显示；更换接口地址时必须重新输入新 Key，旧 Key 不会发送到新地址。'
                : 'Key 保存在项目/iCloud 之外的本地私有目录，仅当前用户可读写（文件 0600、目录 0700）。'}
            </small>
          </label>

          <label className="field">
            <span>默认 NL-to-SQL 提供方</span>
            <select
              value={
                defaultProviderOptions.some((item) => item.id === defaultProvider)
                  ? defaultProvider
                  : defaultProviderOptions[0]?.id ?? ''
              }
              onChange={(event) => setDefaultProvider(event.target.value)}
            >
              {defaultProviderOptions.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.label}
                </option>
              ))}
            </select>
            <small className="hint">
              可选择界面覆盖提供方，也可选择 TOML 中的提供方作为默认。
            </small>
          </label>
        </div>

        {aiError && (
          <div className="notice error" role="alert">
            <strong>保存 AI 设置失败</strong>
            <span>{aiError}</span>
          </div>
        )}
        {aiSuccess && (
          <div className="notice success" role="status">
            <strong>AI 设置已更新</strong>
            <span>{aiSuccess}</span>
          </div>
        )}

        <div className="form-actions settings-actions">
          <button
            type="button"
            className="button primary"
            onClick={() => void saveAi()}
            disabled={aiBusy}
          >
            {aiBusy ? '处理中…' : '保存并启用界面覆盖'}
          </button>
          <button
            type="button"
            className="button ghost"
            onClick={() => void disableAiOverride()}
            disabled={aiBusy || !ai.overrideEnabled}
          >
            停用界面覆盖（保留 TOML）
          </button>
          <button
            type="button"
            className="button ghost"
            onClick={() => void clearAiKey()}
            disabled={aiBusy || !override?.hasApiKey}
          >
            清除已保存 Key
          </button>
          <button
            type="button"
            className="button ghost danger-ghost"
            onClick={() => void clearAiOverride()}
            disabled={aiBusy || !override}
          >
            清除界面覆盖
          </button>
        </div>

        <div className="settings-explain settings-privacy">
          <h4>隐私、状态与发送内容说明</h4>
          <ul>
            {privacyNotes.map((note) => (
              <li key={note}>{note}</li>
            ))}
            <li>
              API Key 仅保存在项目/iCloud 之外的本地私有配置目录，权限为仅当前用户可读写；
              API 读取状态只返回是否已设置与固定掩码，不会返回、记录或回显 Key 内容。
            </li>
            <li>
              跨来源设置写入会被拒绝；模型接口仅允许 HTTPS 或本机 localhost HTTP。
              保存/切换配置本身不会调用任何模型服务。
            </li>
          </ul>
        </div>
      </section>
    </div>
  )
}
