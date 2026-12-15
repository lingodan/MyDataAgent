import { useEffect, useMemo, useState, type FormEvent } from 'react'
import { api } from '../api'
import { errorText, formatDate, formatNumber, scopeLabel, shortId } from '../format'
import type { DatasetMetadata, TaskInfo } from '../types'
import {
  countDatasetNames,
  datasetVisibleInScope,
  isSqlResultDataset,
  relationInScope,
  SourceFlow,
  type ScopeRelation,
} from './DatasetMeta'
import { Spinner } from './StatusBadge'

interface TaskViewProps {
  tasks: TaskInfo[]
  activeTaskId: string | null
  datasets: DatasetMetadata[]
  loading: boolean
  error: string | null
  onCreateTask: (name: string) => Promise<TaskInfo>
  onOpenTask: (taskId: string | null) => void
  onOpenDataset: (datasetId: string) => void
  onRefresh: () => Promise<void>
  onGoImport: () => void
}

interface ScopeCounts {
  owned: number
  referenced: number
  publicVisible: number
  total: number
}

function summarizeScope(
  datasets: DatasetMetadata[],
  scopeId: string | null,
): ScopeCounts {
  const counts: ScopeCounts = {
    owned: 0,
    referenced: 0,
    publicVisible: 0,
    total: datasets.length,
  }
  for (const dataset of datasets) {
    const relation = relationInScope(dataset, scopeId)
    if (relation === 'owned') counts.owned += 1
    else if (relation === 'referenced') counts.referenced += 1
    else counts.publicVisible += 1
  }
  return counts
}

function relationLabel(relation: ScopeRelation, scopeId: string | null): string {
  if (scopeId === null) {
    return relation === 'owned' ? '公共归属' : '公共引用'
  }
  if (relation === 'owned') return '任务自有'
  if (relation === 'referenced') return '任务引用'
  return '公共可见'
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

export function TaskView({
  tasks,
  activeTaskId,
  datasets,
  loading,
  error,
  onCreateTask,
  onOpenTask,
  onOpenDataset,
  onRefresh,
  onGoImport,
}: TaskViewProps) {
  const [selectedScope, setSelectedScope] = useState<string | null>(activeTaskId)
  const [newName, setNewName] = useState('')
  const [creating, setCreating] = useState(false)
  const [createError, setCreateError] = useState<string | null>(null)
  const [refSearch, setRefSearch] = useState('')
  const [busyKey, setBusyKey] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const [actionNotice, setActionNotice] = useState<string | null>(null)
  const [pendingRemovePublic, setPendingRemovePublic] = useState<string | null>(
    null,
  )
  const [pendingAddPublic, setPendingAddPublic] = useState<string | null>(null)

  useEffect(() => {
    setSelectedScope(activeTaskId)
  }, [activeTaskId])

  useEffect(() => {
    setActionError(null)
    setActionNotice(null)
    setRefSearch('')
    setPendingRemovePublic(null)
    setPendingAddPublic(null)
  }, [selectedScope])

  const nameCounts = useMemo(() => countDatasetNames(datasets), [datasets])

  const selectedTask =
    selectedScope !== null
      ? (tasks.find((task) => task.id === selectedScope) ?? null)
      : null
  const isPublicScope = selectedScope === null
  const scopeName = isPublicScope
    ? '公共范围'
    : (selectedTask?.name ?? '未知任务')
  const selectedIsActive = activeTaskId === selectedScope

  const visibleDatasets = useMemo(
    () =>
      datasets
        .filter((dataset) => datasetVisibleInScope(dataset, selectedScope))
        .sort((left, right) => {
          const order: Record<ScopeRelation, number> = {
            owned: 0,
            referenced: 1,
            public: 2,
          }
          const diff =
            order[relationInScope(left, selectedScope)] -
            order[relationInScope(right, selectedScope)]
          if (diff !== 0) return diff
          return left.name.localeCompare(right.name, 'zh-CN')
        }),
    [datasets, selectedScope],
  )
  const selectedCounts = useMemo(
    () => summarizeScope(visibleDatasets, selectedScope),
    [visibleDatasets, selectedScope],
  )

  const publicCounts = useMemo(() => {
    const visible = datasets.filter((dataset) =>
      datasetVisibleInScope(dataset, null),
    )
    return summarizeScope(visible, null)
  }, [datasets])

  const taskSummaries = useMemo(
    () =>
      tasks.map((task) => {
        const visible = datasets.filter((dataset) =>
          datasetVisibleInScope(dataset, task.id),
        )
        return { task, counts: summarizeScope(visible, task.id) }
      }),
    [tasks, datasets],
  )

  const candidates = useMemo(() => {
    const needle = refSearch.trim().toLowerCase()
    return datasets
      .filter((dataset) => !datasetVisibleInScope(dataset, selectedScope))
      .filter(
        (dataset) => !needle || searchableText(dataset).includes(needle),
      )
      .sort((left, right) => left.name.localeCompare(right.name, 'zh-CN'))
  }, [datasets, selectedScope, refSearch])

  const submitCreate = async (event: FormEvent) => {
    event.preventDefault()
    const name = newName.trim()
    if (!name) {
      setCreateError('请输入任务名称')
      return
    }
    setCreating(true)
    setCreateError(null)
    try {
      const created = await onCreateTask(name)
      setNewName('')
      setSelectedScope(created.id)
    } catch (nextError) {
      setCreateError(errorText(nextError))
    } finally {
      setCreating(false)
    }
  }

  const openScope = (taskId: string | null) => {
    setSelectedScope(taskId)
    onOpenTask(taskId)
  }

  const addReference = async (
    dataset: DatasetMetadata,
    confirmedPublic = false,
  ) => {
    if (selectedScope === null && !confirmedPublic) {
      setPendingAddPublic(dataset.id)
      return
    }
    setBusyKey(dataset.id)
    setActionError(null)
    setActionNotice(null)
    try {
      await api.addDatasetLink(dataset.id, selectedScope)
      setPendingAddPublic(null)
      setActionNotice(
        selectedScope === null
          ? `已为「${dataset.name}」添加公共引用：所有任务现在都可见；未复制或移动数据。`
          : `已将「${dataset.name}」引用到任务「${scopeName}」；未复制或移动数据。`,
      )
      await onRefresh()
    } catch (nextError) {
      setActionError(errorText(nextError))
      setPendingAddPublic(null)
    } finally {
      setBusyKey(null)
    }
  }

  const removeReference = async (
    dataset: DatasetMetadata,
    confirmedPublic = false,
  ) => {
    if (selectedScope === null && !confirmedPublic) {
      setPendingRemovePublic(dataset.id)
      return
    }
    setBusyKey(dataset.id)
    setActionError(null)
    setActionNotice(null)
    try {
      await api.removeDatasetLink(dataset.id, selectedScope)
      setPendingRemovePublic(null)
      setActionNotice(
        selectedScope === null
          ? `已移除「${dataset.name}」的公共引用；其他归属与引用保持不变。`
          : `已移除「${dataset.name}」对任务「${scopeName}」的引用；数据集与归属保持不变。`,
      )
      await onRefresh()
    } catch (nextError) {
      setActionError(errorText(nextError))
    } finally {
      setBusyKey(null)
    }
  }

  return (
    <div className="g-task-layout">
      <aside className="card g-task-side" aria-label="任务列表">
        <div className="section-heading tight">
          <div>
            <p className="eyebrow">任务目录</p>
            <h2>任务管理</h2>
            <p className="muted">
              创建或打开命名任务，查看任务自有、任务引用与公共可见数据集。
            </p>
          </div>
        </div>

        <form className="g-task-create" onSubmit={(event) => void submitCreate(event)}>
          <input
            value={newName}
            onChange={(event) => setNewName(event.target.value)}
            placeholder="输入新任务名称…"
            maxLength={120}
            aria-label="新任务名称"
            disabled={creating}
          />
          <button
            type="submit"
            className="button primary small"
            disabled={creating}
          >
            {creating ? '创建中…' : '创建并打开'}
          </button>
        </form>
        {createError && (
          <div className="notice error" role="alert">
            <span>{createError}</span>
          </div>
        )}

        <div className="g-task-list">
          <div
            className={`g-task-card${selectedScope === null ? ' active' : ''}`}
          >
            <button
              type="button"
              className="g-task-card-main"
              onClick={() => setSelectedScope(null)}
            >
              <span className="g-task-card-top">
                <strong>公共范围</strong>
                {activeTaskId === null && <span className="pill success">当前</span>}
              </span>
              <span className="g-task-card-counts">
                <span className="g-count-chip">归属 {publicCounts.owned}</span>
                <span className="g-count-chip">
                  公共引用 {publicCounts.referenced}
                </span>
              </span>
              <span className="g-task-card-meta">
                所有任务都能看到公共归属与公共引用的数据集
              </span>
            </button>
            <div className="g-task-card-actions">
              {activeTaskId === null ? (
                <span className="g-task-current-note">当前任务范围</span>
              ) : (
                <button
                  type="button"
                  className="button ghost small"
                  onClick={() => openScope(null)}
                >
                  打开公共范围
                </button>
              )}
            </div>
          </div>

          {taskSummaries.map(({ task, counts }) => (
            <div
              className={`g-task-card${selectedScope === task.id ? ' active' : ''}`}
              key={task.id}
            >
              <button
                type="button"
                className="g-task-card-main"
                onClick={() => setSelectedScope(task.id)}
              >
                <span className="g-task-card-top">
                  <strong>{task.name}</strong>
                  {activeTaskId === task.id && (
                    <span className="pill success">当前</span>
                  )}
                </span>
                <span className="g-task-card-counts">
                  <span className="g-count-chip">归属 {counts.owned}</span>
                  <span className="g-count-chip">引用 {counts.referenced}</span>
                  <span className="g-count-chip">公共 {counts.publicVisible}</span>
                </span>
                <span className="g-task-card-meta">
                  <code title={task.id}>{shortId(task.id)}</code> · 创建于{' '}
                  {formatDate(task.createdAt)}
                </span>
              </button>
              <div className="g-task-card-actions">
                {activeTaskId === task.id ? (
                  <span className="g-task-current-note">当前任务范围</span>
                ) : (
                  <button
                    type="button"
                    className="button ghost small"
                    onClick={() => openScope(task.id)}
                  >
                    打开任务
                  </button>
                )}
              </div>
            </div>
          ))}

          {taskSummaries.length === 0 && (
            <div className="list-empty muted">
              还没有命名任务。输入名称创建第一个任务，或继续使用公共范围。
            </div>
          )}
        </div>
      </aside>

      <section className="g-task-detail" aria-label="任务详情">
        <div className="card">
          <div className="section-heading">
            <div>
              <p className="eyebrow">
                {isPublicScope ? '公共范围' : '任务视图'}
              </p>
              <h2>{scopeName}</h2>
              <p className="muted">
                {isPublicScope
                  ? '公共范围显示公共归属与公共引用的数据集；任务自有数据集不会出现在这里。'
                  : `显示「${scopeName}」自有、引用到该任务，以及通过公共归属/公共引用可见的数据集。`}
              </p>
              {!isPublicScope && selectedTask && (
                <p className="scope-line">
                  任务 ID <code title={selectedTask.id}>{selectedTask.id}</code>
                </p>
              )}
            </div>
            <div className="heading-actions">
              {selectedIsActive ? (
                <span className="pill success">当前任务范围</span>
              ) : (
                <button
                  type="button"
                  className="button primary small"
                  onClick={() => openScope(selectedScope)}
                >
                  {isPublicScope ? '打开公共范围' : '打开任务'}
                </button>
              )}
              <button
                type="button"
                className="button ghost small"
                onClick={onGoImport}
              >
                去导入数据
              </button>
            </div>
          </div>

          {error && (
            <div className="notice error" role="alert">
              <strong>读取全部数据集失败</strong>
              <span>{error}</span>
            </div>
          )}
          {actionError && (
            <div className="notice error" role="alert">
              <span>{actionError}</span>
            </div>
          )}
          {actionNotice && (
            <div className="notice success" role="status">
              <span>{actionNotice}</span>
            </div>
          )}

          {loading && datasets.length === 0 ? (
            <div className="loading-card">
              <Spinner label="正在读取任务关联数据集…" />
            </div>
          ) : (
            <div className="g-task-summary">
              <div className="g-summary-card">
                <span>{isPublicScope ? '公共归属' : '任务自有'}</span>
                <strong>{formatNumber(selectedCounts.owned)}</strong>
                <em>归属就在当前范围</em>
              </div>
              <div className="g-summary-card">
                <span>{isPublicScope ? '公共引用' : '任务引用'}</span>
                <strong>{formatNumber(selectedCounts.referenced)}</strong>
                <em>通过引用复用，不复制文件</em>
              </div>
              {!isPublicScope && (
                <div className="g-summary-card">
                  <span>公共可见</span>
                  <strong>{formatNumber(selectedCounts.publicVisible)}</strong>
                  <em>公共归属或公共引用</em>
                </div>
              )}
              <div className="g-summary-card">
                <span>可见总数</span>
                <strong>{formatNumber(selectedCounts.total)}</strong>
                <em>当前范围可用的数据集</em>
              </div>
            </div>
          )}
        </div>

        <div className="card">
          <div className="section-heading tight">
            <div>
              <p className="eyebrow">关联数据集</p>
              <h3>当前范围可见的数据集</h3>
              <p className="muted">
                归属、引用与公共可见会以标签区分；重名数据集请以 ID 区分。
              </p>
            </div>
            <span className="pill subtle">
              {formatNumber(visibleDatasets.length)} 个
            </span>
          </div>

          {visibleDatasets.length === 0 && !loading ? (
            <div className="g-empty-inline">
              <p className="muted">
                「{scopeName}」当前还没有关联数据集。可以到导入页导入新数据，或在下方把已有数据集引用到本范围。
              </p>
              <button
                type="button"
                className="button ghost small"
                onClick={onGoImport}
              >
                去导入数据
              </button>
            </div>
          ) : (
            <div className="g-assoc-list">
              {visibleDatasets.map((dataset) => {
                const relation = relationInScope(dataset, selectedScope)
                const duplicate = (nameCounts.get(dataset.name) ?? 0) > 1
                const sqlResult = isSqlResultDataset(dataset)
                const linkedPublic = Boolean(dataset.linkedPublic)
                const linkedTasks = dataset.linkedTaskIds ?? []
                const canRemoveReference = relation === 'referenced'
                return (
                  <div className="g-assoc-item" key={dataset.id}>
                    <div className="g-assoc-main">
                      <div className="g-assoc-title">
                        <strong>{dataset.name}</strong>
                        {duplicate && (
                          <span className="pill warning">同名 · 以 ID 区分</span>
                        )}
                        {sqlResult && <span className="pill">SQL 结果</span>}
                        <span className={`g-relation-tag ${relation}`}>
                          {relationLabel(relation, selectedScope)}
                        </span>
                      </div>
                      <SourceFlow dataset={dataset} />
                      <div className="g-tag-row">
                        <span
                          className={`scope-badge${dataset.taskId ? ' task' : ' public'}`}
                        >
                          归属：{scopeLabel(dataset.taskId, tasks)}
                        </span>
                        {linkedPublic && (
                          <span className="scope-badge public">公共引用</span>
                        )}
                        {linkedTasks.map((taskId) => (
                          <span className="scope-badge task" key={taskId}>
                            引用：{scopeLabel(taskId, tasks)}
                          </span>
                        ))}
                      </div>
                      <div className="g-assoc-meta">
                        <code title={dataset.id}>{shortId(dataset.id)}</code> ·{' '}
                        {formatNumber(dataset.rowCount)} 行 ·{' '}
                        {dataset.columns.length} 列 ·{' '}
                        {formatDate(dataset.importedAt)}
                      </div>
                      {pendingRemovePublic === dataset.id && (
                        <div className="g-confirm-bar" role="alert">
                          <span>
                            移除公共引用后，所有任务将不再通过该引用看到此数据集；归属与其他引用保持不变。
                          </span>
                          <div className="g-confirm-actions">
                            <button
                              type="button"
                              className="button primary small"
                              onClick={() =>
                                void removeReference(dataset, true)
                              }
                              disabled={busyKey === dataset.id}
                            >
                              确认移除
                            </button>
                            <button
                              type="button"
                              className="button ghost small"
                              onClick={() => setPendingRemovePublic(null)}
                              disabled={busyKey === dataset.id}
                            >
                              取消
                            </button>
                          </div>
                        </div>
                      )}
                    </div>
                    <div className="g-assoc-actions">
                      <button
                        type="button"
                        className="button ghost small"
                        onClick={() => onOpenDataset(dataset.id)}
                      >
                        查看资源
                      </button>
                      {canRemoveReference && (
                        <button
                          type="button"
                          className="button ghost small danger"
                          onClick={() => void removeReference(dataset)}
                          disabled={busyKey === dataset.id}
                        >
                          {busyKey === dataset.id ? '处理中…' : '移除引用'}
                        </button>
                      )}
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </div>

        <div className="card">
          <div className="section-heading tight">
            <div>
              <p className="eyebrow">添加引用</p>
              <h3>
                {isPublicScope
                  ? '引用数据集到公共范围'
                  : `引用数据集到任务「${scopeName}」`}
              </h3>
              <p className="muted">
                引用通过现有链接 API 完成，不复制、不移动 Parquet，也不改变数据集归属。
                {isPublicScope &&
                  ' 公共引用会让所有任务都可见，添加前会再次确认。'}
              </p>
            </div>
            <span className="pill subtle">
              {formatNumber(candidates.length)} 个可添加
            </span>
          </div>

          <div className="g-candidate-toolbar">
            <input
              className="list-search"
              value={refSearch}
              onChange={(event) => {
                setRefSearch(event.target.value)
                setPendingAddPublic(null)
              }}
              placeholder="搜索名称、来源文件、工作表或 ID…"
              aria-label="搜索可添加引用的数据集"
            />
            {refSearch && (
              <button
                type="button"
                className="button ghost small"
                onClick={() => setRefSearch('')}
              >
                清除
              </button>
            )}
          </div>

          {candidates.length === 0 ? (
            <div className="g-empty-inline">
              <p className="muted">
                {refSearch.trim()
                  ? `没有与「${refSearch.trim()}」匹配且尚未在本范围可见的数据集。`
                  : '所有数据集都已在本范围可见或归属；没有需要额外引用的数据集。'}
              </p>
            </div>
          ) : (
            <div className="g-candidate-list">
              {candidates.map((dataset) => {
                const duplicate = (nameCounts.get(dataset.name) ?? 0) > 1
                const sqlResult = isSqlResultDataset(dataset)
                return (
                  <div className="g-candidate-item" key={dataset.id}>
                    <div className="g-candidate-main">
                      <div className="g-assoc-title">
                        <strong>{dataset.name}</strong>
                        {duplicate && (
                          <span className="pill warning">同名 · 以 ID 区分</span>
                        )}
                        {sqlResult && <span className="pill">SQL 结果</span>}
                      </div>
                      <SourceFlow dataset={dataset} inline />
                      <div className="g-tag-row">
                        <span
                          className={`scope-badge${dataset.taskId ? ' task' : ' public'}`}
                        >
                          归属：{scopeLabel(dataset.taskId, tasks)}
                        </span>
                        {dataset.linkedPublic && (
                          <span className="scope-badge public">公共引用</span>
                        )}
                        {(dataset.linkedTaskIds ?? []).map((taskId) => (
                          <span className="scope-badge task" key={taskId}>
                            引用：{scopeLabel(taskId, tasks)}
                          </span>
                        ))}
                        <code title={dataset.id}>{shortId(dataset.id)}</code>
                      </div>
                      {pendingAddPublic === dataset.id && (
                        <div className="g-confirm-bar" role="alert">
                          <span>
                            将添加公共引用：所有任务都能看到「{dataset.name}」，不复制或移动数据。
                          </span>
                          <div className="g-confirm-actions">
                            <button
                              type="button"
                              className="button primary small"
                              onClick={() => void addReference(dataset, true)}
                              disabled={busyKey === dataset.id}
                            >
                              确认添加公共引用
                            </button>
                            <button
                              type="button"
                              className="button ghost small"
                              onClick={() => setPendingAddPublic(null)}
                              disabled={busyKey === dataset.id}
                            >
                              取消
                            </button>
                          </div>
                        </div>
                      )}
                    </div>
                    <div className="g-assoc-actions">
                      <button
                        type="button"
                        className="button primary small"
                        onClick={() => void addReference(dataset)}
                        disabled={busyKey === dataset.id}
                      >
                        {busyKey === dataset.id
                          ? '处理中…'
                          : isPublicScope
                            ? '添加公共引用'
                            : '添加引用'}
                      </button>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      </section>
    </div>
  )
}
