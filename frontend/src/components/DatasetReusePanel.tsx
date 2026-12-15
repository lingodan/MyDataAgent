import { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import {
  errorText,
  formatDate,
  formatNumber,
  isDatasetVisible,
  scopeLabel,
  shortId,
} from '../format'
import type { DatasetMetadata, TaskInfo } from '../types'
import { datasetNameKey } from './importNaming'
import { Spinner } from './StatusBadge'

interface DatasetReusePanelProps {
  datasets: DatasetMetadata[]
  tasks: TaskInfo[]
  activeTaskId: string | null
  loading: boolean
  onRefresh: () => Promise<void>
  onOpenDataset: (datasetId: string) => void
  onOpenQuery: (datasetId: string) => void
}

export function DatasetReusePanel({
  datasets,
  tasks,
  activeTaskId,
  loading,
  onRefresh,
  onOpenDataset,
  onOpenQuery,
}: DatasetReusePanelProps) {
  const [search, setSearch] = useState('')
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [adding, setAdding] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [mobileOpen, setMobileOpen] = useState(false)

  useEffect(() => {
    const available = new Set(datasets.map((item) => item.id))
    setSelectedIds((previous) => previous.filter((id) => available.has(id)))
  }, [datasets])

  useEffect(() => {
    if (!mobileOpen) return
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setMobileOpen(false)
    }
    window.addEventListener('keydown', handleKey)
    return () => window.removeEventListener('keydown', handleKey)
  }, [mobileOpen])

  const nameCounts = useMemo(() => {
    const counts = new Map<string, number>()
    for (const dataset of datasets) {
      const key = datasetNameKey(dataset.name)
      if (!key) continue
      counts.set(key, (counts.get(key) ?? 0) + 1)
    }
    return counts
  }, [datasets])

  const needle = datasetNameKey(search)
  const filtered = useMemo(() => {
    if (!needle) return datasets
    return datasets.filter((dataset) => {
      const haystack = [
        dataset.name,
        dataset.sourceFileName,
        dataset.sheetName,
        scopeLabel(dataset.taskId, tasks),
        ...(dataset.linkedTaskIds ?? []).map((taskId) => scopeLabel(taskId, tasks)),
      ]
      return haystack.some((value) => datasetNameKey(value).includes(needle))
    })
  }, [datasets, needle, tasks])

  const activeTask = tasks.find((item) => item.id === activeTaskId) ?? null
  const targetLabel = activeTask ? `任务「${activeTask.name}」` : '公共范围'

  const toggle = (datasetId: string) => {
    setMessage(null)
    setError(null)
    setSelectedIds((previous) =>
      previous.includes(datasetId)
        ? previous.filter((id) => id !== datasetId)
        : [...previous, datasetId],
    )
  }

  const selectAllVisible = () => {
    setMessage(null)
    setError(null)
    setSelectedIds(filtered.map((item) => item.id))
  }

  const addSelected = async () => {
    if (selectedIds.length === 0 || adding) return
    setAdding(true)
    setError(null)
    setMessage(null)
    const failures: string[] = []
    let added = 0
    for (const datasetId of selectedIds) {
      try {
        await api.addDatasetLink(datasetId, activeTaskId)
        added += 1
      } catch (nextError) {
        failures.push(errorText(nextError))
      }
    }
    try {
      await onRefresh()
    } catch {
      // Refresh errors are surfaced by the parent dataset list.
    }
    setAdding(false)
    if (failures.length > 0) {
      setError(
        `已添加 ${added} 个引用，${failures.length} 个失败：${failures[0]}`,
      )
    } else {
      setMessage(`已将 ${added} 个数据集引用到${targetLabel}，原始文件未被复制或移动。`)
      setSelectedIds([])
    }
  }

  const openDataset = (datasetId: string) => {
    setMobileOpen(false)
    onOpenDataset(datasetId)
  }

  const openQuery = (datasetId: string) => {
    setMobileOpen(false)
    onOpenQuery(datasetId)
  }

  return (
    <>
      {mobileOpen && (
        <button
          type="button"
          className="reuse-drawer-backdrop"
          aria-label="关闭现有数据集抽屉"
          onClick={() => setMobileOpen(false)}
        />
      )}
      <section
        className={`card reuse-panel workspace-sidebar${mobileOpen ? ' mobile-open' : ''}`}
        aria-label="现有数据集复用"
      >
        <button
          type="button"
          className="reuse-mobile-toggle"
          aria-expanded={mobileOpen}
          aria-controls="dataset-reuse-panel-body"
          onClick={() => setMobileOpen((previous) => !previous)}
        >
          <span>现有数据集</span>
          <span className="reuse-mobile-count">
            {formatNumber(datasets.length)} 个
            {selectedIds.length > 0 ? ` · 已选 ${selectedIds.length}` : ''}
          </span>
          <span className="reuse-mobile-action" aria-hidden="true">
            {mobileOpen ? '收起' : '展开'}
          </span>
        </button>

        <div className="reuse-panel-body" id="dataset-reuse-panel-body">
          <div className="reuse-panel-head">
            <div>
              <p className="eyebrow">数据集复用</p>
              <h2>现有数据集</h2>
              <p
                className="muted reuse-panel-desc"
                title="直接引用已有数据集，不会复制或移动原始 Parquet 文件；公共数据集对所有任务可见，引用可单独移除且不影响数据集归属。"
              >
                引用数据集到{targetLabel}，不复制或移动原始文件。
              </p>
            </div>
            <div className="reuse-head-meta">
              <span className="pill subtle">
                共 {formatNumber(datasets.length)} 个
                {needle ? ` · 匹配 ${formatNumber(filtered.length)} 个` : ''}
              </span>
              {loading && <Spinner label="刷新中…" />}
            </div>
          </div>

          <div className="reuse-toolbar workspace-toolbar">
            <div className="iw-search-row">
              <input
                className="list-search"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="搜索名称、文件、工作表…"
                aria-label="搜索现有数据集名称、来源文件或工作表"
              />
              {search && (
                <button
                  type="button"
                  className="button ghost small iw-search-clear"
                  onClick={() => setSearch('')}
                >
                  清除
                </button>
              )}
            </div>
            <div className="iw-toolbar-row">
              <button
                type="button"
                className="button ghost small"
                onClick={selectAllVisible}
                disabled={filtered.length === 0}
              >
                全选当前结果
              </button>
              {selectedIds.length > 0 && (
                <button
                  type="button"
                  className="button ghost small"
                  onClick={() => {
                    setSelectedIds([])
                    setMessage(null)
                    setError(null)
                  }}
                  disabled={adding}
                >
                  取消已选
                </button>
              )}
            </div>
            <button
              type="button"
              className="button primary small iw-add-selected"
              onClick={() => void addSelected()}
              disabled={adding || selectedIds.length === 0}
            >
              {adding
                ? '添加中…'
                : activeTask
                  ? `添加到当前任务（已选 ${selectedIds.length}）`
                  : `添加到公共范围（已选 ${selectedIds.length}）`}
            </button>
          </div>

          {message && (
            <div className="notice success" role="status">
              <span>{message}</span>
            </div>
          )}
          {error && (
            <div className="notice error" role="alert">
              <span>{error}</span>
            </div>
          )}

          {!loading && datasets.length === 0 && (
            <div className="reuse-empty muted">
              还没有可复用的数据集。上传并导入首个 .xlsx 工作簿后，这里会显示全部数据集。
            </div>
          )}

          {datasets.length > 0 && filtered.length === 0 && (
            <div className="reuse-empty muted">
              没有匹配「{search.trim()}」的数据集；当前已选 {selectedIds.length} 个保持不变。
            </div>
          )}

          {filtered.length > 0 && (
            <div className="reuse-list" role="list">
              {filtered.map((dataset) => {
                const checked = selectedIds.includes(dataset.id)
                const visible = isDatasetVisible(dataset, activeTaskId)
                const duplicate =
                  (nameCounts.get(datasetNameKey(dataset.name)) ?? 0) > 1
                const linkedTasks = dataset.linkedTaskIds ?? []
                return (
                  <div
                    className={`reuse-item${checked ? ' selected' : ''}`}
                    key={dataset.id}
                    role="listitem"
                  >
                    <label className="reuse-check">
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggle(dataset.id)}
                        aria-label={`选择数据集 ${dataset.name}`}
                      />
                      <span className="reuse-body">
                        <span className="reuse-title">
                          <strong title={dataset.name}>{dataset.name}</strong>
                          {duplicate && <span className="pill warning">同名</span>}
                          {visible ? (
                            <span className="pill subtle">当前范围可见</span>
                          ) : (
                            <span className="pill">未在当前范围</span>
                          )}
                        </span>
                        <span className="reuse-meta">
                          <span
                            className={`scope-badge${dataset.taskId ? ' task' : ' public'}`}
                          >
                            归属：{scopeLabel(dataset.taskId, tasks)}
                          </span>
                          {dataset.linkedPublic && (
                            <span className="scope-badge public">公共引用</span>
                          )}
                          {linkedTasks.map((taskId) => (
                            <span className="scope-badge task" key={taskId}>
                              引用：{scopeLabel(taskId, tasks)}
                            </span>
                          ))}
                        </span>
                        <span className="reuse-meta reuse-meta-source">
                          <span title={dataset.sourceFileName}>
                            文件：{dataset.sourceFileName}
                          </span>
                          <span title={dataset.sheetName}>
                            工作表：{dataset.sheetName}
                          </span>
                        </span>
                        <span className="reuse-meta">
                          <span>{formatNumber(dataset.rowCount)} 行</span>
                          <span>
                            <code>{shortId(dataset.id)}</code> ·{' '}
                            {formatDate(dataset.importedAt)}
                          </span>
                        </span>
                      </span>
                    </label>
                    <div className="reuse-actions">
                      <button
                        type="button"
                        className="button ghost small"
                        onClick={() => openDataset(dataset.id)}
                        title="查看数据集详情"
                      >
                        查看数据集
                      </button>
                      <button
                        type="button"
                        className="button ghost small"
                        onClick={() => openQuery(dataset.id)}
                        disabled={!visible}
                        title={
                          visible
                            ? '切换到查询分析并选中该数据集'
                            : '请先添加该数据集到当前范围，再切换到查询'
                        }
                      >
                        去查询
                      </button>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      </section>
    </>
  )
}
