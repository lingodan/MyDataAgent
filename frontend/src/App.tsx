import { useCallback, useEffect, useState } from 'react'
import { api } from './api'
import { SETTINGS_LEFT_EVENT } from './providerConfig'
import { AnalysisView } from './components/AnalysisView'
import { DatasetsView } from './components/DatasetsView'
import { ImportView } from './components/ImportView'
import { ManualDrawer } from './components/ManualDrawer'
import { QueryView } from './components/QueryView'
import { SettingsOverlay } from './components/SettingsOverlay'
import { TaskView } from './components/TaskView'
import { errorText, formatNumber } from './format'
import type { DatasetMetadata, HealthResponse, TaskInfo } from './types'
import './global-ui.css'

type Perspective = 'tasks' | 'resources'
type WorkspaceTab = 'import' | 'tasks' | 'query' | 'analysis'

const WORKSPACE_TABS: Array<{
  key: WorkspaceTab
  label: string
  hint: string
}> = [
  { key: 'import', label: '导入数据', hint: '上传、选表、类型映射' },
  { key: 'tasks', label: '任务总览', hint: '任务、归属与引用' },
  { key: 'query', label: '查询分析', hint: '只读分页与保存结果' },
  { key: 'analysis', label: 'AI 分析', hint: '人员特征报告' },
]

const ACTIVE_TASK_KEY = 'k1data.activeTaskId'

export default function App() {
  const [perspective, setPerspective] = useState<Perspective>('tasks')
  const [tab, setTab] = useState<WorkspaceTab>('import')
  const [manualOpen, setManualOpen] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [tasks, setTasks] = useState<TaskInfo[]>([])
  const [tasksLoaded, setTasksLoaded] = useState(false)
  const [activeTaskId, setActiveTaskId] = useState<string | null>(() => {
    const stored = window.localStorage.getItem(ACTIVE_TASK_KEY)
    return stored || null
  })
  const [creatingTask, setCreatingTask] = useState(false)
  const [newTaskName, setNewTaskName] = useState('')
  const [taskSaving, setTaskSaving] = useState(false)
  const [taskError, setTaskError] = useState<string | null>(null)
  const [datasets, setDatasets] = useState<DatasetMetadata[]>([])
  const [catalogDatasets, setCatalogDatasets] = useState<DatasetMetadata[]>([])
  const [catalogLoading, setCatalogLoading] = useState(true)
  const [datasetsError, setDatasetsError] = useState<string | null>(null)
  const [catalogError, setCatalogError] = useState<string | null>(null)
  const [selectedDatasetId, setSelectedDatasetId] = useState<string | null>(null)
  const [focusAnalysisDatasetId, setFocusAnalysisDatasetId] = useState<
    string | null
  >(null)
  const [focusQueryDatasetId, setFocusQueryDatasetId] = useState<string | null>(
    null,
  )
  const [health, setHealth] = useState<HealthResponse | null>(null)
  const [healthError, setHealthError] = useState<string | null>(null)

  const loadTasks = useCallback(async () => {
    try {
      const next = await api.listTasks()
      setTasks(next)
      setActiveTaskId((previous) => {
        if (previous && next.some((item) => item.id === previous)) return previous
        return null
      })
      setTaskError(null)
    } catch (error) {
      setTaskError(errorText(error))
    } finally {
      setTasksLoaded(true)
    }
  }, [])

  const loadDatasets = useCallback(async () => {
    setDatasetsError(null)
    try {
      const next = await api.listDatasets(
        activeTaskId
          ? { taskId: activeTaskId }
          : { publicOnly: true },
      )
      setDatasets(next)
    } catch (error) {
      setDatasetsError(errorText(error))
    }
  }, [activeTaskId])

  const loadCatalog = useCallback(async () => {
    setCatalogLoading(true)
    try {
      const next = await api.listDatasets()
      setCatalogDatasets(next)
      setCatalogError(null)
    } catch (error) {
      setCatalogError(errorText(error))
    } finally {
      setCatalogLoading(false)
    }
  }, [])

  const loadHealth = useCallback(async () => {
    try {
      const next = await api.health()
      setHealth(next)
      setHealthError(null)
    } catch (error) {
      setHealth(null)
      setHealthError(errorText(error))
    }
  }, [])

  const refreshAll = useCallback(async () => {
    await Promise.all([loadDatasets(), loadCatalog(), loadHealth()])
  }, [loadDatasets, loadCatalog, loadHealth])

  useEffect(() => {
    void loadTasks()
    void loadCatalog()
    void loadHealth()
    const timer = window.setInterval(() => {
      void loadHealth()
    }, 20_000)
    return () => window.clearInterval(timer)
  }, [loadTasks, loadCatalog, loadHealth])

  useEffect(() => {
    if (!tasksLoaded) return
    void loadDatasets()
  }, [tasksLoaded, loadDatasets])

  useEffect(() => {
    if (perspective === 'resources') {
      void loadCatalog()
    }
  }, [perspective, loadCatalog])

  useEffect(() => {
    if (activeTaskId) {
      window.localStorage.setItem(ACTIVE_TASK_KEY, activeTaskId)
    } else {
      window.localStorage.removeItem(ACTIVE_TASK_KEY)
    }
  }, [activeTaskId])

  const switchTask = useCallback(
    (nextTaskId: string | null) => {
      if (nextTaskId === activeTaskId) return
      setActiveTaskId(nextTaskId)
      setSelectedDatasetId(null)
      setFocusAnalysisDatasetId(null)
      setFocusQueryDatasetId(null)
      setDatasets([])
      setTaskError(null)
    },
    [activeTaskId],
  )

  const createNamedTask = async (rawName: string): Promise<TaskInfo> => {
    const name = rawName.trim()
    if (!name) throw new Error('请输入任务名称')
    const created = await api.createTask(name)
    setTasks((previous) => [...previous, created])
    switchTask(created.id)
    return created
  }

  const submitTask = async () => {
    const name = newTaskName.trim()
    if (!name) {
      setTaskError('请输入任务名称')
      return
    }
    setTaskSaving(true)
    setTaskError(null)
    try {
      await createNamedTask(name)
      setNewTaskName('')
      setCreatingTask(false)
    } catch (error) {
      setTaskError(errorText(error))
    } finally {
      setTaskSaving(false)
    }
  }

  const openDataset = (datasetId: string) => {
    setPerspective('resources')
    setSelectedDatasetId(datasetId)
  }

  const openQueryDataset = (datasetId: string) => {
    setPerspective('tasks')
    setFocusQueryDatasetId(datasetId)
    setTab('query')
  }

  const openAnalysisDataset = (datasetId: string) => {
    setPerspective('tasks')
    setFocusAnalysisDatasetId(datasetId)
    setTab('analysis')
    void refreshAll()
  }

  const goImport = () => {
    setPerspective('tasks')
    setTab('import')
  }

  const openManual = () => {
    setSettingsOpen(false)
    setManualOpen(true)
  }

  const openSettings = () => {
    setManualOpen(false)
    setSettingsOpen(true)
  }

  const closeSettings = useCallback(() => {
    setSettingsOpen(false)
    window.dispatchEvent(new Event(SETTINGS_LEFT_EVENT))
    void refreshAll()
  }, [refreshAll])

  const closeManual = useCallback(() => {
    setManualOpen(false)
  }, [])

  const scopeKey = activeTaskId ?? 'public'
  const activeTask = tasks.find((item) => item.id === activeTaskId) ?? null
  const previewRows = health?.limits.previewRows ?? 50

  return (
    <div className="app-shell">
      <header className="app-header g-topbar">
        <div className="g-topbar-inner">
          <div className="brand">
            <span className="brand-mark" aria-hidden="true">
              K1
            </span>
            <div className="brand-text">
              <strong>K1-Data</strong>
              <span>Excel → Parquet → DuckDB</span>
            </div>
          </div>

          <nav className="g-perspective" aria-label="全局视角">
            <button
              type="button"
              className={`g-perspective-btn${perspective === 'tasks' ? ' active' : ''}`}
              onClick={() => setPerspective('tasks')}
              aria-pressed={perspective === 'tasks'}
            >
              <span>任务管理</span>
              <small>按任务范围工作</small>
            </button>
            <button
              type="button"
              className={`g-perspective-btn${perspective === 'resources' ? ' active' : ''}`}
              onClick={() => setPerspective('resources')}
              aria-pressed={perspective === 'resources'}
            >
              <span>资源库</span>
              <small>全部数据集与引用</small>
            </button>
          </nav>

          <div className="g-top-actions">
            <div
              className={`health${health ? ' ok' : ' down'}`}
              title={healthError ?? undefined}
              role="status"
            >
              <span className="health-dot" aria-hidden="true" />
              <span>{health ? '服务正常' : '服务不可用'}</span>
              {health && (
                <span className="health-meta">
                  {formatNumber(health.datasets)} 个数据集
                </span>
              )}
            </div>
            <button
              type="button"
              className="button ghost small g-util-btn"
              onClick={openManual}
              aria-haspopup="dialog"
              aria-expanded={manualOpen}
              title="打开使用说明"
            >
              <svg
                className="g-util-icon"
                viewBox="0 0 24 24"
                width="14"
                height="14"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <circle cx="12" cy="12" r="9" />
                <path d="M9.4 9.2a2.8 2.8 0 1 1 3.9 2.6c-.8.4-1.3 1-1.3 1.9" />
                <circle cx="12" cy="17.1" r="0.7" fill="currentColor" stroke="none" />
              </svg>
              <span className="g-util-label">使用说明</span>
            </button>
            <button
              type="button"
              className="button ghost small g-util-btn"
              onClick={openSettings}
              aria-haspopup="dialog"
              aria-expanded={settingsOpen}
              title="打开系统设置"
            >
              <svg
                className="g-util-icon"
                viewBox="0 0 24 24"
                width="14"
                height="14"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <path d="M4 7h9M17 7h3M4 17h3M11 17h9" />
                <circle cx="15" cy="7" r="2" />
                <circle cx="9" cy="17" r="2" />
              </svg>
              <span className="g-util-label">系统设置</span>
            </button>
          </div>
        </div>
      </header>

      {perspective === 'tasks' && (
        <>
          <div className="task-bar g-taskbar">
            <div className="task-bar-inner">
              <div className="task-scope">
                <span className="task-scope-label">当前任务范围</span>
                <select
                  value={activeTaskId ?? ''}
                  onChange={(event) => switchTask(event.target.value || null)}
                  aria-label="选择当前任务"
                >
                  <option value="">公共（公共数据）</option>
                  {tasks.map((item) => (
                    <option key={item.id} value={item.id}>
                      任务：{item.name}
                    </option>
                  ))}
                </select>
                <span
                  className={`scope-badge${activeTask ? ' task' : ' public'}`}
                >
                  {activeTask ? `任务：${activeTask.name}` : '公共'}
                </span>
                {!creatingTask && (
                  <button
                    type="button"
                    className="button ghost small"
                    onClick={() => {
                      setCreatingTask(true)
                      setTaskError(null)
                    }}
                  >
                    + 新建任务
                  </button>
                )}
              </div>
              {creatingTask && (
                <form
                  className="task-create"
                  onSubmit={(event) => {
                    event.preventDefault()
                    void submitTask()
                  }}
                >
                  <input
                    value={newTaskName}
                    onChange={(event) => setNewTaskName(event.target.value)}
                    placeholder="输入任务名称"
                    maxLength={120}
                    autoFocus
                    aria-label="新任务名称"
                  />
                  <button
                    type="submit"
                    className="button primary small"
                    disabled={taskSaving}
                  >
                    {taskSaving ? '创建中…' : '创建任务'}
                  </button>
                  <button
                    type="button"
                    className="button ghost small"
                    onClick={() => {
                      setCreatingTask(false)
                      setNewTaskName('')
                      setTaskError(null)
                    }}
                  >
                    取消
                  </button>
                </form>
              )}
              <span className="task-scope-note">
                视图显示公共数据、当前任务数据及引用到当前范围的数据集；切换任务会清空旧选择与结果。
              </span>
            </div>
            {taskError && (
              <div className="task-error" role="alert">
                {taskError}
              </div>
            )}
          </div>

          <div className="g-subnav-wrap">
            <nav className="g-subnav" aria-label="任务工作区导航">
              {WORKSPACE_TABS.map((item) => (
                <button
                  type="button"
                  key={item.key}
                  className={`g-subnav-btn${tab === item.key ? ' active' : ''}`}
                  onClick={() => setTab(item.key)}
                  aria-current={tab === item.key ? 'page' : undefined}
                >
                  <span>{item.label}</span>
                  <small>{item.hint}</small>
                </button>
              ))}
            </nav>
          </div>
        </>
      )}

      <main className="app-main">
        {!health && healthError && (
          <div className="notice error global-notice" role="alert">
            <strong>无法连接后端服务</strong>
            <span>{healthError}</span>
            <span>请确认 FastAPI/Uvicorn 已启动，并检查 /api/health。</span>
          </div>
        )}
        <div
          className="tab-panel"
          hidden={perspective !== 'tasks' || tab !== 'import'}
        >
          <ImportView
            key={`import-${scopeKey}`}
            activeTaskId={activeTaskId}
            tasks={tasks}
            limits={health?.limits ?? null}
            catalogDatasets={catalogDatasets}
            catalogLoading={catalogLoading}
            onDatasetsChanged={refreshAll}
            onOpenDataset={openDataset}
            onOpenQuery={openQueryDataset}
          />
        </div>
        <div
          className="tab-panel"
          hidden={perspective !== 'tasks' || tab !== 'tasks'}
        >
          <TaskView
            tasks={tasks}
            activeTaskId={activeTaskId}
            datasets={catalogDatasets}
            loading={catalogLoading}
            error={catalogError}
            onCreateTask={createNamedTask}
            onOpenTask={switchTask}
            onOpenDataset={openDataset}
            onRefresh={refreshAll}
            onGoImport={goImport}
          />
        </div>
        <div
          className="tab-panel"
          hidden={perspective !== 'tasks' || tab !== 'query'}
        >
          <QueryView
            key={`query-${scopeKey}`}
            datasets={datasets}
            tasks={tasks}
            activeTaskId={activeTaskId}
            limits={health?.limits ?? null}
            focusDatasetId={focusQueryDatasetId}
            onGoImport={goImport}
            onGoSettings={openSettings}
            onDatasetsChanged={refreshAll}
            onOpenAnalysisDataset={openAnalysisDataset}
          />
        </div>
        <div
          className="tab-panel"
          hidden={perspective !== 'tasks' || tab !== 'analysis'}
        >
          <AnalysisView
            key={`analysis-${scopeKey}`}
            datasets={datasets}
            tasks={tasks}
            activeTaskId={activeTaskId}
            focusDatasetId={focusAnalysisDatasetId}
            onGoImport={goImport}
            onGoSettings={openSettings}
          />
        </div>
        <div
          className="tab-panel"
          hidden={perspective !== 'resources'}
        >
          <DatasetsView
            datasets={catalogDatasets}
            tasks={tasks}
            activeTaskId={activeTaskId}
            loading={catalogLoading}
            error={catalogError ?? datasetsError}
            selectedId={selectedDatasetId}
            previewRows={previewRows}
            onSelect={setSelectedDatasetId}
            onRefresh={refreshAll}
            onGoImport={goImport}
          />
        </div>
      </main>

      <footer className="app-footer">
        <span>
          K1-Data {health?.version ?? '0.2.0'} · Python 3.12 / FastAPI / openpyxl /
          DuckDB
        </span>
        <span>本地计算 · 只读查询 · AI 分析前请检查发送内容</span>
      </footer>

      {manualOpen && <ManualDrawer onClose={closeManual} />}
      {settingsOpen && <SettingsOverlay onClose={closeSettings} />}
    </div>
  )
}
