import { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { useProviderConfig } from '../providerConfig'
import { errorText, formatNumber, scopeLabel, typeLabel } from '../format'
import type {
  DatasetMetadata,
  PersonReportGenerateResponse,
  PersonReportLocalResponse,
  PersonReportPreviewResponse,
  PersonReportRequestBody,
  Strategy,
  StrategyPayload,
  TaskInfo,
} from '../types'

interface PersonReportViewProps {
  datasets: DatasetMetadata[]
  tasks: TaskInfo[]
  activeTaskId: string | null
  focusDatasetId: string | null
  onGoImport: () => void
  onGoSettings: () => void
}

interface EditorGroup {
  name: string
  keywordsText: string
}

interface EditorStrategy {
  name: string
  groups: EditorGroup[]
}

const DEFAULT_GROUPS: EditorGroup[] = [
  { name: '解绑', keywordsText: '解绑，退保' },
  { name: '续保流程', keywordsText: '续保流程' },
  { name: '咨询', keywordsText: '咨询' },
]

function newEditorStrategy(name = '人员特征策略'): EditorStrategy {
  return {
    name,
    groups: DEFAULT_GROUPS.map((group) => ({ ...group })),
  }
}

function toEditor(strategy: Strategy): EditorStrategy {
  return {
    name: strategy.name,
    groups: strategy.groups.map((group) => ({
      name: group.name,
      keywordsText: group.keywords.join('，'),
    })),
  }
}

function splitKeywords(text: string): string[] {
  const cleaned: string[] = []
  const seen = new Set<string>()
  for (const raw of text.split(/[,，、\n]+/)) {
    const keyword = raw.trim()
    if (keyword && !seen.has(keyword)) {
      seen.add(keyword)
      cleaned.push(keyword)
    }
  }
  return cleaned
}

export function PersonReportView({
  datasets,
  tasks,
  activeTaskId,
  focusDatasetId,
  onGoImport,
  onGoSettings,
}: PersonReportViewProps) {
  const [datasetId, setDatasetId] = useState('')
  const [personKey, setPersonKey] = useState('')
  const [textFields, setTextFields] = useState<string[]>([])
  const [question, setQuestion] = useState('')
  const [strategies, setStrategies] = useState<Strategy[]>([])
  const [strategiesError, setStrategiesError] = useState<string | null>(null)
  const [selectedStrategyId, setSelectedStrategyId] = useState<string | null>(null)
  const [editor, setEditor] = useState<EditorStrategy>(() => newEditorStrategy())
  const [strategySaving, setStrategySaving] = useState(false)
  const [strategyError, setStrategyError] = useState<string | null>(null)
  const [strategyNotice, setStrategyNotice] = useState<string | null>(null)
  const [localReport, setLocalReport] = useState<PersonReportLocalResponse | null>(null)
  const [generated, setGenerated] = useState<PersonReportGenerateResponse | null>(null)
  const [preview, setPreview] = useState<PersonReportPreviewResponse | null>(null)
  const [previewError, setPreviewError] = useState<string | null>(null)
  const [reportError, setReportError] = useState<string | null>(null)
  const [computing, setComputing] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const [generating, setGenerating] = useState(false)

  const selectedDataset = datasets.find((item) => item.id === datasetId) ?? null
  const textColumns = useMemo(
    () => selectedDataset?.columns.filter((column) => column.type === 'text') ?? [],
    [selectedDataset],
  )

  useEffect(() => {
    setDatasetId((previous) => {
      if (focusDatasetId && datasets.some((item) => item.id === focusDatasetId)) {
        return focusDatasetId
      }
      if (previous && datasets.some((item) => item.id === previous)) return previous
      return datasets[0]?.id ?? ''
    })
  }, [datasets, focusDatasetId])

  useEffect(() => {
    const columns = selectedDataset?.columns ?? []
    setPersonKey((previous) =>
      previous && columns.some((column) => column.name === previous) ? previous : '',
    )
    const textNames = columns
      .filter((column) => column.type === 'text')
      .map((column) => column.name)
    setTextFields(textNames)
    setLocalReport(null)
    setGenerated(null)
    setPreview(null)
    setPreviewError(null)
    setReportError(null)
  }, [selectedDataset])

  useEffect(() => {
    let active = true
    api
      .listStrategies()
      .then((items) => {
        if (!active) return
        setStrategies(items)
        if (items.length > 0) {
          setSelectedStrategyId(items[0].id)
          setEditor(toEditor(items[0]))
        }
        setStrategiesError(null)
      })
      .catch((error) => {
        if (active) setStrategiesError(errorText(error))
      })
    return () => {
      active = false
    }
  }, [])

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
    setReportError(null)
  }, [configRevision])

  const invalidateReports = () => {
    setLocalReport(null)
    setGenerated(null)
    setPreview(null)
    setPreviewError(null)
    setReportError(null)
  }

  const toggleTextField = (name: string) => {
    invalidateReports()
    setTextFields((previous) =>
      previous.includes(name)
        ? previous.filter((item) => item !== name)
        : [...previous, name],
    )
  }

  const selectSavedStrategy = (strategyId: string) => {
    setSelectedStrategyId(strategyId || null)
    setStrategyError(null)
    setStrategyNotice(null)
    invalidateReports()
    const strategy = strategies.find((item) => item.id === strategyId)
    if (strategy) setEditor(toEditor(strategy))
  }

  const buildStrategy = (): StrategyPayload | null => {
    const name = editor.name.trim()
    if (!name) {
      setStrategyError('请输入策略名称')
      setReportError('请输入策略名称')
      return null
    }
    if (editor.groups.length === 0) {
      setStrategyError('至少配置一个关键词组')
      setReportError('至少配置一个关键词组')
      return null
    }
    const groups = []
    const seen = new Set<string>()
    for (const group of editor.groups) {
      const groupName = group.name.trim()
      if (!groupName) {
        setStrategyError('关键词组名称不能为空')
        setReportError('关键词组名称不能为空')
        return null
      }
      if (seen.has(groupName)) {
        setStrategyError(`关键词组名称重复：${groupName}`)
        setReportError(`关键词组名称重复：${groupName}`)
        return null
      }
      seen.add(groupName)
      groups.push({ name: groupName, keywords: splitKeywords(group.keywordsText) })
    }
    return { name, groups }
  }

  const buildRequest = (providerId?: string): PersonReportRequestBody | null => {
    if (!datasetId) {
      setReportError('请选择一个数据集')
      return null
    }
    if (textFields.length === 0) {
      setReportError('请至少选择一个文本字段')
      return null
    }
    const strategy = buildStrategy()
    if (!strategy) return null
    return {
      datasetId,
      personKey: personKey || null,
      textFields,
      strategy,
      question,
      provider: providerId ?? null,
      taskId: activeTaskId,
    }
  }

  const computeLocal = async () => {
    const request = buildRequest()
    if (!request) return
    setComputing(true)
    setReportError(null)
    setGenerated(null)
    setPreview(null)
    setPreviewError(null)
    try {
      const next = await api.reportLocal(request)
      setLocalReport(next)
    } catch (error) {
      setReportError(errorText(error))
    } finally {
      setComputing(false)
    }
  }

  const saveStrategy = async () => {
    const payload = buildStrategy()
    if (!payload) return
    setStrategySaving(true)
    setStrategyError(null)
    setStrategyNotice(null)
    try {
      const saved = selectedStrategyId
        ? await api.updateStrategy(selectedStrategyId, payload)
        : await api.createStrategy(payload)
      setStrategies((previous) => {
        const exists = previous.some((item) => item.id === saved.id)
        return exists
          ? previous.map((item) => (item.id === saved.id ? saved : item))
          : [...previous, saved]
      })
      setSelectedStrategyId(saved.id)
      setEditor(toEditor(saved))
      setStrategyNotice(`策略「${saved.name}」已保存，可跨任务复用。`)
      invalidateReports()
    } catch (error) {
      setStrategyError(errorText(error))
    } finally {
      setStrategySaving(false)
    }
  }

  const deleteStrategy = async () => {
    if (!selectedStrategyId) return
    setStrategySaving(true)
    setStrategyError(null)
    setStrategyNotice(null)
    try {
      await api.deleteStrategy(selectedStrategyId)
      const remaining = strategies.filter((item) => item.id !== selectedStrategyId)
      setStrategies(remaining)
      if (remaining.length > 0) {
        setSelectedStrategyId(remaining[0].id)
        setEditor(toEditor(remaining[0]))
      } else {
        setSelectedStrategyId(null)
        setEditor(newEditorStrategy())
      }
      setStrategyNotice('策略已删除。')
      invalidateReports()
    } catch (error) {
      setStrategyError(errorText(error))
    } finally {
      setStrategySaving(false)
    }
  }

  const previewAi = async () => {
    if (!provider) {
      setPreviewError('没有可用的模型提供方')
      return
    }
    const request = buildRequest(provider)
    if (!request) return
    setPreviewing(true)
    setPreviewError(null)
    try {
      const next = await api.reportPreview(request)
      setPreview(next)
    } catch (error) {
      setPreview(null)
      setPreviewError(errorText(error))
    } finally {
      setPreviewing(false)
    }
  }

  const generateAi = async () => {
    if (!provider) {
      setReportError('没有可用的模型提供方')
      return
    }
    const request = buildRequest(provider)
    if (!request) return
    setGenerating(true)
    setReportError(null)
    try {
      const next = await api.reportGenerate(request)
      setGenerated(next)
      setPreview(null)
    } catch (error) {
      setReportError(errorText(error))
    } finally {
      setGenerating(false)
    }
  }

  const activeEvidence = generated?.evidence ?? localReport?.evidence ?? null
  const activeCaveat = generated?.caveat ?? localReport?.caveat ?? null
  const activeLimitations = generated?.limitations ?? localReport?.limitations ?? []
  const activeMarkdown = generated?.markdown ?? localReport?.markdown ?? ''

  const downloadMarkdown = () => {
    if (!activeMarkdown) return
    const blob = new Blob([activeMarkdown], {
      type: 'text/markdown;charset=utf-8',
    })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    const baseName = (selectedDataset?.name ?? '人员特征').replace(/[\\/:*?"<>|]/g, '_')
    link.href = url
    link.download = `${baseName}-人员特征报告.md`
    document.body.appendChild(link)
    link.click()
    link.remove()
    URL.revokeObjectURL(url)
  }

  const updateGroup = (index: number, patch: Partial<EditorGroup>) => {
    invalidateReports()
    setEditor((previous) => ({
      ...previous,
      groups: previous.groups.map((group, groupIndex) =>
        groupIndex === index ? { ...group, ...patch } : group,
      ),
    }))
  }

  return (
    <div className="person-report-view">
      <div className="page-heading">
        <div>
          <p className="eyebrow">人员特征报告</p>
          <h2>可复用人员特征分析（本地信号 + 可选 AI 综合解读）</h2>
          <p className="muted">
            选择数据集、可选人员键与文本字段，使用可编辑的命名关键词策略在本地完成去重聚合。
            仅向模型发送聚合统计，不发送原始行值、人员 ID 值或文本原文。当前范围：
            <span className={`scope-badge${activeTaskId ? ' task' : ' public'}`}>
              {scopeLabel(activeTaskId, tasks)}
            </span>
          </p>
        </div>
        <div className="heading-actions">
          <span className="pill">本地可用</span>
          <span className="pill subtle">提及不等于证明</span>
        </div>
      </div>

      <div className="notice warning" role="note">
        <strong>证据边界</strong>
        <span>
          关键词提及只是本地文本信号，不代表事实、诊断或已证实行为；提及不等于证明，需结合业务材料人工核验。
        </span>
      </div>

      {datasets.length === 0 ? (
        <div className="card empty-state">
          <h3>当前范围暂无可分析的数据集</h3>
          <p>
            当前范围仅显示公共数据与当前任务数据。请先导入 Excel，或在查询页保存完整查询结果。
          </p>
          <button type="button" className="button primary" onClick={onGoImport}>
            去导入数据
          </button>
        </div>
      ) : (
        <div className="report-layout">
          <div className="report-config">
            <section className="card">
              <div className="section-heading tight">
                <div>
                  <h3>数据集与统计口径</h3>
                  <p className="muted">
                    人员键用于跨重复行去重；不选择时按数据行计数。
                  </p>
                </div>
              </div>
              <label className="field">
                <span>数据集（单选）</span>
                <select
                  value={datasetId}
                  onChange={(event) => {
                    setDatasetId(event.target.value)
                    setLocalReport(null)
                    setGenerated(null)
                    setPreview(null)
                    setPreviewError(null)
                    setReportError(null)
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
              {selectedDataset && (
                <p className="scope-line">
                  当前数据集归属：
                  <span
                    className={`scope-badge${selectedDataset.taskId ? ' task' : ' public'}`}
                  >
                    {scopeLabel(selectedDataset.taskId, tasks)}
                  </span>{' '}
                  · {selectedDataset.columns.length} 列
                </p>
              )}
              <label className="field">
                <span>人员键（可选，用于去重）</span>
                <select
                  value={personKey}
                  onChange={(event) => {
                    setPersonKey(event.target.value)
                    invalidateReports()
                  }}
                >
                  <option value="">不选择（按行计数，不合并重复行）</option>
                  {(selectedDataset?.columns ?? []).map((column) => (
                    <option key={column.name} value={column.name}>
                      {column.name} · {typeLabel(column.type)}
                    </option>
                  ))}
                </select>
              </label>
              <div className="field">
                <span>文本字段（用于本地关键词信号提取）</span>
                {textColumns.length === 0 ? (
                  <p className="muted small-text">该数据集没有文本类型字段。</p>
                ) : (
                  <div className="text-field-list">
                    {textColumns.map((column) => (
                      <label className="checkbox-chip" key={column.name}>
                        <input
                          type="checkbox"
                          checked={textFields.includes(column.name)}
                          onChange={() => toggleTextField(column.name)}
                        />
                        <span>{column.name}</span>
                        <em>{typeLabel(column.type)}</em>
                      </label>
                    ))}
                  </div>
                )}
              </div>
              <p className="hint">
                缺失人员键的行不计入去重人数分母，会在缺失统计中单独报告；文本缺失按 NULL
                或空白统计。
              </p>
            </section>

            <section className="card">
              <div className="section-heading tight">
                <div>
                  <h3>可复用关键词策略</h3>
                  <p className="muted">
                    策略持久保存并可在所有任务中复用；可配置多个关键词组（如解绑、续保流程、咨询）。
                  </p>
                </div>
                <span className="pill subtle">{strategies.length} 个已保存</span>
              </div>
              {strategiesError && (
                <div className="notice warning" role="alert">
                  <span>{strategiesError}</span>
                </div>
              )}
              <div className="strategy-toolbar">
                <label className="field">
                  <span>选择已保存策略</span>
                  <select
                    value={selectedStrategyId ?? ''}
                    onChange={(event) => selectSavedStrategy(event.target.value)}
                  >
                    <option value="">（新建 / 未保存策略）</option>
                    {strategies.map((strategy) => (
                      <option key={strategy.id} value={strategy.id}>
                        {strategy.name}
                      </option>
                    ))}
                  </select>
                </label>
                <div className="strategy-buttons">
                  <button
                    type="button"
                    className="button ghost small"
                    onClick={() => {
                      setSelectedStrategyId(null)
                      setEditor(newEditorStrategy('新策略'))
                      setStrategyError(null)
                      setStrategyNotice(null)
                      invalidateReports()
                    }}
                  >
                    新建策略
                  </button>
                  {selectedStrategyId && (
                    <button
                      type="button"
                      className="button ghost small"
                      onClick={() => void deleteStrategy()}
                      disabled={strategySaving}
                    >
                      删除策略
                    </button>
                  )}
                </div>
              </div>
              <label className="field">
                <span>策略名称</span>
                <input
                  value={editor.name}
                  maxLength={120}
                  onChange={(event) => {
                    setEditor((previous) => ({
                      ...previous,
                      name: event.target.value,
                    }))
                    invalidateReports()
                  }}
                  placeholder="例如：续保人员特征策略"
                />
              </label>
              <div className="strategy-groups">
                {editor.groups.map((group, index) => (
                  <div className="strategy-group-row" key={index}>
                    <label className="field">
                      <span>关键词组名称</span>
                      <input
                        value={group.name}
                        maxLength={120}
                        onChange={(event) =>
                          updateGroup(index, { name: event.target.value })
                        }
                        placeholder="例如：解绑"
                      />
                    </label>
                    <label className="field strategy-keywords">
                      <span>关键词（逗号、顿号或换行分隔）</span>
                      <input
                        value={group.keywordsText}
                        onChange={(event) =>
                          updateGroup(index, { keywordsText: event.target.value })
                        }
                        placeholder="例如：解绑，退保"
                      />
                    </label>
                    <button
                      type="button"
                      className="button ghost small"
                      onClick={() => {
                        invalidateReports()
                        setEditor((previous) => ({
                          ...previous,
                          groups: previous.groups.filter(
                            (_item, groupIndex) => groupIndex !== index,
                          ),
                        }))
                      }}
                      disabled={editor.groups.length <= 1}
                    >
                      移除
                    </button>
                  </div>
                ))}
              </div>
              <div className="strategy-actions">
                <button
                  type="button"
                  className="button ghost small"
                  onClick={() => {
                    invalidateReports()
                    setEditor((previous) => ({
                      ...previous,
                      groups: [
                        ...previous.groups,
                        { name: '', keywordsText: '' },
                      ],
                    }))
                  }}
                >
                  + 添加关键词组
                </button>
                <button
                  type="button"
                  className="button primary small"
                  onClick={() => void saveStrategy()}
                  disabled={strategySaving}
                >
                  {strategySaving ? '保存中…' : '保存策略'}
                </button>
              </div>
              {strategyError && (
                <div className="notice error" role="alert">
                  <span>{strategyError}</span>
                </div>
              )}
              {strategyNotice && (
                <div className="notice success" role="status">
                  <span>{strategyNotice}</span>
                </div>
              )}
            </section>

            <section className="card">
              <div className="section-heading tight">
                <div>
                  <h3>问题与报告操作</h3>
                  <p className="muted">
                    本地报告无需模型配置；AI 综合解读复用现有模型提供方。
                  </p>
                </div>
                <span className={`pill ${config?.enabled ? 'success' : 'subtle'}`}>
                  {config?.enabled ? 'AI 已启用' : '本地可用'}
                </span>
              </div>
              <label className="field">
                <span>业务问题（可选）</span>
                <textarea
                  rows={3}
                  value={question}
                  onChange={(event) => {
                    setQuestion(event.target.value)
                    invalidateReports()
                  }}
                  placeholder="例如：哪些人员同时出现解绑与续保流程相关信号？"
                />
              </label>
              <div className="report-actions">
                <button
                  type="button"
                  className="button primary"
                  onClick={() => void computeLocal()}
                  disabled={computing}
                >
                  {computing ? '计算中…' : '生成本地报告'}
                </button>
                <button
                  type="button"
                  className="button ghost"
                  onClick={downloadMarkdown}
                  disabled={!activeMarkdown}
                >
                  下载 Markdown 报告
                </button>
              </div>

              {configError && (
                <div className="notice warning" role="alert">
                  <span>无法读取模型配置：{configError}</span>
                </div>
              )}
              {config && !config.enabled && (
                <div className="nl2sql-disabled">
                  <span className="pill subtle">AI 未启用</span>
                  <p className="muted">
                    {config.message ?? '未配置模型提供方。'} 本地报告、策略与
                    Markdown 下载完全可用，无需 API Key。{' '}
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
                <div className="report-ai-box">
                  <label className="field">
                    <span>模型提供方</span>
                    <select
                      value={provider}
                      onChange={(event) => {
                        setProvider(event.target.value)
                        setPreview(null)
                        setPreviewError(null)
                      }}
                    >
                      {config.providers.map((item) => (
                        <option
                          key={item.id}
                          value={item.id}
                          disabled={!item.available}
                        >
                          {item.label} · {item.model}
                          {item.available ? '' : '（未配置 Key）'}
                        </option>
                      ))}
                    </select>
                  </label>
                  <div className="report-actions">
                    <button
                      type="button"
                      className="button ghost"
                      onClick={() => void previewAi()}
                      disabled={previewing || !provider}
                    >
                      {previewing ? '预览中…' : '预览 AI 请求'}
                    </button>
                    <button
                      type="button"
                      className="button primary"
                      onClick={() => void generateAi()}
                      disabled={generating || !provider}
                    >
                      {generating ? '综合解读中…' : '生成 AI 综合解读'}
                    </button>
                  </div>
                  <p className="hint">
                    AI 只基于上方策略与本地去重聚合统计生成综合解读；不会发送原始行值、人员
                    ID 值或文本原文。
                  </p>
                </div>
              )}
              {reportError && (
                <div className="notice error" role="alert">
                  <strong>报告未生成</strong>
                  <span>{reportError}</span>
                </div>
              )}
              {previewError && (
                <div className="notice error" role="alert">
                  <strong>预览失败</strong>
                  <span>{previewError}</span>
                </div>
              )}
            </section>
          </div>

          <div className="report-results">
            {preview && (
              <section className="card">
                <div className="section-heading tight">
                  <div>
                    <h3>AI 请求预览：实际发送的全部内容</h3>
                    <p className="muted">
                      仅包含策略、聚合证据与问题；不包含原始行值、人员 ID 值或文本原文。
                    </p>
                  </div>
                  <span className="pill subtle">
                    {preview.provider.label} · {preview.provider.model}
                  </span>
                </div>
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
              </section>
            )}

            {generated && (
              <section className="card">
                <div className="section-heading tight">
                  <div>
                    <h3>AI 综合解读</h3>
                    <p className="muted">
                      {generated.provider} · {generated.model}
                    </p>
                  </div>
                  <span className="pill warning">非原始证据</span>
                </div>
                <div className="notice warning" role="note">
                  <strong>证据提示</strong>
                  <span>
                    {generated.caveat} 模型文字解读仅作参考，必须结合下方本地聚合证据人工核验。
                  </span>
                </div>
                <pre className="analysis-narrative">{generated.analysis}</pre>
              </section>
            )}

            {activeEvidence ? (
              <section className="card">
                <div className="section-heading tight">
                  <div>
                    <h3>本地聚合证据与人员信号分布</h3>
                    <p className="muted">
                      数据集别名 <code>{activeEvidence.dataset}</code> · 策略「
                      {activeEvidence.strategyName}」 · 分母口径：
                      {activeEvidence.personKeyProvided ? '去重人数' : '数据行数'}
                    </p>
                  </div>
                  <button
                    type="button"
                    className="button ghost small"
                    onClick={downloadMarkdown}
                  >
                    下载 Markdown 报告
                  </button>
                </div>
                {activeCaveat && (
                  <div className="notice warning" role="note">
                    <strong>提及不等于证明</strong>
                    <span>{activeCaveat}</span>
                  </div>
                )}
                <div className="report-summary-grid">
                  <div>
                    <span>总行数</span>
                    <strong>{formatNumber(activeEvidence.rowCount)}</strong>
                  </div>
                  <div>
                    <span>
                      分母（
                      {activeEvidence.personKeyProvided ? '去重人数' : '数据行数'}）
                    </span>
                    <strong>{formatNumber(activeEvidence.denominator)}</strong>
                  </div>
                  <div>
                    <span>唯一人员数</span>
                    <strong>{formatNumber(activeEvidence.uniquePersonCount)}</strong>
                  </div>
                  <div>
                    <span>缺失人员键行数</span>
                    <strong>{formatNumber(activeEvidence.missingPersonKeyRows)}</strong>
                  </div>
                  <div>
                    <span>重复行折叠数</span>
                    <strong>{formatNumber(activeEvidence.duplicateRowsCollapsed)}</strong>
                  </div>
                </div>

                <div className="analysis-table-wrap">
                  <table className="analysis-table">
                    <thead>
                      <tr>
                        <th>关键词组</th>
                        <th>关键词</th>
                        <th>提及行数</th>
                        <th>唯一人数</th>
                        <th>占比</th>
                        <th>分母</th>
                      </tr>
                    </thead>
                    <tbody>
                      {activeEvidence.groups.map((signal) => (
                        <tr key={signal.group}>
                          <td>{signal.group}</td>
                          <td>{signal.keywords.join('、') || '（无关键词）'}</td>
                          <td>{formatNumber(signal.matchedRowCount)}</td>
                          <td>{formatNumber(signal.uniquePersonCount)}</td>
                          <td>{(signal.share * 100).toFixed(2)}%</td>
                          <td>{formatNumber(activeEvidence.denominator)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                <div className="section-heading tight report-missing-head">
                  <div>
                    <h4>文本字段缺失数据</h4>
                  </div>
                </div>
                <div className="analysis-table-wrap">
                  <table className="analysis-table">
                    <thead>
                      <tr>
                        <th>文本字段</th>
                        <th>非空行数</th>
                        <th>缺失行数</th>
                        <th>完整度</th>
                      </tr>
                    </thead>
                    <tbody>
                      {activeEvidence.missingFields.map((field) => (
                        <tr key={field.field}>
                          <td>{field.field}</td>
                          <td>{formatNumber(field.nonNullCount)}</td>
                          <td>{formatNumber(field.missingCount)}</td>
                          <td>
                            {field.completeness === null
                              ? '—'
                              : `${(field.completeness * 100).toFixed(2)}%`}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                <div className="analysis-limitations">
                  <span className="mapping-title">局限性与边界</span>
                  <ul>
                    {activeLimitations.map((item) => (
                      <li key={item}>{item}</li>
                    ))}
                  </ul>
                </div>
              </section>
            ) : (
              !preview && (
                <div className="card empty-state compact">
                  <h3>准备生成人员特征报告</h3>
                  <p>
                    选择数据集、人员键与文本字段，配置或选择关键词策略，然后点击“生成本地报告”。
                    本地报告无需任何模型密钥；配置模型后还可预览并生成 AI 综合解读。
                  </p>
                </div>
              )
            )}
          </div>
        </div>
      )}
    </div>
  )
}
