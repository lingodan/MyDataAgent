import { useEffect, useState } from 'react'
import { api } from '../api'
import { useProviderConfig } from '../providerConfig'
import { errorText, formatNumber, scopeLabel } from '../format'
import type {
  AiAnalysisPreview,
  AiAnalysisResponse,
  ColumnAnalysis,
  DatasetMetadata,
  TaskInfo,
} from '../types'

interface AggregateAnalysisPanelProps {
  datasets: DatasetMetadata[]
  tasks: TaskInfo[]
  activeTaskId: string | null
  onGoImport: () => void
  onGoSettings: () => void
}

const TYPE_LABEL: Record<string, string> = {
  text: '文本',
  integer: '整数',
  decimal: '金额',
  date: '日期',
}

function completenessText(value: number | null): string {
  if (value === null) return '—'
  return `${(value * 100).toFixed(1)}%`
}

function columnDetail(column: ColumnAnalysis): string {
  if (column.type === 'date') {
    return `日期范围 ${column.minDate ?? '—'} ~ ${column.maxDate ?? '—'}`
  }
  if (column.type === 'integer' || column.type === 'decimal') {
    return `最小 ${column.min ?? '—'} · 最大 ${column.max ?? '—'} · 均值 ${
      column.average ?? '—'
    } · 合计 ${column.total ?? '—'}`
  }
  return '文本列仅共享计数，不共享类别值或长文本'
}

export function AggregateAnalysisPanel({
  datasets,
  tasks,
  activeTaskId,
  onGoImport,
  onGoSettings,
}: AggregateAnalysisPanelProps) {
  const [datasetId, setDatasetId] = useState('')
  const [question, setQuestion] = useState('')
  const [preview, setPreview] = useState<AiAnalysisPreview | null>(null)
  const [previewError, setPreviewError] = useState<string | null>(null)
  const [result, setResult] = useState<AiAnalysisResponse | null>(null)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    setDatasetId((previous) => {
      if (previous && datasets.some((item) => item.id === previous)) return previous
      return datasets[0]?.id ?? ''
    })
  }, [datasets])

  const {
    config,
    configError,
    provider,
    setProvider,
    revision: configRevision,
  } = useProviderConfig(api.getAnalysisConfig)

  useEffect(() => {
    if (configRevision === 0) return
    setPreview(null)
    setPreviewError(null)
    setError(null)
  }, [configRevision])

  useEffect(() => {
    if (!config?.enabled || !datasetId || !provider || !question.trim()) {
      setPreview(null)
      setPreviewError(null)
      return
    }
    let active = true
    const timer = window.setTimeout(() => {
      api
        .previewAnalysis({ datasetIds: [datasetId], question, provider })
        .then((next) => {
          if (!active) return
          setPreview(next)
          setPreviewError(null)
        })
        .catch((nextError) => {
          if (!active) return
          setPreview(null)
          setPreviewError(errorText(nextError))
        })
    }, 300)
    return () => {
      active = false
      window.clearTimeout(timer)
    }
  }, [config?.enabled, datasetId, provider, question, activeTaskId, configRevision])

  const generate = async () => {
    if (!datasetId) {
      setError('请选择一个数据集')
      return
    }
    if (!provider) {
      setError('没有可用的模型提供方')
      return
    }
    if (!question.trim()) {
      setError('请输入业务问题')
      return
    }
    setRunning(true)
    setError(null)
    setResult(null)
    try {
      const next = await api.generateAnalysis({
        datasetIds: [datasetId],
        question,
        provider,
        taskId: activeTaskId,
      })
      setResult(next)
    } catch (nextError) {
      setError(errorText(nextError))
    } finally {
      setRunning(false)
    }
  }

  return (
    <div className="analysis-view">
      <div className="page-heading">
        <div>
          <p className="eyebrow">通用聚合分析（原功能）</p>
          <h2>基于本地聚合统计的中文解读</h2>
          <p className="muted">
            MVP 只向模型发送服务器端本地计算的聚合统计，不发送原始数据行、ID/标识符、
            长文本/健康内容或类别值；模型不生成也不执行 SQL。当前范围：
            <span className={`scope-badge${activeTaskId ? ' task' : ' public'}`}>
              {scopeLabel(activeTaskId, tasks)}
            </span>
          </p>
        </div>
        <div className="heading-actions">
          <span className="pill">仅聚合证据</span>
          <span className="pill subtle">文字叙述需人工核验</span>
        </div>
      </div>

      <div className="notice warning" role="note">
        <strong>证据边界</strong>
        <span>
          模型撰写的文字叙述和个别结论不属于 MVP 证据；MVP 证据仅为下方展示的本地聚合统计。
        </span>
      </div>

      {datasets.length === 0 ? (
        <div className="card empty-state">
          <h3>暂无可分析的数据集</h3>
          <p>先导入至少一个 Excel 工作表，AI 分析会基于其本地聚合统计生成中文解读。</p>
          <button type="button" className="button primary" onClick={onGoImport}>
            去导入数据
          </button>
        </div>
      ) : (
        <div className="analysis-layout">
          <section className="card">
            <div className="section-heading tight">
              <div>
                <h3>选择数据集与模型</h3>
                <p className="muted">
                  聚合统计由后端受限 DuckDB 固定查询计算，不接受模型生成的 SQL。
                </p>
              </div>
              <span className={`pill ${config?.enabled ? 'success' : 'subtle'}`}>
                {config?.enabled ? '已启用' : '可选'}
              </span>
            </div>

            {configError && (
              <div className="notice warning" role="alert">
                <strong>无法读取模型配置</strong>
                <span>{configError}</span>
              </div>
            )}

            {!config && !configError && <p className="muted">正在读取模型配置…</p>}

            {config && !config.enabled && (
              <div className="nl2sql-disabled">
                <span className="pill subtle">未启用</span>
                <p className="muted">
                  {config.message ??
                    '请配置 config/models.local.toml 或设置 K1_MODELS_CONFIG；手工 SQL 查询不受影响。'}
                  {' '}
                  <button
                    type="button"
                    className="button ghost small"
                    onClick={onGoSettings}
                  >
                    前往 系统设置 → AI 工具
                  </button>
                </p>
              </div>
            )}

            {config?.enabled && (
              <>
                <div className="nl2sql-form analysis-form">
                  <label className="field">
                    <span>数据集（单选）</span>
                    <select
                      value={datasetId}
                      onChange={(event) => {
                        setDatasetId(event.target.value)
                        setResult(null)
                      }}
                    >
                      {datasets.map((dataset) => (
                        <option key={dataset.id} value={dataset.id}>
                          {dataset.name} · {scopeLabel(dataset.taskId, tasks)} ·{' '}
                          {formatNumber(dataset.rowCount)} 行
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="field">
                    <span>模型提供方</span>
                    <select
                      value={provider}
                      onChange={(event) => setProvider(event.target.value)}
                    >
                      {config.providers.map((item) => (
                        <option key={item.id} value={item.id} disabled={!item.available}>
                          {item.label} · {item.model}
                          {item.available ? '' : '（未配置 Key）'}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="field analysis-question">
                    <span>业务问题</span>
                    <textarea
                      rows={3}
                      value={question}
                      onChange={(event) => setQuestion(event.target.value)}
                      placeholder="例如：这份续保明细的数据完整度和保费分布有什么特点？"
                    />
                  </label>
                </div>

                <div className="nl2sql-preview">
                  <div className="nl2sql-preview-head">
                    <span className="mapping-title">
                      提交前预览：将发送给模型的全部内容
                    </span>
                    {preview && (
                      <span className="pill subtle">
                        {preview.provider.label} · {preview.provider.model}
                      </span>
                    )}
                  </div>
                  {preview ? (
                    <div className="nl2sql-messages">
                      {preview.messages.map((message) => (
                        <div className="nl2sql-message" key={message.role}>
                          <span className="nl2sql-role">
                            {message.role === 'system' ? '系统指令' : '用户消息'}
                          </span>
                          <pre>{message.content}</pre>
                        </div>
                      ))}
                    </div>
                  ) : previewError ? (
                    <p className="nl2sql-preview-error">{previewError}</p>
                  ) : (
                    <p className="muted">
                      选择数据集并输入业务问题后，这里会显示实际发送的问题、聚合统计证据和证据边界说明。
                    </p>
                  )}
                </div>

                <div className="nl2sql-actions">
                  <button
                    type="button"
                    className="button primary"
                    onClick={() => void generate()}
                    disabled={running || !preview || !question.trim()}
                  >
                    {running ? '分析中…' : '提交分析'}
                  </button>
                  <span className="muted">
                    仅提交上方预览内容；不会执行模型生成的 SQL 或任何本地查询。
                  </span>
                </div>
              </>
            )}
          </section>

          {error && (
            <div className="notice error" role="alert">
              <strong>分析失败</strong>
              <span>{error}</span>
            </div>
          )}

          {result && (
            <>
              <section className="card">
                <div className="section-heading tight">
                  <div>
                    <h3>模型撰写的中文分析</h3>
                    <p className="muted">
                      {result.provider} · {result.model}
                    </p>
                  </div>
                  <span className="pill warning">非 MVP 证据</span>
                </div>
                <div className="notice warning" role="note">
                  <strong>重要提示</strong>
                  <span>
                    以下文字叙述和个别结论不属于 MVP 证据，仅作参考，必须结合下方本地聚合证据人工核验。
                  </span>
                </div>
                <pre className="analysis-narrative">{result.analysis}</pre>
                <div className="analysis-limitations">
                  <span className="mapping-title">局限性与边界</span>
                  <ul>
                    {result.limitations.map((item) => (
                      <li key={item}>{item}</li>
                    ))}
                  </ul>
                </div>
              </section>

              <section className="card">
                <div className="section-heading tight">
                  <div>
                    <h3>MVP 证据：本地聚合统计</h3>
                    <p className="muted">
                      由后端受限 DuckDB 固定聚合查询计算；未向模型发送原始行、标识符、
                      长文本/健康内容或类别值。
                    </p>
                  </div>
                  <span className="pill success">服务器端计算</span>
                </div>
                {result.evidence.datasets.map((dataset) => (
                  <div className="analysis-dataset" key={dataset.dataset}>
                    <div className="analysis-dataset-head">
                      <code>{dataset.dataset}</code>
                      <span className="pill subtle">
                        {formatNumber(dataset.rowCount)} 行
                      </span>
                    </div>
                    <div className="analysis-table-wrap">
                      <table className="analysis-table">
                        <thead>
                          <tr>
                            <th>列</th>
                            <th>类型</th>
                            <th>非空 / 空值</th>
                            <th>完整度</th>
                            <th>去重计数</th>
                            <th>数值 / 日期摘要</th>
                          </tr>
                        </thead>
                        <tbody>
                          {dataset.columns.map((column) => (
                            <tr key={column.column}>
                              <td>{column.column}</td>
                              <td>{TYPE_LABEL[column.type] ?? column.type}</td>
                              <td>
                                {formatNumber(column.nonNullCount)} /{' '}
                                {formatNumber(column.nullCount)}
                              </td>
                              <td>{completenessText(column.completeness)}</td>
                              <td>{formatNumber(column.distinctCount)}</td>
                              <td>{columnDetail(column)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                ))}
              </section>
            </>
          )}

          {!result && !error && (
            <div className="card empty-state compact">
              <h3>准备生成 AI 分析</h3>
              <p>
                选择一个数据集、模型提供方并输入业务问题，先检查提交前预览，再提交生成中文分析。
              </p>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
