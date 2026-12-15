import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type DragEvent,
} from 'react'
import { api, ApiError } from '../api'
import { errorText, formatBytes, formatDuration, formatNumber, scopeLabel } from '../format'
import type {
  ColumnType,
  DatasetMetadata,
  HealthLimits,
  ImportState,
  ImportStatusResponse,
  SheetInfo,
  TaskInfo,
  UploadResponse,
} from '../types'
import { DatasetReusePanel } from './DatasetReusePanel'
import {
  datasetNameKey,
  sourceFileKey,
  suggestUniqueDatasetName,
} from './importNaming'
import './ImportWorkspace.css'
import { Spinner, StatusBadge } from './StatusBadge'

interface ImportViewProps {
  activeTaskId: string | null
  tasks: TaskInfo[]
  limits: HealthLimits | null
  catalogDatasets: DatasetMetadata[]
  catalogLoading: boolean
  onDatasetsChanged: () => Promise<void>
  onOpenDataset: (datasetId: string) => void
  onOpenQuery: (datasetId: string) => void
}

type QueueStatus = ImportState | 'pending' | 'uploading'

interface QueuedFile {
  id: string
  file: File
  status: QueueStatus
  progress: number
  uploadId: string | null
  datasetName: string
  nameTouched: boolean
  nameNotice: string | null
  sheetName: string
  datasetId: string | null
  rowsProcessed: number
  rowCount: number
  message: string | null
  cell: string | null
  row: number | null
  column: number | null
}

function defaultDatasetName(fileName: string, sheetName: string): string {
  const base = fileName.replace(/\.xlsx$/i, '')
  return `${base}-${sheetName}`.slice(0, 120)
}

function isConflictError(error: unknown): boolean {
  if (error instanceof ApiError && error.status === 409) return true
  return (
    typeof error === 'object' &&
    error !== null &&
    'status' in error &&
    (error as { status?: unknown }).status === 409
  )
}

function initialTypes(
  headers: string[],
  inferred?: Record<string, ColumnType>,
): Record<string, ColumnType> {
  const result: Record<string, ColumnType> = {}
  for (const header of headers) {
    const candidate = inferred?.[header]
    result[header] =
      candidate === 'integer' ||
      candidate === 'decimal' ||
      candidate === 'date' ||
      candidate === 'text'
        ? candidate
        : 'text'
  }
  return result
}

function typeOptions(): Array<{ value: ColumnType; label: string; hint: string }> {
  return [
    { value: 'text', label: '文本', hint: '保留原始文本与前导零' },
    { value: 'integer', label: '整数', hint: '转换为 BIGINT' },
    { value: 'decimal', label: '金额', hint: 'DECIMAL(38,8)' },
    { value: 'date', label: '日期', hint: '识别 Excel 日期与常见格式' },
  ]
}

function queueStatusLabel(status: QueueStatus): string {
  return {
    pending: '待导入',
    uploading: '上传中',
    queued: '排队中',
    running: '转换中',
    succeeded: '已完成',
    failed: '失败',
  }[status]
}

export function ImportView({
  activeTaskId,
  tasks,
  limits,
  catalogDatasets,
  catalogLoading,
  onDatasetsChanged,
  onOpenDataset,
  onOpenQuery,
}: ImportViewProps) {
  const [file, setFile] = useState<File | null>(null)
  const [upload, setUpload] = useState<UploadResponse | null>(null)
  const [selectedSheet, setSelectedSheet] = useState('')
  const [datasetName, setDatasetName] = useState('')
  const [nameTouched, setNameTouched] = useState(false)
  const [columnTypes, setColumnTypes] = useState<Record<string, ColumnType>>({})
  const [uploading, setUploading] = useState(false)
  const [uploadProgress, setUploadProgress] = useState(0)
  const [uploadError, setUploadError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)
  const [job, setJob] = useState<ImportStatusResponse | null>(null)
  const [dragActive, setDragActive] = useState(false)
  const [queue, setQueue] = useState<QueuedFile[]>([])
  const [batchRunning, setBatchRunning] = useState(false)
  const [batchError, setBatchError] = useState<string | null>(null)
  const [conflictNotice, setConflictNotice] = useState<string | null>(null)
  const pollRef = useRef<number | null>(null)
  const uploadSeqRef = useRef(0)
  const queueSeqRef = useRef(0)
  const mountedRef = useRef(true)

  const clearPoll = useCallback(() => {
    if (pollRef.current !== null) {
      window.clearTimeout(pollRef.current)
      pollRef.current = null
    }
  }, [])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      clearPoll()
    }
  }, [clearPoll])

  const updateQueueEntry = useCallback((id: string, patch: Partial<QueuedFile>) => {
    if (!mountedRef.current) return
    setQueue((previous) =>
      previous.map((item) => (item.id === id ? { ...item, ...patch } : item)),
    )
  }, [])

  const fetchFreshCatalog = async (): Promise<DatasetMetadata[]> => {
    try {
      return await api.listDatasets()
    } catch {
      return catalogDatasets
    }
  }

  const usedNameKeys = (
    catalog: DatasetMetadata[],
    excludeQueueId?: string,
    extraNames: string[] = [],
  ): Set<string> => {
    const used = new Set<string>()
    for (const dataset of catalog) {
      const key = datasetNameKey(dataset.name)
      if (key) used.add(key)
    }
    for (const item of queue) {
      if (item.id === excludeQueueId) continue
      const key = datasetNameKey(item.datasetName)
      if (key) used.add(key)
    }
    for (const name of extraNames) {
      const key = datasetNameKey(name)
      if (key) used.add(key)
    }
    return used
  }

  const queueDuplicateInfo = (entry: QueuedFile) => {
    const key = datasetNameKey(entry.datasetName)
    if (!key) return { catalog: [] as DatasetMetadata[], queue: [] as QueuedFile[] }
    return {
      catalog: catalogDatasets.filter(
        (dataset) =>
          dataset.id !== entry.datasetId && datasetNameKey(dataset.name) === key,
      ),
      queue: queue.filter(
        (other) =>
          other.id !== entry.id && datasetNameKey(other.datasetName) === key,
      ),
    }
  }

  const queueSuggestionFor = (entry: QueuedFile): string => {
    const ownKey = datasetNameKey(entry.datasetName)
    const used = usedNameKeys(catalogDatasets, entry.id, [
      entry.datasetName,
      ...(ownKey ? [ownKey] : []),
    ])
    return suggestUniqueDatasetName(entry.datasetName, used)
  }

  const sheet: SheetInfo | undefined = upload?.sheets.find(
    (item) => item.name === selectedSheet,
  )
  const headers = sheet?.headers ?? []
  const hasHeaders = headers.length > 0
  const jobActive = job?.status === 'queued' || job?.status === 'running'
  const jobSucceeded = job?.status === 'succeeded'
  const duplicateHeaders = new Set(
    headers.filter((header, index) => headers.indexOf(header) !== index),
  )
  const isBatch = queue.length > 0
  const batchRemaining = queue.filter((item) => item.status !== 'succeeded').length
  const batchSucceeded = queue.filter((item) => item.status === 'succeeded').length
  const batchFailed = queue.filter((item) => item.status === 'failed').length
  const batchActive = queue.filter(
    (item) => item.status === 'queued' || item.status === 'running',
  ).length
  const batchTargets = queue.filter((item) => item.status !== 'succeeded')
  const batchInvalidNames = batchTargets.filter((item) => {
    if (!item.datasetName.trim()) return true
    const duplicateInfo = queueDuplicateInfo(item)
    return duplicateInfo.catalog.length > 0 || duplicateInfo.queue.length > 0
  })
  const batchNameBlocked = batchInvalidNames.length > 0

  const singleNameKey = datasetNameKey(datasetName)
  const singleCatalogNameMatches = singleNameKey
    ? catalogDatasets.filter(
        (dataset) =>
          dataset.id !== job?.datasetId &&
          datasetNameKey(dataset.name) === singleNameKey,
      )
    : []
  const singleQueueNameMatches = singleNameKey
    ? queue.filter((item) => datasetNameKey(item.datasetName) === singleNameKey)
    : []
  const duplicateNameBlocked =
    singleNameKey !== '' &&
    (singleCatalogNameMatches.length > 0 || singleQueueNameMatches.length > 0)
  const datasetNameSuggestion = duplicateNameBlocked
    ? suggestUniqueDatasetName(
        datasetName,
        usedNameKeys(catalogDatasets, undefined, [datasetName]),
      )
    : ''
  const singleDuplicateSources = [
    ...singleCatalogNameMatches.map(
      (dataset) =>
        `现有数据集「${dataset.name}」（工作表：${dataset.sheetName}，归属：${scopeLabel(dataset.taskId, tasks)}）`,
    ),
    ...singleQueueNameMatches.map(
      (item) => `队列中「${item.file.name}」的数据集「${item.datasetName}」`,
    ),
  ]
  const singleSourceKey = upload ? sourceFileKey(upload.fileName) : ''
  const singleSourceMatches =
    upload && singleSourceKey
      ? catalogDatasets.filter(
          (dataset) =>
            dataset.id !== job?.datasetId &&
            sourceFileKey(dataset.sourceFileName) === singleSourceKey,
        )
      : []

  const poll = useCallback(
    async (jobId: string) => {
      try {
        const next = await api.getImportStatus(jobId)
        if (!mountedRef.current) return
        setJob(next)
        if (next.status === 'succeeded') {
          await onDatasetsChanged()
          return
        }
        if (next.status === 'failed') {
          return
        }
        pollRef.current = window.setTimeout(() => {
          void poll(jobId)
        }, 700)
      } catch (error) {
        if (mountedRef.current) setFormError(errorText(error))
      }
    },
    [onDatasetsChanged],
  )

  const startUpload = useCallback(
    async (nextFile: File) => {
      if (!nextFile.name.toLowerCase().endsWith('.xlsx')) {
        setUploadError('仅支持 .xlsx 文件')
        return
      }
      const token = uploadSeqRef.current + 1
      uploadSeqRef.current = token
      clearPoll()
      setFile(nextFile)
      setUpload(null)
      setSelectedSheet('')
      setDatasetName('')
      setNameTouched(false)
      setColumnTypes({})
      setJob(null)
      setUploadError(null)
      setFormError(null)
      setConflictNotice(null)
      setUploading(true)
      setUploadProgress(0)
      try {
        const response = await api.uploadWorkbook(nextFile, (fraction) => {
          if (mountedRef.current && uploadSeqRef.current === token) {
            setUploadProgress(fraction)
          }
        })
        if (!mountedRef.current || uploadSeqRef.current !== token) return
        setUpload(response)
        const first = response.sheets[0]
        if (!first) {
          setUploadError('工作簿中没有工作表')
          return
        }
        setSelectedSheet(first.name)
        setColumnTypes(initialTypes(first.headers, first.inferredTypes))
        setDatasetName(defaultDatasetName(response.fileName, first.name))
      } catch (error) {
        if (mountedRef.current && uploadSeqRef.current === token) {
          setUploadError(errorText(error))
        }
      } finally {
        if (mountedRef.current && uploadSeqRef.current === token) {
          setUploading(false)
        }
      }
    },
    [clearPoll],
  )

  const makeQueuedFile = (nextFile: File): QueuedFile => {
    queueSeqRef.current += 1
    return {
      id: `queue-${Date.now()}-${queueSeqRef.current}`,
      file: nextFile,
      status: 'pending',
      progress: 0,
      uploadId: null,
      datasetName: nextFile.name.replace(/\.xlsx$/i, '').slice(0, 120),
      nameTouched: false,
      nameNotice: null,
      sheetName: '',
      datasetId: null,
      rowsProcessed: 0,
      rowCount: 0,
      message: null,
      cell: null,
      row: null,
      column: null,
    }
  }

  const handleFiles = (fileList: FileList | File[]) => {
    const incoming = Array.from(fileList)
    if (incoming.length === 0) return
    const valid = incoming.filter((item) => item.name.toLowerCase().endsWith('.xlsx'))
    const rejected = incoming.filter(
      (item) => !item.name.toLowerCase().endsWith('.xlsx'),
    )
    setUploadError(
      rejected.length > 0
        ? `已忽略非 .xlsx 文件：${rejected.map((item) => item.name).join('、')}`
        : null,
    )
    setFormError(null)
    setBatchError(null)
    setConflictNotice(null)
    if (valid.length === 0) return

    if (queue.length > 0) {
      setQueue((previous) => [...previous, ...valid.map(makeQueuedFile)])
      return
    }
    if (valid.length === 1) {
      void startUpload(valid[0])
      return
    }

    uploadSeqRef.current += 1
    clearPoll()
    setFile(null)
    setUpload(null)
    setSelectedSheet('')
    setDatasetName('')
    setNameTouched(false)
    setColumnTypes({})
    setJob(null)
    setUploadProgress(0)
    setQueue(valid.map(makeQueuedFile))
  }

  const onPickFile = (event: ChangeEvent<HTMLInputElement>) => {
    if (event.target.files && event.target.files.length > 0) {
      handleFiles(event.target.files)
    }
    event.target.value = ''
  }

  const onDrop = (event: DragEvent<HTMLElement>) => {
    event.preventDefault()
    setDragActive(false)
    if (event.dataTransfer.files && event.dataTransfer.files.length > 0) {
      handleFiles(event.dataTransfer.files)
    }
  }

  const selectSheet = (nextSheet: SheetInfo) => {
    setSelectedSheet(nextSheet.name)
    setColumnTypes(initialTypes(nextSheet.headers, nextSheet.inferredTypes))
    if (!nameTouched && upload) {
      setDatasetName(defaultDatasetName(upload.fileName, nextSheet.name))
    }
    setFormError(null)
    setConflictNotice(null)
  }

  const submit = async () => {
    if (!upload) {
      setFormError('请先上传 .xlsx 文件')
      return
    }
    if (!hasHeaders) {
      setFormError('工作表第一行没有表头，无法导入')
      return
    }
    if (!datasetName.trim()) {
      setFormError('请输入数据集名称')
      return
    }
    if (duplicateNameBlocked) {
      setFormError('数据集名称与现有数据集或队列重名，请先修改名称或使用建议名称。')
      return
    }
    clearPoll()
    setSubmitting(true)
    setFormError(null)
    setConflictNotice(null)
    setJob(null)
    let attemptName = datasetName.trim()
    let created: ImportStatusResponse | null = null
    let conflictAttempts = 0
    try {
      while (!created) {
        try {
          created = await api.submitImport({
            uploadId: upload.uploadId,
            sheetName: selectedSheet,
            datasetName: attemptName,
            columnTypes,
            taskId: activeTaskId,
          })
        } catch (error) {
          if (!isConflictError(error)) throw error
          const freshCatalog = await fetchFreshCatalog()
          const retryName = suggestUniqueDatasetName(
            attemptName,
            usedNameKeys(freshCatalog, undefined, [attemptName]),
          )
          await onDatasetsChanged().catch(() => undefined)
          if (conflictAttempts < 1) {
            conflictAttempts += 1
            attemptName = retryName
            setDatasetName(attemptName)
            setNameTouched(true)
            setConflictNotice(
              `后端返回名称冲突（409），已自动改用唯一名称「${attemptName}」并重试。`,
            )
            continue
          }
          attemptName = retryName
          setDatasetName(attemptName)
          setNameTouched(true)
          setConflictNotice(
            `后端仍返回名称冲突（409），已生成建议名称「${attemptName}」，请再次点击“开始导入”。`,
          )
          throw new Error(
            `数据集名称冲突（409）：${errorText(error)}。已改为建议名称「${attemptName}」，请再次点击“开始导入”重试。`,
          )
        }
      }
      setJob(created)
      void poll(created.id)
    } catch (error) {
      setFormError(errorText(error))
    } finally {
      setSubmitting(false)
    }
  }

  const resetAll = () => {
    uploadSeqRef.current += 1
    clearPoll()
    setFile(null)
    setUpload(null)
    setSelectedSheet('')
    setDatasetName('')
    setNameTouched(false)
    setColumnTypes({})
    setJob(null)
    setUploadError(null)
    setFormError(null)
    setConflictNotice(null)
    setUploadProgress(0)
  }

  const resetQueueEntry = (id: string) => {
    updateQueueEntry(id, {
      status: 'pending',
      progress: 0,
      uploadId: null,
      sheetName: '',
      datasetId: null,
      rowsProcessed: 0,
      rowCount: 0,
      message: null,
      cell: null,
      row: null,
      column: null,
      nameNotice: null,
    })
  }

  const runBatch = async () => {
    if (batchRunning) return
    const targets = queue.filter((item) => item.status !== 'succeeded')
    if (targets.length === 0) return
    const invalidTarget = targets.find((item) => {
      if (!item.datasetName.trim()) return true
      const duplicateInfo = queueDuplicateInfo(item)
      return duplicateInfo.catalog.length > 0 || duplicateInfo.queue.length > 0
    })
    if (invalidTarget) {
      setBatchError(
        '队列中存在重复或空的数据集名称，请修改名称或使用建议名称后再批量导入。',
      )
      return
    }
    const liveNames = new Map(queue.map((item) => [item.id, item.datasetName]))
    setBatchRunning(true)
    setBatchError(null)
    for (const entry of targets) {
      if (!mountedRef.current) break
      const entryId = entry.id
      updateQueueEntry(entryId, {
        status: 'uploading',
        progress: 0,
        message: null,
        cell: null,
        row: null,
        column: null,
        datasetId: null,
        uploadId: null,
        rowsProcessed: 0,
        rowCount: 0,
        nameNotice: null,
      })
      try {
        const response = await api.uploadWorkbook(entry.file, (fraction) => {
          updateQueueEntry(entryId, { progress: fraction })
        })
        if (!mountedRef.current) break
        const first = response.sheets[0]
        if (!first) {
          throw new Error('工作簿中没有工作表')
        }
        if (!first.headers.length) {
          throw new Error('首个工作表第一行没有表头，无法批量导入')
        }
        const sheetName = first.name
        const nextColumnTypes = initialTypes(first.headers, first.inferredTypes)
        let resolvedName = entry.nameTouched
          ? entry.datasetName.trim()
          : defaultDatasetName(response.fileName, sheetName)
        if (!resolvedName) {
          throw new Error('数据集名称不能为空')
        }
        const liveOtherKeys = new Set<string>()
        for (const dataset of catalogDatasets) {
          const key = datasetNameKey(dataset.name)
          if (key) liveOtherKeys.add(key)
        }
        for (const [id, name] of liveNames) {
          if (id === entryId) continue
          const key = datasetNameKey(name)
          if (key) liveOtherKeys.add(key)
        }
        let nameNotice: string | null = null
        if (!entry.nameTouched) {
          const suggested = suggestUniqueDatasetName(resolvedName, liveOtherKeys)
          if (datasetNameKey(suggested) !== datasetNameKey(resolvedName)) {
            nameNotice = `默认名称「${resolvedName}」与现有或队列数据集重名，已自动改用唯一名称「${suggested}」。`
            resolvedName = suggested
          }
        } else if (liveOtherKeys.has(datasetNameKey(resolvedName))) {
          const suggested = suggestUniqueDatasetName(
            resolvedName,
            new Set([...liveOtherKeys, datasetNameKey(resolvedName)]),
          )
          throw new Error(
            `数据集名称「${resolvedName}」与现有数据集或队列中的名称重复，无法导入。建议改为「${suggested}」后重试。`,
          )
        }
        liveNames.set(entryId, resolvedName)
        updateQueueEntry(entryId, {
          status: 'queued',
          progress: 1,
          uploadId: response.uploadId,
          sheetName,
          datasetName: resolvedName,
          nameNotice,
        })
        let created: ImportStatusResponse | null = null
        let conflictAttempts = 0
        while (!created) {
          try {
            created = await api.submitImport({
              uploadId: response.uploadId,
              sheetName,
              datasetName: resolvedName,
              columnTypes: nextColumnTypes,
              taskId: activeTaskId,
            })
          } catch (error) {
            if (!isConflictError(error) || conflictAttempts >= 2) throw error
            conflictAttempts += 1
            const freshCatalog = await fetchFreshCatalog()
            const used = new Set<string>()
            for (const dataset of freshCatalog) {
              const key = datasetNameKey(dataset.name)
              if (key) used.add(key)
            }
            for (const [id, name] of liveNames) {
              if (id === entryId) continue
              const key = datasetNameKey(name)
              if (key) used.add(key)
            }
            const ownKey = datasetNameKey(resolvedName)
            if (ownKey) used.add(ownKey)
            resolvedName = suggestUniqueDatasetName(resolvedName, used)
            liveNames.set(entryId, resolvedName)
            updateQueueEntry(entryId, {
              datasetName: resolvedName,
              nameTouched: true,
              nameNotice: `名称冲突（409），已自动改用唯一名称「${resolvedName}」并重试。`,
            })
            await onDatasetsChanged().catch(() => undefined)
          }
        }
        if (!created) throw new Error('无法提交导入任务')
        let status: ImportStatusResponse = created
        updateQueueEntry(entryId, {
          status: status.status,
          rowsProcessed: status.rowsProcessed,
          rowCount: status.rowCount,
          message: status.message,
          cell: status.cell,
          row: status.row,
          column: status.column,
        })
        while (status.status === 'queued' || status.status === 'running') {
          await new Promise((resolve) => window.setTimeout(resolve, 550))
          if (!mountedRef.current) break
          status = await api.getImportStatus(status.id)
          updateQueueEntry(entryId, {
            status: status.status,
            rowsProcessed: status.rowsProcessed,
            rowCount: status.rowCount,
            message: status.message,
            cell: status.cell,
            row: status.row,
            column: status.column,
          })
        }
        if (!mountedRef.current) break
        if (status.status === 'succeeded') {
          updateQueueEntry(entryId, {
            status: 'succeeded',
            datasetId: status.datasetId,
            sheetName: status.sheetName,
            datasetName: status.datasetName || resolvedName,
            rowsProcessed: status.rowsProcessed,
            rowCount: status.rowCount,
            message: null,
          })
          await onDatasetsChanged()
        } else if (status.status === 'failed') {
          updateQueueEntry(entryId, {
            status: 'failed',
            message: status.message ?? '导入失败',
            cell: status.cell,
            row: status.row,
            column: status.column,
          })
        }
      } catch (error) {
        if (!mountedRef.current) break
        updateQueueEntry(entryId, {
          status: 'failed',
          message: errorText(error),
        })
      }
    }
    if (mountedRef.current) {
      setBatchRunning(false)
      await onDatasetsChanged()
    }
  }

  const clearQueue = () => {
    if (batchRunning) return
    setQueue([])
    setBatchError(null)
    setUploadError(null)
  }

  return (
    <div className="import-page import-workspace">
      <DatasetReusePanel
        datasets={catalogDatasets}
        tasks={tasks}
        activeTaskId={activeTaskId}
        loading={catalogLoading}
        onRefresh={onDatasetsChanged}
        onOpenDataset={onOpenDataset}
        onOpenQuery={onOpenQuery}
      />

      <div className="import-workspace-main">
        <div className="import-main">
          <section className="card">
            <div className="section-heading">
              <div>
                <p className="eyebrow">步骤 1</p>
                <h2>上传 Excel 工作簿</h2>
                <p className="muted">
                  支持一次选择或拖拽多个 .xlsx 文件：多文件队列默认使用每个文件的首个工作表与推断字段类型一键批量导入；仅选择单个文件时，可继续选择工作表并自定义字段类型映射。
                </p>
                <p className="scope-line">
                  导入归属：
                  <span className={`scope-badge${activeTaskId ? ' task' : ' public'}`}>
                    {scopeLabel(activeTaskId, tasks)}
                  </span>
                  {activeTaskId
                    ? '（导入后公共范围与当前任务可见，也可后续引用到其他任务）'
                    : '（导入到公共范围后所有任务均可见）'}
                </p>
              </div>
              {upload && !isBatch && (
                <button
                  type="button"
                  className="button ghost small"
                  onClick={resetAll}
                  disabled={uploading || submitting || jobActive}
                >
                  重新上传
                </button>
              )}
            </div>

            <label
              className={`upload-zone${dragActive ? ' drag-active' : ''}`}
              onDragOver={(event) => {
                event.preventDefault()
                setDragActive(true)
              }}
              onDragLeave={() => setDragActive(false)}
              onDrop={onDrop}
            >
              <input
                type="file"
                accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                multiple
                onChange={onPickFile}
              />
              <span className="upload-icon" aria-hidden="true">
                ⇪
              </span>
              <strong>
                {isBatch
                  ? '继续添加 .xlsx 文件到批量队列，或拖拽到此处'
                  : '点击选择一个或多个 .xlsx 文件，或拖拽到此处'}
              </strong>
              <span className="muted">
                最大 {limits ? `${limits.maxUploadMb} MB` : '100 MB'} / 文件 · 仅支持 xlsx
                {!isBatch && upload ? ' · 可再次选择文件替换当前单文件' : ''}
                {isBatch ? ' · 新文件会追加到批量队列' : ''}
              </span>
            </label>

            {!isBatch && uploading && (
              <div className="upload-progress" aria-live="polite">
                <div className="upload-progress-head">
                  <Spinner label="正在上传并解析工作表…" />
                  <strong>{Math.round(uploadProgress * 100)}%</strong>
                </div>
                <div className="progress-track">
                  <div
                    className="progress-fill"
                    style={{ width: `${Math.max(2, uploadProgress * 100)}%` }}
                  />
                </div>
                <p className="muted">{file?.name}</p>
              </div>
            )}

            {uploadError && (
              <div className="notice error" role="alert">
                <strong>上传失败</strong>
                <span>{uploadError}</span>
              </div>
            )}

            {!isBatch && upload && (
              <div className="file-summary">
                <div className="file-badge" aria-hidden="true">
                  XLSX
                </div>
                <div className="file-meta">
                  <strong>{upload.fileName}</strong>
                  <span>
                    {formatBytes(upload.size)} · {upload.sheets.length} 个工作表
                  </span>
                </div>
                <span className="pill success">已解析</span>
              </div>
            )}

            {isBatch && (
              <div
                className={`batch-queue-wrap${dragActive ? ' drag-active' : ''}`}
                onDragOver={(event) => {
                  event.preventDefault()
                  setDragActive(true)
                }}
                onDragLeave={() => setDragActive(false)}
                onDrop={onDrop}
              >
                <div className="section-heading tight">
                  <div>
                    <p className="eyebrow">批量导入队列</p>
                    <h3>{formatNumber(queue.length)} 个文件已加入队列</h3>
                    <p className="muted">
                      多文件默认导入每个文件的首个工作表，使用上传时推断的字段类型；导入前可逐个修改数据集名称，名称为空或与现有数据集（含其他任务）及队列重复时会被阻止。原始文件名与工作表保持独立，批量修改会保留到实际首个工作表解析完成。
                    </p>
                  </div>
                  <span className="pill subtle">默认首个工作表 · 推断类型</span>
                </div>
                <div className="batch-toolbar">
                  <button
                    type="button"
                    className="button primary"
                    onClick={() => void runBatch()}
                    disabled={
                      batchRunning || batchRemaining === 0 || batchNameBlocked
                    }
                  >
                    {batchRunning
                      ? '批量导入中…'
                      : batchNameBlocked
                        ? `请先处理重名（${formatNumber(batchInvalidNames.length)} 个）`
                        : `一键批量导入（${formatNumber(batchRemaining)} 个）`}
                  </button>
                  <button
                    type="button"
                    className="button ghost"
                    onClick={clearQueue}
                    disabled={batchRunning}
                  >
                    清空队列
                  </button>
                  <label className="button ghost file-append-button">
                    继续添加文件
                    <input
                      type="file"
                      accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                      multiple
                      className="visually-hidden"
                      onChange={onPickFile}
                    />
                  </label>
                  <span className="muted">
                    已成功 {formatNumber(batchSucceeded)} · 处理中 {formatNumber(batchActive)} · 失败{' '}
                    {formatNumber(batchFailed)}
                  </span>
                </div>
                {batchNameBlocked && (
                  <div className="notice warning iw-batch-warning" role="alert">
                    <strong>存在重复或空的数据集名称</strong>
                    <span>
                      有 {formatNumber(batchInvalidNames.length)} 个文件需要修改数据集名称后才能批量导入；重名比较会忽略首尾空格、全半角与大小写，并包含其他任务的数据集与当前队列。
                    </span>
                  </div>
                )}
                {batchError && (
                  <div className="notice error" role="alert">
                    <span>{batchError}</span>
                  </div>
                )}
                <div className="queue-list">
                  {queue.map((entry) => {
                    const duplicateInfo =
                      entry.status === 'succeeded'
                        ? {
                            catalog: [] as DatasetMetadata[],
                            queue: [] as QueuedFile[],
                          }
                        : queueDuplicateInfo(entry)
                    const hasDuplicateName =
                      duplicateInfo.catalog.length > 0 ||
                      duplicateInfo.queue.length > 0
                    const missingName = !entry.datasetName.trim()
                    const suggestion = hasDuplicateName
                      ? queueSuggestionFor(entry)
                      : ''
                    const duplicateSources = [
                      ...duplicateInfo.catalog.map(
                        (dataset) =>
                          `现有数据集「${dataset.name}」（工作表：${dataset.sheetName}，归属：${scopeLabel(dataset.taskId, tasks)}）`,
                      ),
                      ...duplicateInfo.queue.map(
                        (other) =>
                          `队列中「${other.file.name}」的数据集「${other.datasetName}」`,
                      ),
                    ]
                    const entrySourceKey = sourceFileKey(entry.file.name)
                    const sourceMatches =
                      entry.status === 'succeeded' || !entrySourceKey
                        ? []
                        : catalogDatasets.filter(
                            (dataset) =>
                              sourceFileKey(dataset.sourceFileName) ===
                              entrySourceKey,
                          )
                    const nameLocked =
                      batchRunning ||
                      entry.status === 'uploading' ||
                      entry.status === 'queued' ||
                      entry.status === 'running' ||
                      entry.status === 'succeeded'
                    return (
                    <div className="queue-item" key={entry.id}>
                      <div className="file-badge small" aria-hidden="true">
                        XLSX
                      </div>
                      <div className="queue-body">
                        <strong className="iw-queue-filename" title={entry.file.name}>
                          {entry.file.name}
                        </strong>
                        <span className="queue-meta">
                          {formatBytes(entry.file.size)} · 工作表：
                          {entry.sheetName
                            ? entry.sheetName
                            : '导入时取首个工作表'}
                        </span>
                        <div className="iw-name-editor">
                          <label>
                            <span>数据集名称（与原始文件、工作表独立）</span>
                            <input
                              value={entry.datasetName}
                              maxLength={120}
                              placeholder="请输入数据集名称"
                              aria-label={`${entry.file.name} 的数据集名称`}
                              aria-invalid={missingName || hasDuplicateName}
                              disabled={nameLocked}
                              onChange={(event) => {
                                updateQueueEntry(entry.id, {
                                  datasetName: event.target.value,
                                  nameTouched: true,
                                  nameNotice: null,
                                })
                                setBatchError(null)
                              }}
                            />
                          </label>
                          <span className="iw-name-hint">
                            导入前可修改；空名称、与现有数据集（含其他任务）或队列重名会被阻止。
                          </span>
                        </div>
                        {missingName && (
                          <div className="iw-warning-box danger" role="alert">
                            <strong>数据集名称为空</strong>
                            <span>请输入数据集名称后再批量导入。</span>
                          </div>
                        )}
                        {hasDuplicateName && (
                          <div className="iw-warning-box danger" role="alert">
                            <strong>数据集名称重复，无法导入</strong>
                            <span>
                              「{entry.datasetName.trim()}」与
                              {duplicateSources.join('、')}
                              重名（忽略首尾空格、全半角与大小写）。请修改名称，不会覆盖已有数据集。
                            </span>
                            {suggestion && (
                              <button
                                type="button"
                                className="button ghost small iw-suffix-button"
                                onClick={() => {
                                  updateQueueEntry(entry.id, {
                                    datasetName: suggestion,
                                    nameTouched: true,
                                    nameNotice: null,
                                  })
                                  setBatchError(null)
                                }}
                                disabled={nameLocked}
                              >
                                一键添加后缀：{suggestion}
                              </button>
                            )}
                          </div>
                        )}
                        {entry.nameNotice && (
                          <div className="iw-warning-box info" role="status">
                            <strong>名称处理提示</strong>
                            <span>{entry.nameNotice}</span>
                          </div>
                        )}
                        {sourceMatches.length > 0 && (
                          <div className="iw-warning-box caution" role="status">
                            <strong>来源文件已有导入记录（不会覆盖）</strong>
                            <span>
                              已存在：
                              {sourceMatches
                                .map(
                                  (dataset) =>
                                    `「${dataset.name}」（工作表：${dataset.sheetName}）`,
                                )
                                .join('、')}
                              。只要使用不同的数据集名称即可继续导入，旧数据集不会被覆盖。
                            </span>
                          </div>
                        )}
                        {entry.status === 'uploading' && (
                          <div className="queue-progress">
                            <div className="progress-track">
                              <div
                                className="progress-fill"
                                style={{
                                  width: `${Math.max(2, entry.progress * 100)}%`,
                                }}
                              />
                            </div>
                            <span className="small-text">
                              上传 {Math.round(entry.progress * 100)}%
                            </span>
                          </div>
                        )}
                        {entry.status === 'running' && (
                          <span className="small-text">
                            已处理 {formatNumber(entry.rowsProcessed)} 行
                          </span>
                        )}
                        {entry.status === 'succeeded' && (
                          <span className="small-text">
                            已发布 {formatNumber(entry.rowCount)} 行
                            {entry.datasetId ? ` · ${entry.datasetId}` : ''}
                          </span>
                        )}
                        {entry.status === 'failed' && (
                          <div className="queue-error" role="alert">
                            <strong>导入失败</strong>
                            <span>{entry.message ?? '未知错误'}</span>
                            {(entry.cell || entry.row != null) && (
                              <span className="error-location">
                                {entry.cell ? `单元格 ${entry.cell}` : ''}
                                {entry.row != null && entry.column != null
                                  ? ` · 第 ${entry.row} 行，第 ${entry.column} 列`
                                  : ''}
                              </span>
                            )}
                          </div>
                        )}
                      </div>
                      <div className="queue-side">
                        <span className={`status-badge status-${entry.status}`}>
                          <span className="status-dot" aria-hidden="true" />
                          {queueStatusLabel(entry.status)}
                        </span>
                        {entry.status === 'succeeded' && entry.datasetId && (
                          <button
                            type="button"
                            className="button ghost small"
                            onClick={() => onOpenDataset(entry.datasetId as string)}
                          >
                            查看数据集
                          </button>
                        )}
                        {entry.status === 'failed' && (
                          <button
                            type="button"
                            className="button ghost small"
                            onClick={() => resetQueueEntry(entry.id)}
                            disabled={batchRunning}
                          >
                            重试
                          </button>
                        )}
                        <button
                          type="button"
                          className="button ghost small"
                          onClick={() =>
                            setQueue((previous) =>
                              previous.filter((item) => item.id !== entry.id),
                            )
                          }
                          disabled={batchRunning}
                        >
                          移出
                        </button>
                      </div>
                    </div>
                    )
                  })}
                </div>
              </div>
            )}
          </section>

          {!isBatch && upload && (
            <>
              <section className="card">
                <div className="section-heading">
                  <div>
                    <p className="eyebrow">步骤 2</p>
                    <h2>选择工作表</h2>
                    <p className="muted">
                      单文件导入可选择任意工作表并自定义字段映射；默认类型来自前 20 行数据的推断结果。
                    </p>
                  </div>
                </div>
                <div className="sheet-list">
                  {upload.sheets.map((item) => (
                    <button
                      type="button"
                      key={item.name}
                      className={`sheet-chip${item.name === selectedSheet ? ' active' : ''}`}
                      aria-pressed={item.name === selectedSheet}
                      onClick={() => selectSheet(item)}
                    >
                      <span className="sheet-name">{item.name}</span>
                      <span className="sheet-meta">
                        {item.rowCount == null ? '行数未知' : `约 ${item.rowCount} 行`} ·{' '}
                        {item.headers.length} 列
                      </span>
                    </button>
                  ))}
                </div>
                {sheet && (
                  <p className="hint">
                    当前表头：{hasHeaders ? headers.join('、') : '（空）'}
                  </p>
                )}
              </section>

              <section className="card">
                <div className="section-heading">
                  <div>
                    <p className="eyebrow">步骤 3</p>
                    <h2>字段类型与数据集</h2>
                    <p className="muted">
                      默认按推断类型预填（文本、整数、金额或日期），可逐列修改；金额使用
                      DECIMAL(38,8)，日期会识别 Excel 日期序列与常见文本格式。数据集名称在导入前可编辑，重名会被阻止，不会覆盖已有数据集。
                    </p>
                  </div>
                </div>

                <div className="iw-origin-line">
                  <span>
                    <strong>原始文件：</strong>
                    {upload.fileName}
                  </span>
                  <span>
                    <strong>当前工作表：</strong>
                    {selectedSheet}
                  </span>
                  <span className="muted">数据集名称与来源文件、工作表相互独立。</span>
                </div>

                <label className="field">
                  <span>数据集名称（导入前可修改）</span>
                  <input
                    value={datasetName}
                    maxLength={120}
                    aria-invalid={duplicateNameBlocked}
                    onChange={(event) => {
                      setDatasetName(event.target.value)
                      setNameTouched(true)
                      setConflictNotice(null)
                    }}
                    placeholder="例如：2024 续保明细"
                  />
                </label>

                {conflictNotice && (
                  <div className="notice info iw-name-notice" role="status">
                    <strong>名称冲突已处理</strong>
                    <span>{conflictNotice}</span>
                  </div>
                )}

                {duplicateNameBlocked && (
                  <div className="notice warning iw-name-notice" role="alert">
                    <strong>数据集名称重复，已阻止导入</strong>
                    <span>
                      「{datasetName.trim()}」与{singleDuplicateSources.join('、')}
                      重名（比较时忽略首尾空格、全半角与大小写）。请修改名称后再导入，旧数据集不会被覆盖。
                    </span>
                    {datasetNameSuggestion && (
                      <button
                        type="button"
                        className="button ghost small iw-suffix-button"
                        onClick={() => {
                          setDatasetName(datasetNameSuggestion)
                          setNameTouched(true)
                          setConflictNotice(null)
                        }}
                      >
                        一键添加后缀：{datasetNameSuggestion}
                      </button>
                    )}
                  </div>
                )}

                {upload && singleSourceMatches.length > 0 && (
                  <div className="notice warning iw-source-notice" role="status">
                    <strong>来源文件已有导入记录（不会覆盖）</strong>
                    <span>
                      文件「{upload.fileName}」已存在 {singleSourceMatches.length}{' '}
                      个数据集：
                    </span>
                    <ul className="iw-match-list">
                      {singleSourceMatches.map((dataset) => (
                        <li key={dataset.id}>
                          名称：<strong>{dataset.name}</strong> · 工作表：
                          {dataset.sheetName}
                          {datasetNameKey(dataset.sheetName) ===
                          datasetNameKey(selectedSheet)
                            ? '（当前工作表）'
                            : ''}{' '}
                          · 归属：{scopeLabel(dataset.taskId, tasks)}
                        </li>
                      ))}
                    </ul>
                    <span>
                      只要使用不同的数据集名称即可继续导入，旧数据集不会被覆盖。
                    </span>
                  </div>
                )}

                {duplicateHeaders.size > 0 && (
                  <div className="notice warning">
                    <strong>表头重复</strong>
                    <span>
                      重复表头：{Array.from(duplicateHeaders).join('、')}，导入会被拒绝。
                    </span>
                  </div>
                )}

                {!hasHeaders ? (
                  <div className="notice warning">
                    <strong>工作表没有表头</strong>
                    <span>第一行必须包含非空表头，当前工作表无法导入。</span>
                  </div>
                ) : (
                  <div className="type-table" role="table" aria-label="字段类型映射">
                    <div className="type-row type-head" role="row">
                      <span>#</span>
                      <span>表头</span>
                      <span>导入类型</span>
                    </div>
                    {headers.map((header, index) => (
                      <div className="type-row" role="row" key={`${header}-${index}`}>
                        <span className="type-index">{index + 1}</span>
                        <span className="type-name">{header}</span>
                        <span className="type-select">
                          <select
                            value={columnTypes[header] ?? 'text'}
                            onChange={(event) => {
                              const nextType = event.target.value as ColumnType
                              setColumnTypes((previous) => ({
                                ...previous,
                                [header]: nextType,
                              }))
                            }}
                            aria-label={`${header} 的导入类型`}
                          >
                            {typeOptions().map((option) => (
                              <option key={option.value} value={option.value}>
                                {option.label} · {option.hint}
                              </option>
                            ))}
                          </select>
                        </span>
                      </div>
                    ))}
                  </div>
                )}

                {formError && (
                  <div className="notice error" role="alert">
                    <strong>操作未完成</strong>
                    <span>{formError}</span>
                  </div>
                )}

                <div className="form-actions">
                  <button
                    type="button"
                    className="button primary"
                    onClick={() => void submit()}
                    disabled={
                      submitting ||
                      uploading ||
                      !hasHeaders ||
                      duplicateHeaders.size > 0 ||
                      duplicateNameBlocked ||
                      jobActive ||
                      jobSucceeded
                    }
                  >
                    {submitting
                      ? '提交中…'
                      : jobActive
                        ? '导入进行中…'
                        : jobSucceeded
                          ? '已导入'
                          : duplicateNameBlocked
                            ? '名称重复，无法导入'
                            : '开始导入'}
                  </button>
                  <span className="muted">
                    后台执行，页面会持续显示排队、转换、成功或失败状态。
                  </span>
                </div>
              </section>
            </>
          )}
        </div>

        <aside className="import-side">
          {isBatch ? (
            <section className="card status-card" aria-live="polite">
              <div className="section-heading tight">
                <div>
                  <p className="eyebrow">批量导入状态</p>
                  <h2>队列概览</h2>
                </div>
                <span className="pill subtle">{formatNumber(queue.length)} 个文件</span>
              </div>
              <div className="report-summary-grid">
                <div>
                  <span>待处理</span>
                  <strong>{formatNumber(batchRemaining)}</strong>
                </div>
                <div>
                  <span>进行中</span>
                  <strong>{formatNumber(batchActive)}</strong>
                </div>
                <div>
                  <span>已完成</span>
                  <strong>{formatNumber(batchSucceeded)}</strong>
                </div>
                <div>
                  <span>失败</span>
                  <strong>{formatNumber(batchFailed)}</strong>
                </div>
              </div>
              <p className="muted">
                每个文件独立处理：上传成功后立即提交后台导入并轮询状态；失败信息会保留在对应文件行，可修正后重试或移出队列。
              </p>
              <div className="limits-box">
                <span>默认工作表：每个文件首个工作表</span>
                <span>字段类型：上传解析时推断，可改单文件自定义</span>
                <span>归属：{scopeLabel(activeTaskId, tasks)}</span>
              </div>
            </section>
          ) : (
            <section className="card status-card" aria-live="polite">
              <div className="section-heading tight">
                <div>
                  <p className="eyebrow">导入状态</p>
                  <h2>{job ? job.datasetName : '等待导入任务'}</h2>
                </div>
                {job && <StatusBadge status={job.status} />}
              </div>

              {!job && (
                <div className="guide">
                  <div className="guide-step">
                    <span>1</span>
                    <div>
                      <strong>上传并解析</strong>
                      <p>读取工作表名称、表头、预计行数与推断字段类型。</p>
                    </div>
                  </div>
                  <div className="guide-step">
                    <span>2</span>
                    <div>
                      <strong>映射字段类型</strong>
                      <p>单文件可自定义工作表、数据集名称与逐列类型映射。</p>
                    </div>
                  </div>
                  <div className="guide-step">
                    <span>3</span>
                    <div>
                      <strong>写入 Parquet</strong>
                      <p>DuckDB 分批转换，发布为可跨任务复用的数据集。</p>
                    </div>
                  </div>
                  {limits && (
                    <div className="limits-box">
                      <span>分页每页最多 {formatNumber(limits.queryMaxPageSize)} 行</span>
                      <span>超时 {limits.queryTimeoutSeconds} 秒</span>
                      <span>预览 {limits.previewRows} 行</span>
                    </div>
                  )}
                </div>
              )}

              {job && (
                <div className="job-status">
                  <div className="job-meta">
                    <span>工作表</span>
                    <strong>{job.sheetName}</strong>
                  </div>
                  <div className="job-meta">
                    <span>已处理</span>
                    <strong>{job.rowsProcessed.toLocaleString('zh-CN')} 行</strong>
                  </div>
                  <div className="job-meta">
                    <span>耗时</span>
                    <strong>{formatDuration(job.elapsedMs)}</strong>
                  </div>
                  <div className="job-meta">
                    <span>归属范围</span>
                    <strong>{scopeLabel(activeTaskId, tasks)}</strong>
                  </div>

                  {(job.status === 'queued' || job.status === 'running') && (
                    <>
                      <div className="progress-track indeterminate">
                        <div className="progress-fill" />
                      </div>
                      <p className="muted">
                        {job.status === 'queued'
                          ? '任务已进入队列，等待导入线程。'
                          : '正在逐行转换并写入 Parquet，请保持页面打开。'}
                      </p>
                    </>
                  )}

                  {job.status === 'succeeded' && (
                    <>
                      <div className="progress-track">
                        <div className="progress-fill complete" />
                      </div>
                      <div className="success-box">
                        <strong>数据集已发布</strong>
                        <span>{job.rowCount.toLocaleString('zh-CN')} 行已写入 Parquet</span>
                        <code>{job.datasetId}</code>
                      </div>
                      <div className="status-actions">
                        {job.datasetId && (
                          <button
                            type="button"
                            className="button primary"
                            onClick={() => onOpenDataset(job.datasetId as string)}
                          >
                            查看数据集
                          </button>
                        )}
                        <button type="button" className="button ghost" onClick={resetAll}>
                          继续导入
                        </button>
                      </div>
                    </>
                  )}

                  {job.status === 'failed' && (
                    <div className="notice error" role="alert">
                      <strong>导入失败</strong>
                      <span>{job.message}</span>
                      {(job.cell || job.row != null) && (
                        <span className="error-location">
                          {job.cell ? `单元格 ${job.cell}` : ''}
                          {job.row != null && job.column != null
                            ? ` · 第 ${job.row} 行，第 ${job.column} 列`
                            : ''}
                        </span>
                      )}
                      <span className="muted">
                        失败不会生成数据集，上传文件保留，可调整类型映射后重试。
                      </span>
                    </div>
                  )}
                </div>
              )}
            </section>
          )}

          <section className="card subtle-card">
            <h3>数据与隐私</h3>
            <p className="muted">
              数据仅保存在本机 <code>K1_DATA_HOME</code>{' '}
              目录；上传文件使用系统临时目录，成功导入后删除。仓库示例与测试使用合成数据；工具本身可处理你本地的 .xlsx 文件，不会上传到外部服务。
            </p>
          </section>
        </aside>
      </div>
    </div>
  )
}
