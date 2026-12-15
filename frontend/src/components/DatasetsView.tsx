import { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import {
  errorText,
  formatDate,
  formatNumber,
  scopeLabel,
  shortId,
  typeLabel,
} from '../format'
import type { DatasetDetail, DatasetMetadata, TaskInfo } from '../types'
import { DataTable } from './DataTable'
import {
  countDatasetNames,
  isSqlResultDataset,
  PUBLIC_TARGET,
  shortFingerprint,
  SourceFlow,
} from './DatasetMeta'
import { Spinner } from './StatusBadge'

interface DatasetsViewProps {
  datasets: DatasetMetadata[]
  tasks: TaskInfo[]
  activeTaskId: string | null
  loading: boolean
  error: string | null
  selectedId: string | null
  previewRows: number
  onSelect: (datasetId: string) => void
  onRefresh: () => Promise<void>
  onGoImport: () => void
}

function searchableText(dataset: DatasetMetadata): string {
  return [
    dataset.name,
    dataset.sourceFileName ?? '',
    dataset.sheetName ?? '',
    dataset.id,
  ]
    .join('\n')
    .toLowerCase()
}

export function DatasetsView({
  datasets,
  tasks,
  activeTaskId,
  loading,
  error,
  selectedId,
  previewRows,
  onSelect,
  onRefresh,
  onGoImport,
}: DatasetsViewProps) {
  const [detail, setDetail] = useState<DatasetDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState<string | null>(null)
  const [assignTarget, setAssignTarget] = useState('')
  const [assigning, setAssigning] = useState(false)
  const [assignError, setAssignError] = useState<string | null>(null)
  const [assignNotice, setAssignNotice] = useState<string | null>(null)
  const [pendingAssignPublic, setPendingAssignPublic] = useState(false)
  const [referenceTarget, setReferenceTarget] = useState('')
  const [referenceBusy, setReferenceBusy] = useState(false)
  const [referenceError, setReferenceError] = useState<string | null>(null)
  const [referenceNotice, setReferenceNotice] = useState<string | null>(null)
  const [pendingPublicAdd, setPendingPublicAdd] = useState(false)
  const [pendingRemoveLink, setPendingRemoveLink] = useState<string | null>(
    null,
  )
  const [search, setSearch] = useState('')

  const nameCounts = useMemo(() => countDatasetNames(datasets), [datasets])
  const needle = search.trim().toLowerCase()
  const filteredDatasets = useMemo(() => {
    if (!needle) return datasets
    return datasets.filter((item) => searchableText(item).includes(needle))
  }, [datasets, needle])

  useEffect(() => {
    setAssignError(null)
    setAssignNotice(null)
    setAssigning(false)
    setPendingAssignPublic(false)
    setReferenceError(null)
    setReferenceNotice(null)
    setReferenceBusy(false)
    setPendingPublicAdd(false)
    setPendingRemoveLink(null)
    setReferenceTarget('')
    setAssignTarget('')
    if (!selectedId) {
      setDetail(null)
      setDetailError(null)
      return
    }
    let cancelled = false
    setDetailLoading(true)
    setDetailError(null)
    setDetail(null)
    api
      .getDataset(selectedId)
      .then((next) => {
        if (cancelled) return
        setDetail(next)
        setAssignTarget(next.dataset.taskId ?? '')
      })
      .catch((nextError) => {
        if (!cancelled) {
          setDetail(null)
          setDetailError(errorText(nextError))
        }
      })
      .finally(() => {
        if (!cancelled) setDetailLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [selectedId])

  const applyUpdatedDataset = (updated: DatasetMetadata) => {
    setDetail((previous) =>
      previous ? { ...previous, dataset: updated } : previous,
    )
    setAssignTarget(updated.taskId ?? '')
  }

  const assignScope = async (confirmedPublic = false) => {
    if (!detail) return
    const nextTaskId = assignTarget || null
    if (nextTaskId === (detail.dataset.taskId ?? null)) return
    if (nextTaskId === null && !confirmedPublic) {
      setPendingAssignPublic(true)
      return
    }
    setAssigning(true)
    setAssignError(null)
    setAssignNotice(null)
    try {
      const updated = await api.assignDatasetTask(
        detail.dataset.id,
        nextTaskId,
      )
      applyUpdatedDataset(updated)
      setPendingAssignPublic(false)
      setAssignNotice(
        nextTaskId === null
          ? '归属已改为公共：所有任务都能看到该数据集；已有复用引用保持不变，Parquet 未被复制或移动。'
          : `归属已变更为${scopeLabel(nextTaskId, tasks)}；已有复用引用保持不变，Parquet 未被复制或移动。`,
      )
      await onRefresh()
    } catch (nextError) {
      setAssignError(errorText(nextError))
      setPendingAssignPublic(false)
    } finally {
      setAssigning(false)
    }
  }

  const addReference = async (confirmedPublic = false) => {
    if (!detail || !referenceTarget) return
    if (referenceTarget === PUBLIC_TARGET && !confirmedPublic) {
      setPendingPublicAdd(true)
      return
    }
    const targetTaskId =
      referenceTarget === PUBLIC_TARGET ? null : referenceTarget
    const targetLabel =
      targetTaskId === null
        ? '公共引用（所有任务可见）'
        : scopeLabel(targetTaskId, tasks)
    setReferenceBusy(true)
    setReferenceError(null)
    setReferenceNotice(null)
    try {
      const updated = await api.addDatasetLink(
        detail.dataset.id,
        targetTaskId,
      )
      applyUpdatedDataset(updated)
      setPendingPublicAdd(false)
      setReferenceTarget('')
      setReferenceNotice(
        targetTaskId === null
          ? '已添加公共引用：所有任务现在都可见该数据集，未复制或移动数据。'
          : `已添加引用到${targetLabel}，未复制或移动数据。`,
      )
      await onRefresh()
    } catch (nextError) {
      setReferenceError(errorText(nextError))
      setPendingPublicAdd(false)
    } finally {
      setReferenceBusy(false)
    }
  }

  const removeReference = async (
    taskId: string | null,
    confirmedPublic = false,
  ) => {
    if (!detail) return
    if (taskId === null && !confirmedPublic) {
      setPendingRemoveLink(PUBLIC_TARGET)
      return
    }
    setReferenceBusy(true)
    setReferenceError(null)
    setReferenceNotice(null)
    try {
      const updated = await api.removeDatasetLink(detail.dataset.id, taskId)
      applyUpdatedDataset(updated)
      setPendingRemoveLink(null)
      setReferenceNotice(
        taskId === null
          ? '已移除公共引用：其他任务不再通过该引用看到此数据集；归属与其他引用保持不变。'
          : `已移除对${scopeLabel(taskId, tasks)}的引用；数据集与归属保持不变。`,
      )
      await onRefresh()
    } catch (nextError) {
      setReferenceError(errorText(nextError))
    } finally {
      setReferenceBusy(false)
    }
  }

  const activeTaskLabel = activeTaskId
    ? scopeLabel(activeTaskId, tasks)
    : '公共'

  const ownerChanged = detail
    ? (assignTarget || null) !== (detail.dataset.taskId ?? null)
    : false
  const assignUnknownTask =
    Boolean(assignTarget) && !tasks.some((task) => task.id === assignTarget)
  const referenceIsPublic = referenceTarget === PUBLIC_TARGET

  return (
    <div className="datasets-view g-resource-view">
      <div className="page-heading">
        <div>
          <p className="eyebrow">资源库</p>
          <h2>全部数据集资源</h2>
          <p className="muted">
            汇总所有任务与公共范围的数据集；可按名称、来源文件或工作表搜索，查看
            “文件 → 工作表 → 数据集”链路、归属与复用引用。当前任务范围：
            {activeTaskLabel}。
          </p>
        </div>
        <div className="heading-actions">
          <span className="pill">{formatNumber(datasets.length)} 个数据集</span>
          {needle && (
            <span className="pill subtle">
              匹配 {formatNumber(filteredDatasets.length)}
            </span>
          )}
          <button
            type="button"
            className="button ghost small"
            onClick={() => void onRefresh()}
            disabled={loading}
          >
            {loading ? '刷新中…' : '刷新'}
          </button>
        </div>
      </div>

      {error && (
        <div className="notice error" role="alert">
          <strong>读取资源库失败</strong>
          <span>{error}</span>
        </div>
      )}

      {loading && datasets.length === 0 && (
        <div className="card loading-card">
          <Spinner label="正在读取全部数据集…" />
        </div>
      )}

      {!loading && datasets.length === 0 && !error && (
        <div className="card empty-state">
          <span className="empty-icon" aria-hidden="true">
            ◫
          </span>
          <h3>资源库还没有数据集</h3>
          <p>先上传一个 .xlsx 工作簿，选择工作表与字段类型并完成导入。</p>
          <button type="button" className="button primary" onClick={onGoImport}>
            去导入数据
          </button>
        </div>
      )}

      {datasets.length > 0 && (
        <div className="datasets-layout g-resource-layout">
          <aside className="dataset-list" aria-label="全部数据集列表">
            <div className="dataset-list-search">
              <input
                className="list-search"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="按名称、来源文件、工作表或 ID 搜索…"
                aria-label="按名称、来源文件或工作表搜索数据集"
              />
              {search && (
                <button
                  type="button"
                  className="button ghost small"
                  onClick={() => setSearch('')}
                >
                  清除
                </button>
              )}
              <span className="muted small-text">
                匹配 {formatNumber(filteredDatasets.length)} /{' '}
                {formatNumber(datasets.length)}；筛选不会清除当前选择
              </span>
            </div>
            {filteredDatasets.length === 0 && (
              <div className="list-empty muted">
                没有匹配的数据集；当前选择保持不变。
              </div>
            )}
            {filteredDatasets.map((dataset) => {
              const duplicate = (nameCounts.get(dataset.name) ?? 0) > 1
              const sqlResult = isSqlResultDataset(dataset)
              const linkedTasks = dataset.linkedTaskIds ?? []
              return (
                <button
                  type="button"
                  key={dataset.id}
                  className={`dataset-item g-resource-item${dataset.id === selectedId ? ' active' : ''}`}
                  onClick={() => onSelect(dataset.id)}
                >
                  <span className="g-resource-item-head">
                    <strong>{dataset.name}</strong>
                    <span className="g-resource-pills">
                      {duplicate && (
                        <span className="pill warning">同名 · 以 ID 区分</span>
                      )}
                      {sqlResult && <span className="pill">SQL 结果</span>}
                      <span className="pill subtle">
                        {formatNumber(dataset.rowCount)} 行
                      </span>
                    </span>
                  </span>
                  <SourceFlow dataset={dataset} />
                  <span className="dataset-item-meta g-tag-row">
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
                  <span className="dataset-item-time">
                    <code title={dataset.id}>{shortId(dataset.id)}</code> ·{' '}
                    {formatDate(dataset.importedAt)} · {dataset.columns.length}{' '}
                    列
                  </span>
                </button>
              )
            })}
          </aside>

          <section className="dataset-detail">
            {!selectedId && (
              <div className="card empty-state compact">
                <h3>选择一个数据集</h3>
                <p>
                  查看来源链路、源文件指纹、归属与引用、字段类型和前{' '}
                  {previewRows} 行预览。
                </p>
              </div>
            )}

            {selectedId && detailLoading && (
              <div className="card loading-card">
                <Spinner label="正在读取资源详情…" />
              </div>
            )}

            {detailError && (
              <div className="notice error" role="alert">
                <strong>读取数据集详情失败</strong>
                <span>{detailError}</span>
              </div>
            )}

            {detail && !detailLoading && (() => {
              const dataset = detail.dataset
              const duplicate = (nameCounts.get(dataset.name) ?? 0) > 1
              const sqlResult = isSqlResultDataset(dataset)
              const fingerprint = shortFingerprint(dataset.sourceSha256)
              const linkedTasks = dataset.linkedTaskIds ?? []
              const pendingRemoveKey = pendingRemoveLink
              return (
                <>
                  <div className="card">
                    <div className="section-heading">
                      <div>
                        <p className="eyebrow">资源详情</p>
                        <h2>{dataset.name}</h2>
                        <p className="muted">
                          数据集 ID <code title={dataset.id}>{dataset.id}</code>
                        </p>
                        {duplicate && (
                          <p className="g-dup-note">
                            存在同名数据集：请以数据集 ID 区分，同名不会互相覆盖。
                          </p>
                        )}
                        <p className="scope-line">
                          归属（所有者范围）：
                          <span
                            className={`scope-badge${dataset.taskId ? ' task' : ' public'}`}
                          >
                            {scopeLabel(dataset.taskId, tasks)}
                          </span>
                          {sqlResult && (
                            <span className="pill">SQL 结果 · 非 Excel 上传</span>
                          )}
                        </p>
                      </div>
                      <span
                        className={`pill ${sqlResult ? 'warning' : 'success'}`}
                      >
                        {sqlResult ? 'SQL 结果' : 'Parquet 可查询'}
                      </span>
                    </div>

                    <div className="g-source-panel">
                      <div className="g-source-item g-source-wide">
                        <span>来源链路</span>
                        <SourceFlow dataset={dataset} />
                        {sqlResult && (
                          <p className="muted">
                            该数据集由查询结果保存生成，不是 Excel 上传文件；在查询页保存结果时会生成新的
                            Parquet 数据集。
                          </p>
                        )}
                      </div>
                      <div className="g-source-item">
                        <span>源文件指纹（SHA-256）</span>
                        {fingerprint ? (
                          <code
                            className="g-fingerprint"
                            title={dataset.sourceSha256 ?? undefined}
                          >
                            {fingerprint}
                          </code>
                        ) : (
                          <span className="muted">
                            未记录（旧数据集或 SQL 结果）
                          </span>
                        )}
                      </div>
                    </div>

                    <div className="meta-grid">
                      <div>
                        <span>行数</span>
                        <strong>{formatNumber(dataset.rowCount)}</strong>
                      </div>
                      <div>
                        <span>字段数</span>
                        <strong>{dataset.columns.length}</strong>
                      </div>
                      <div>
                        <span>导入时间</span>
                        <strong>{formatDate(dataset.importedAt)}</strong>
                      </div>
                      <div>
                        <span>{sqlResult ? '数据来源' : '来源工作表'}</span>
                        <strong>
                          {sqlResult
                            ? 'SQL 查询结果'
                            : dataset.sheetName || '未知工作表'}
                        </strong>
                      </div>
                    </div>

                    <div className="g-panel-box">
                      <div className="g-panel-head">
                        <div>
                          <strong>归属（所有者范围）</strong>
                          <p className="muted">
                            归属决定数据集属于公共还是某个任务；变更归属不会复制或移动
                            Parquet，已有复用引用保持不变。
                          </p>
                        </div>
                      </div>
                      <div className="g-inline-form">
                        <label className="field">
                          <span>归属范围</span>
                          <select
                            className="g-select"
                            value={assignTarget}
                            disabled={assigning}
                            onChange={(event) => {
                              setAssignTarget(event.target.value)
                              setPendingAssignPublic(false)
                              setAssignError(null)
                              setAssignNotice(null)
                            }}
                            aria-label="调整数据集归属范围"
                          >
                            <option value="">公共</option>
                            {tasks.map((task) => (
                              <option key={task.id} value={task.id}>
                                任务：{task.name}
                              </option>
                            ))}
                            {assignUnknownTask && (
                              <option value={assignTarget}>
                                未知任务（{shortId(assignTarget)}）
                              </option>
                            )}
                          </select>
                        </label>
                        <button
                          type="button"
                          className="button ghost"
                          onClick={() => void assignScope()}
                          disabled={assigning || !ownerChanged}
                        >
                          {assigning ? '保存中…' : '保存归属'}
                        </button>
                      </div>
                      {pendingAssignPublic && (
                        <div className="g-confirm-bar" role="alert">
                          <span>
                            确认把归属改为公共？所有任务都能看到该数据集；已有引用保持不变。
                          </span>
                          <div className="g-confirm-actions">
                            <button
                              type="button"
                              className="button primary small"
                              onClick={() => void assignScope(true)}
                              disabled={assigning}
                            >
                              确认改为公共归属
                            </button>
                            <button
                              type="button"
                              className="button ghost small"
                              onClick={() => setPendingAssignPublic(false)}
                              disabled={assigning}
                            >
                              取消
                            </button>
                          </div>
                        </div>
                      )}
                      {assignNotice && (
                        <div className="notice success" role="status">
                          <span>{assignNotice}</span>
                        </div>
                      )}
                      {assignError && (
                        <div className="notice error" role="alert">
                          <span>{assignError}</span>
                        </div>
                      )}
                    </div>

                    <div className="g-panel-box">
                      <div className="g-panel-head">
                        <div>
                          <strong>复用引用（不复制、不移动）</strong>
                          <p className="muted">
                            引用只增加可见范围：公共引用对所有任务可见；任务引用仅对该任务可见。移除引用不会删除数据集，也不改变归属。
                          </p>
                        </div>
                      </div>
                      <div className="reference-chips">
                        {dataset.linkedPublic && (
                          <span className="reference-chip">
                            公共引用（所有任务可见）
                            <button
                              type="button"
                              onClick={() => void removeReference(null)}
                              disabled={referenceBusy}
                              aria-label="移除公共引用"
                            >
                              移除公共引用
                            </button>
                          </span>
                        )}
                        {linkedTasks.map((taskId) => (
                          <span className="reference-chip" key={taskId}>
                            引用：{scopeLabel(taskId, tasks)}
                            <button
                              type="button"
                              onClick={() => void removeReference(taskId)}
                              disabled={referenceBusy}
                              aria-label={`移除对 ${scopeLabel(taskId, tasks)} 的引用`}
                            >
                              移除引用
                            </button>
                          </span>
                        ))}
                        {!dataset.linkedPublic && linkedTasks.length === 0 && (
                          <span className="muted small-text">暂无额外引用</span>
                        )}
                      </div>

                      {pendingRemoveKey === PUBLIC_TARGET && (
                        <div className="g-confirm-bar" role="alert">
                          <span>
                            确认移除公共引用？移除后其他任务不再通过该引用看到此数据集；归属与其他引用保持不变。
                          </span>
                          <div className="g-confirm-actions">
                            <button
                              type="button"
                              className="button primary small"
                              onClick={() => void removeReference(null, true)}
                              disabled={referenceBusy}
                            >
                              确认移除公共引用
                            </button>
                            <button
                              type="button"
                              className="button ghost small"
                              onClick={() => setPendingRemoveLink(null)}
                              disabled={referenceBusy}
                            >
                              取消
                            </button>
                          </div>
                        </div>
                      )}

                      <div className="g-inline-form">
                        <label className="field">
                          <span>选择目标任务</span>
                          <select
                            className="g-select"
                            value={referenceTarget}
                            disabled={referenceBusy}
                            onChange={(event) => {
                              setReferenceTarget(event.target.value)
                              setPendingPublicAdd(false)
                              setReferenceError(null)
                              setReferenceNotice(null)
                            }}
                            aria-label="选择添加引用的目标任务"
                          >
                            <option value="">请选择目标任务…</option>
                            {tasks.map((task) => (
                              <option key={task.id} value={task.id}>
                                任务：{task.name}
                              </option>
                            ))}
                            <option value={PUBLIC_TARGET}>
                              公共引用（所有任务可见）
                            </option>
                          </select>
                        </label>
                        <button
                          type="button"
                          className="button ghost"
                          onClick={() => void addReference()}
                          disabled={referenceBusy || !referenceTarget}
                        >
                          {referenceBusy
                            ? '处理中…'
                            : referenceIsPublic
                              ? '添加公共引用'
                              : '添加引用'}
                        </button>
                      </div>
                      {referenceIsPublic && (
                        <p className="g-warning-text">
                          注意：公共引用会让所有任务都看到该数据集；添加前会再次确认。
                        </p>
                      )}
                      {pendingPublicAdd && (
                        <div className="g-confirm-bar" role="alert">
                          <span>
                            确认添加公共引用？这会让所有任务都能看到该数据集，不会复制或移动数据。
                          </span>
                          <div className="g-confirm-actions">
                            <button
                              type="button"
                              className="button primary small"
                              onClick={() => void addReference(true)}
                              disabled={referenceBusy}
                            >
                              确认添加公共引用
                            </button>
                            <button
                              type="button"
                              className="button ghost small"
                              onClick={() => setPendingPublicAdd(false)}
                              disabled={referenceBusy}
                            >
                              取消
                            </button>
                          </div>
                        </div>
                      )}
                      {referenceNotice && (
                        <div className="notice success" role="status">
                          <span>{referenceNotice}</span>
                        </div>
                      )}
                      {referenceError && (
                        <div className="notice error" role="alert">
                          <span>{referenceError}</span>
                        </div>
                      )}
                    </div>

                    <div className="column-tags">
                      {dataset.columns.map((column) => (
                        <span className="column-tag" key={column.name}>
                          <span>{column.name}</span>
                          <em>{typeLabel(column.type)}</em>
                        </span>
                      ))}
                    </div>
                  </div>

                  <div className="card">
                    <div className="section-heading tight">
                      <div>
                        <h3>数据预览</h3>
                        <p className="muted">
                          最多显示 {previewRows} 行
                          {detail.preview.truncated ? '（结果已截断）' : ''}
                          ，金额以精确十进制文本返回。
                        </p>
                      </div>
                      <span className="pill subtle">
                        {formatNumber(detail.preview.rows.length)} 行
                      </span>
                    </div>
                    <DataTable
                      columns={detail.preview.columns}
                      rows={detail.preview.rows}
                      emptyText="该数据集没有数据行"
                      maxHeight={520}
                    />
                  </div>
                </>
              )
            })()}
          </section>
        </div>
      )}
    </div>
  )
}
