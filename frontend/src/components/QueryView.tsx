import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type KeyboardEvent,
} from 'react'
import { api } from '../api'
import { useProviderConfig } from '../providerConfig'
import {
  errorText,
  formatDuration,
  formatNumber,
  scopeLabel,
  typeLabel,
} from '../format'
import {
  aliasContextAt,
  formatSql,
  parseDatasetAliases,
  qualifiedColumn,
  quoteIdentifier,
} from '../sql'
import type {
  ColumnSpec,
  DatasetMetadata,
  HealthLimits,
  Nl2SqlPreview,
  TableResult,
  TaskInfo,
} from '../types'
import { DataTable } from './DataTable'
import { Spinner } from './StatusBadge'
import {
  LOOKUP_LIST_COLUMNS,
  LOOKUP_PORTRAIT_KEY_COLUMN,
  LOOKUP_PORTRAIT_VALUE_COLUMN,
  LOOKUP_PORTRAIT_TIME_COLUMN,
  composeQuestionWithAliasNotes,
  detectListLookupIntent,
  generateLookupSql,
  getLookupScopeAvailability,
  isLookupRoleEligible,
  rankLookupCandidates,
  shortDatasetId,
  type LookupCandidate,
  type LookupScope,
} from './listLookup'
import './ListLookupPanel.css'

interface QueryViewProps {
  datasets: DatasetMetadata[]
  tasks: TaskInfo[]
  activeTaskId: string | null
  limits: HealthLimits | null
  focusDatasetId: string | null
  onGoImport: () => void
  onGoSettings: () => void
  onDatasetsChanged: () => Promise<void>
  onOpenAnalysisDataset: (datasetId: string) => void
}

interface CompletionState {
  alias: string
  prefixStart: number
  end: number
  columns: ColumnSpec[]
}

const AGGREGATE_SQL = `SELECT 机构编码,
       COUNT(*) AS 保单数,
       SUM(保费金额) AS 总保费
FROM dataset_0
GROUP BY 机构编码
ORDER BY 机构编码`

const JOIN_SQL = `SELECT i.机构名称,
       COUNT(*) AS 保单数,
       SUM(r.保费金额) AS 总保费
FROM dataset_0 r
JOIN dataset_1 i ON r.机构编码 = i.机构编码
GROUP BY i.机构名称, i.机构编码
ORDER BY i.机构编码`

export function QueryView({
  datasets,
  tasks,
  activeTaskId,
  limits,
  focusDatasetId,
  onGoImport,
  onGoSettings,
  onDatasetsChanged,
  onOpenAnalysisDataset,
}: QueryViewProps) {
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [datasetSearch, setDatasetSearch] = useState('')
  const [sql, setSql] = useState('')
  const [result, setResult] = useState<TableResult | null>(null)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(50)
  const [columnSearch, setColumnSearch] = useState('')
  const [editorNotice, setEditorNotice] = useState<string | null>(null)
  const [completions, setCompletions] = useState<CompletionState | null>(null)
  const [completionIndex, setCompletionIndex] = useState(0)
  const [saveName, setSaveName] = useState('查询结果')
  const [saveTaskId, setSaveTaskId] = useState(activeTaskId ?? '')
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [saveNotice, setSaveNotice] = useState<string | null>(null)
  const [question, setQuestion] = useState('')
  const [preview, setPreview] = useState<Nl2SqlPreview | null>(null)
  const [previewError, setPreviewError] = useState<string | null>(null)
  const [generating, setGenerating] = useState(false)
  const [aiError, setAiError] = useState<string | null>(null)
  const [aiNotice, setAiNotice] = useState<string | null>(null)
  const [lookupMode, setLookupMode] = useState<'auto' | 'local' | 'general'>('auto')
  const [lookupListId, setLookupListId] = useState('')
  const [lookupPortraitId, setLookupPortraitId] = useState('')
  const [lookupScope, setLookupScope] = useState<LookupScope | ''>('')
  const [lookupIncludeMarker, setLookupIncludeMarker] = useState(true)
  const [lookupNotice, setLookupNotice] = useState<string | null>(null)
  const [lookupError, setLookupError] = useState<string | null>(null)
  const [aliasNotes, setAliasNotes] = useState<Record<string, string>>({})
  const editorRef = useRef<HTMLTextAreaElement | null>(null)
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const pendingCursor = useRef<number | null>(null)
  const appliedFocusRef = useRef<string | null>(null)
  const sqlRef = useRef('')
  const lastAutoSqlRef = useRef('')
  const aiRequestSeqRef = useRef(0)
  const lookupListManualRef = useRef(false)
  const lookupPortraitManualRef = useRef(false)

  const maxDatasets = limits?.maxDatasetsPerQuery ?? 5
  const maxPageSize = limits?.queryMaxPageSize ?? 1000
  const timeoutSeconds = limits?.queryTimeoutSeconds ?? 8

  const {
    config: aiConfig,
    configError: aiConfigError,
    provider,
    setProvider,
    revision: aiRevision,
  } = useProviderConfig(api.getNl2SqlConfig)

  useEffect(() => {
    if (aiRevision === 0) return
    setPreview(null)
    setPreviewError(null)
    setAiError(null)
  }, [aiRevision])

  useEffect(() => {
    if (pageSize > maxPageSize) {
      setPageSize(maxPageSize)
    }
  }, [pageSize, maxPageSize])

  useEffect(() => {
    if (!focusDatasetId || focusDatasetId === appliedFocusRef.current) return
    if (!datasets.some((item) => item.id === focusDatasetId)) return
    appliedFocusRef.current = focusDatasetId
    setSelectedIds((previous) => {
      if (previous.includes(focusDatasetId)) return previous
      if (previous.length >= maxDatasets) return previous
      return [...previous, focusDatasetId]
    })
  }, [focusDatasetId, datasets, maxDatasets])

  const datasetNeedle = datasetSearch.trim().toLowerCase()
  const filteredDatasets = useMemo(
    () =>
      datasetNeedle
        ? datasets.filter((item) =>
            item.name.toLowerCase().includes(datasetNeedle),
          )
        : datasets,
    [datasets, datasetNeedle],
  )

  useEffect(() => {
    if (pendingCursor.current === null || !editorRef.current) return
    const position = pendingCursor.current
    pendingCursor.current = null
    const editor = editorRef.current
    editor.focus()
    editor.setSelectionRange(position, position)
  }, [sql])

  const mapping = useMemo(
    () =>
      selectedIds.map((id, index) => ({
        view: `dataset_${index}`,
        dataset: datasets.find((item) => item.id === id),
      })),
    [selectedIds, datasets],
  )

  const composedQuestion = useMemo(
    () =>
      composeQuestionWithAliasNotes(
        question,
        mapping.map((item) => ({
          alias: item.view,
          note: aliasNotes[item.view] ?? '',
        })),
      ),
    [question, mapping, aliasNotes],
  )

  const lookupIntentDetected = useMemo(
    () => detectListLookupIntent(question),
    [question],
  )
  const lookupActive =
    lookupMode === 'local' || (lookupMode === 'auto' && lookupIntentDetected)

  const listCandidates = useMemo(
    () => rankLookupCandidates(datasets, 'list', activeTaskId),
    [datasets, activeTaskId],
  )
  const portraitCandidates = useMemo(
    () => rankLookupCandidates(datasets, 'portrait', activeTaskId),
    [datasets, activeTaskId],
  )
  const usableListCandidates = useMemo(
    () => listCandidates.filter((candidate) => candidate.usable),
    [listCandidates],
  )
  const usablePortraitCandidates = useMemo(
    () => portraitCandidates.filter((candidate) => candidate.usable),
    [portraitCandidates],
  )

  useEffect(() => {
    const selectedList = selectedIds
      .map((id) => usableListCandidates.find((candidate) => candidate.id === id))
      .find((candidate): candidate is LookupCandidate => Boolean(candidate))
    const selectedPortrait = selectedIds
      .map((id) =>
        usablePortraitCandidates.find((candidate) => candidate.id === id),
      )
      .find((candidate): candidate is LookupCandidate => Boolean(candidate))
    setLookupListId((previous) => {
      const previousValid =
        Boolean(previous) &&
        usableListCandidates.some((candidate) => candidate.id === previous)
      if (
        previousValid &&
        (lookupListManualRef.current ||
          !selectedList ||
          selectedList.id === previous)
      ) {
        return previous
      }
      if (!previousValid) lookupListManualRef.current = false
      return selectedList?.id ?? usableListCandidates[0]?.id ?? ''
    })
    setLookupPortraitId((previous) => {
      const previousValid =
        Boolean(previous) &&
        usablePortraitCandidates.some((candidate) => candidate.id === previous)
      if (
        previousValid &&
        (lookupPortraitManualRef.current ||
          !selectedPortrait ||
          selectedPortrait.id === previous)
      ) {
        return previous
      }
      if (!previousValid) lookupPortraitManualRef.current = false
      return selectedPortrait?.id ?? usablePortraitCandidates[0]?.id ?? ''
    })
  }, [usableListCandidates, usablePortraitCandidates, selectedIds])

  useEffect(() => {
    setLookupScope('')
  }, [lookupListId])

  const lookupListDataset =
    datasets.find((item) => item.id === lookupListId) ?? null
  const lookupPortraitDataset =
    datasets.find((item) => item.id === lookupPortraitId) ?? null
  const lookupScopeAvailability = useMemo(
    () => getLookupScopeAvailability(lookupListDataset?.columns ?? []),
    [lookupListDataset],
  )

  useEffect(() => {
    if (lookupScope && !lookupScopeAvailability[lookupScope]) {
      setLookupScope('')
    }
  }, [lookupScope, lookupScopeAvailability])

  const selectionSignature = selectedIds.join('\u0001')
  useEffect(() => {
    setAliasNotes({})
  }, [selectionSignature])

  useEffect(() => {
    aiRequestSeqRef.current += 1
    setGenerating(false)
    setAiError(null)
    setAiNotice(null)
  }, [selectedIds, composedQuestion, provider, lookupActive, activeTaskId, aiRevision])

  useEffect(() => {
    if (
      !aiConfig?.enabled ||
      !provider ||
      lookupActive ||
      !composedQuestion.trim() ||
      selectedIds.length === 0
    ) {
      setPreview(null)
      setPreviewError(null)
      return
    }
    let active = true
    setPreview(null)
    setPreviewError(null)
    const timer = window.setTimeout(() => {
      api
        .previewNl2Sql({
          datasetIds: selectedIds,
          question: composedQuestion,
          provider,
          taskId: activeTaskId,
        })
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
  }, [
    aiConfig?.enabled,
    provider,
    composedQuestion,
    selectedIds,
    activeTaskId,
    aiRevision,
    lookupActive,
  ])

  const searchNeedle = columnSearch.trim().toLowerCase()
  const filteredMapping = useMemo(
    () =>
      mapping.map((item) => ({
        ...item,
        columns:
          item.dataset?.columns.filter((column) => {
            if (!searchNeedle) return true
            return (
              column.name.toLowerCase().includes(searchNeedle) ||
              column.type.toLowerCase().includes(searchNeedle) ||
              typeLabel(column.type).toLowerCase().includes(searchNeedle)
            )
          }) ?? [],
      })),
    [mapping, searchNeedle],
  )
  const totalColumns = mapping.reduce(
    (sum, item) => sum + (item.dataset?.columns.length ?? 0),
    0,
  )
  const filteredColumns = filteredMapping.reduce(
    (sum, item) => sum + item.columns.length,
    0,
  )

  const updateCompletions = (text: string, cursor: number) => {
    const context = aliasContextAt(text, cursor)
    if (!context) {
      setCompletions(null)
      return
    }
    const aliases = parseDatasetAliases(text)
    const index = aliases.get(context.alias.toLowerCase())
    if (index === undefined || index >= selectedIds.length) {
      setCompletions(null)
      return
    }
    const dataset = datasets.find((item) => item.id === selectedIds[index])
    if (!dataset) {
      setCompletions(null)
      return
    }
    const prefix = context.prefix.toLowerCase()
    const columns = dataset.columns
      .filter((column) => column.name.toLowerCase().includes(prefix))
      .slice(0, 30)
    if (columns.length === 0) {
      setCompletions(null)
      return
    }
    setCompletions({
      alias: context.alias,
      prefixStart: context.prefixStart,
      end: context.end,
      columns,
    })
    setCompletionIndex(0)
  }

  const resetQueryOutput = () => {
    setResult(null)
    setError(null)
    setPage(1)
    setSaveError(null)
    setSaveNotice(null)
  }

  const applySqlChange = (nextSql: string, options?: { auto?: boolean }) => {
    setSql(nextSql)
    sqlRef.current = nextSql
    lastAutoSqlRef.current = options?.auto ? nextSql : ''
    resetQueryOutput()
    setEditorNotice(null)
  }

  const toggleDataset = (datasetId: string) => {
    resetQueryOutput()
    setCompletions(null)
    if (selectedIds.includes(datasetId)) {
      setSelectedIds(selectedIds.filter((id) => id !== datasetId))
      return
    }
    if (selectedIds.length >= maxDatasets) {
      setError(`单次最多选择 ${maxDatasets} 个数据集`)
      return
    }
    setSelectedIds([...selectedIds, datasetId])
  }

  const applyExample = (kind: 'aggregate' | 'join') => {
    if (kind === 'aggregate') {
      if (datasets.length === 0) {
        setError('还没有数据集，请先导入 Excel')
        return
      }
      if (selectedIds.length === 0) {
        setSelectedIds([datasets[0].id])
      }
      applySqlChange(AGGREGATE_SQL)
      return
    }
    if (datasets.length < 2) {
      setError('关联示例至少需要两个数据集，请先导入续保明细与机构表')
      return
    }
    if (selectedIds.length < 2) {
      setSelectedIds([datasets[0].id, datasets[1].id])
    }
    applySqlChange(JOIN_SQL)
  }

  const insertAtCursor = (text: string) => {
    const editor = editorRef.current
    const start = editor?.selectionStart ?? sql.length
    const end = editor?.selectionEnd ?? sql.length
    const nextSql = sql.slice(0, start) + text + sql.slice(end)
    applySqlChange(nextSql)
    pendingCursor.current = start + text.length
    setCompletions(null)
  }

  const insertQualifiedColumn = (alias: string, columnName: string) => {
    insertAtCursor(qualifiedColumn(alias, columnName))
  }

  const applyCompletion = (column: ColumnSpec) => {
    const editor = editorRef.current
    const cursor = editor?.selectionStart ?? completions?.end ?? sql.length
    const context = aliasContextAt(sql, cursor)
    const prefixStart = context?.prefixStart ?? completions?.prefixStart
    const end = context?.end ?? completions?.end ?? cursor
    if (prefixStart === undefined) return
    const replacement = quoteIdentifier(column.name)
    const nextSql = sql.slice(0, prefixStart) + replacement + sql.slice(end)
    applySqlChange(nextSql)
    pendingCursor.current = prefixStart + replacement.length
    setCompletions(null)
  }

  const handleFormat = () => {
    if (!sql.trim()) {
      setError('请先输入或导入 SQL')
      return
    }
    const formatted = formatSql(sql)
    applySqlChange(formatted)
    setEditorNotice('已按 SQL 语法格式化：关键字大写、子句换行，字符串与带引号标识符保持不变。')
  }

  const handleSqlFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    try {
      const buffer = await file.arrayBuffer()
      const text = new TextDecoder('utf-8', { fatal: true }).decode(buffer)
      applySqlChange(text.replace(/^\ufeff/, ''))
      setEditorNotice(`已导入 ${file.name}（UTF-8）到编辑器，供检查后手动运行；不会自动执行。`)
    } catch {
      setError('无法读取 SQL 文件：请选择 UTF-8 编码的 .sql 文件')
    }
  }

  const executeQuery = async (targetPage: number) => {
    if (selectedIds.length === 0) {
      setError('请至少选择一个数据集')
      return
    }
    if (!sql.trim()) {
      setError('请输入只读 SELECT 查询')
      return
    }
    setRunning(true)
    setError(null)
    setSaveError(null)
    setSaveNotice(null)
    setCompletions(null)
    try {
      const next = await api.runQuery({
        datasetIds: selectedIds,
        sql,
        page: targetPage,
        pageSize,
        taskId: activeTaskId,
      })
      setResult(next)
      setPage(next.page ?? targetPage)
    } catch (nextError) {
      setResult(null)
      setError(errorText(nextError))
    } finally {
      setRunning(false)
    }
  }

  const run = () => {
    setPage(1)
    void executeQuery(1)
  }

  const changePage = (nextPage: number) => {
    if (running || nextPage < 1) return
    setPage(nextPage)
    void executeQuery(nextPage)
  }

  const changePageSize = (nextSize: number) => {
    setPageSize(nextSize)
    resetQueryOutput()
  }

  const generate = async () => {
    if (lookupActive) {
      setAiError(
        '当前为名单关联模式：请使用本地“名单关联 / 查询口径”生成 SQL，或先切换到“普通问答”。',
      )
      return
    }
    if (selectedIds.length === 0) {
      setAiError('请至少选择一个数据集')
      return
    }
    if (!provider) {
      setAiError('没有可用的模型提供方')
      return
    }
    if (!composedQuestion.trim()) {
      setAiError('请输入自然语言问题')
      return
    }
    const seq = aiRequestSeqRef.current + 1
    aiRequestSeqRef.current = seq
    setGenerating(true)
    setAiError(null)
    setAiNotice(null)
    try {
      const next = await api.generateNl2Sql({
        datasetIds: selectedIds,
        question: composedQuestion,
        provider,
        taskId: activeTaskId,
      })
      if (seq !== aiRequestSeqRef.current) return
      const currentSql = sqlRef.current
      if (
        currentSql.trim() &&
        currentSql !== next.sql &&
        currentSql !== lastAutoSqlRef.current
      ) {
        if (
          !window.confirm(
            'SQL 编辑器中有手工修改的内容。是否用模型新生成的 SQL 覆盖？',
          )
        ) {
          setAiNotice('已保留编辑器中的现有 SQL，未覆盖。')
          return
        }
      }
      applySqlChange(next.sql, { auto: true })
      setAiNotice(
        `已生成 SQL 草稿（${next.provider} · ${next.model}）。请检查后点击“运行查询”执行。`,
      )
    } catch (nextError) {
      if (seq !== aiRequestSeqRef.current) return
      setAiError(errorText(nextError))
    } finally {
      if (seq === aiRequestSeqRef.current) setGenerating(false)
    }
  }

  const lookupSelectionTarget = useMemo(() => {
    if (!lookupListDataset || !lookupPortraitDataset) return null
    return [lookupListDataset.id, lookupPortraitDataset.id]
  }, [lookupListDataset, lookupPortraitDataset])
  const lookupSelectionChanged =
    lookupSelectionTarget !== null &&
    (selectedIds.length !== 2 ||
      selectedIds[0] !== lookupSelectionTarget[0] ||
      selectedIds[1] !== lookupSelectionTarget[1])

  const lookupPortraitHasTime =
    lookupPortraitDataset?.columns.some(
      (column) => column.name.trim() === LOOKUP_PORTRAIT_TIME_COLUMN,
    ) ?? false

  const handleLookupGenerate = () => {
    setLookupNotice(null)
    setLookupError(null)
    if (!lookupListDataset) {
      setLookupError('请选择名单表（需包含投保人客户号和/或被保人客户号）。')
      return
    }
    if (!lookupPortraitDataset) {
      setLookupError('请选择画像表（需包含客户号和客户基础画像）。')
      return
    }
    if (!isLookupRoleEligible(lookupPortraitDataset, 'portrait')) {
      setLookupError('画像表缺少客户号或客户基础画像字段，无法生成关联 SQL。')
      return
    }
    if (!lookupScope) {
      setLookupError('请先明确选择统计口径：投保人 / 被保人 / 两者合并去重。')
      return
    }
    if (!lookupScopeAvailability[lookupScope]) {
      setLookupError('当前名单表缺少所选统计口径所需字段，请重新选择口径或名单表。')
      return
    }
    let nextSql = ''
    try {
      nextSql = generateLookupSql({
        listColumns: lookupListDataset.columns,
        portraitColumns: lookupPortraitDataset.columns,
        scope: lookupScope,
        includeMissingMarker: lookupIncludeMarker,
      })
    } catch (nextError) {
      setLookupError(errorText(nextError))
      return
    }
    if (!lookupSelectionTarget) {
      setLookupError('无法确定要使用的名单表与画像表。')
      return
    }
    const currentSql = sqlRef.current
    const overwriteSql =
      currentSql.trim() !== '' &&
      currentSql !== nextSql &&
      currentSql !== lastAutoSqlRef.current
    if (lookupSelectionChanged || overwriteSql) {
      const messages: string[] = []
      if (lookupSelectionChanged) {
        messages.push(
          `生成前需要把已选数据集调整为：\n` +
            `dataset_0 = 名单表（${lookupListDataset.name}）\n` +
            `dataset_1 = 画像表（${lookupPortraitDataset.name}）\n` +
            `当前已选 ${selectedIds.length} 个数据集将被替换。`,
        )
      }
      if (overwriteSql) {
        messages.push('SQL 编辑器中有手工修改的内容，新的关联 SQL 将覆盖当前内容。')
      }
      if (!window.confirm(messages.join('\n\n'))) {
        setLookupNotice('已取消生成：未调整已选数据集，也未修改 SQL。')
        return
      }
    }
    if (lookupSelectionChanged) {
      setSelectedIds(lookupSelectionTarget)
    }
    applySqlChange(nextSql, { auto: true })
    setLookupNotice(
      `已生成确定性关联 SQL 草稿${
        lookupSelectionChanged
          ? '，并将已选数据集调整为 dataset_0 名单表、dataset_1 画像表'
          : ''
      }。仅填入编辑器，未调用模型、未自动运行；可继续手工编辑。`,
    )
  }

  const saveResult = async () => {
    if (!result) {
      setSaveError('请先运行查询并获得结果')
      return
    }
    if (!sql.trim()) {
      setSaveError('SQL 不能为空')
      return
    }
    if (!saveName.trim()) {
      setSaveError('请输入新数据集名称')
      return
    }
    setSaving(true)
    setSaveError(null)
    setSaveNotice(null)
    try {
      const saved = await api.saveQueryResult({
        datasetIds: selectedIds,
        sql,
        name: saveName.trim(),
        taskId: saveTaskId || null,
      })
      setSaveNotice(
        `已保存完整结果到「${saved.name}」：${formatNumber(saved.rowCount)} 行，` +
          `归属 ${scopeLabel(saved.taskId, tasks)}。正在打开 AI 分析…`,
      )
      await onDatasetsChanged()
      onOpenAnalysisDataset(saved.id)
    } catch (nextError) {
      setSaveError(errorText(nextError))
    } finally {
      setSaving(false)
    }
  }

  const onSqlKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
      event.preventDefault()
      run()
      return
    }
    if (completions && completions.columns.length > 0) {
      if (event.key === 'ArrowDown') {
        event.preventDefault()
        setCompletionIndex((previous) => (previous + 1) % completions.columns.length)
        return
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault()
        setCompletionIndex(
          (previous) =>
            (previous - 1 + completions.columns.length) % completions.columns.length,
        )
        return
      }
      if (event.key === 'Enter' || event.key === 'Tab') {
        event.preventDefault()
        applyCompletion(completions.columns[completionIndex] ?? completions.columns[0])
        return
      }
      if (event.key === 'Escape') {
        event.preventDefault()
        setCompletions(null)
      }
    }
  }

  const refreshCompletions = (element: HTMLTextAreaElement) => {
    updateCompletions(element.value, element.selectionStart ?? element.value.length)
  }

  const pageSizeOptions = useMemo(() => {
    const options = [20, 50, 100, 200, 250, 500, 1000].filter(
      (value) => value <= maxPageSize,
    )
    if (!options.includes(pageSize) && pageSize <= maxPageSize) {
      options.push(pageSize)
      options.sort((left, right) => left - right)
    }
    if (options.length === 0) options.push(maxPageSize)
    return options
  }, [maxPageSize, pageSize])

  const currentPage = result?.page ?? page
  const currentPageSize = result?.pageSize ?? pageSize

  return (
    <div className="query-view">
      <div className="page-heading">
        <div>
          <p className="eyebrow">查询分析</p>
          <h2>DuckDB 只读查询与分页</h2>
          <p className="muted">
            选中的数据集按顺序映射为 dataset_0、dataset_1…；分页由服务端真实执行，
            可将完整查询结果保存为新的本地 Parquet 数据集。当前范围：
            <span className={`scope-badge${activeTaskId ? ' task' : ' public'}`}>
              {scopeLabel(activeTaskId, tasks)}
            </span>
          </p>
        </div>
        <div className="heading-actions">
          <span className="pill">只读 SELECT</span>
          <span className="pill subtle">
            超时 {timeoutSeconds} 秒 · 每页最多 {formatNumber(maxPageSize)} 行
          </span>
        </div>
      </div>

      {datasets.length === 0 ? (
        <div className="card empty-state">
          <span className="empty-icon" aria-hidden="true">
            ⌕
          </span>
          <h3>当前范围暂无可查询的数据集</h3>
          <p>
            当前范围仅包含公共数据与当前任务数据。先导入至少一个 Excel
            工作表，或切换任务 / 调整已有数据集归属。
          </p>
          <button type="button" className="button primary" onClick={onGoImport}>
            去导入数据
          </button>
        </div>
      ) : (
        <div className="query-layout">
          <aside className="card query-side">
            <div className="section-heading tight">
              <div>
                <h3>选择数据集</h3>
                <p className="muted">勾选顺序决定 dataset_N 的编号（公共 + 当前任务）。</p>
              </div>
              <span className="pill subtle">
                {selectedIds.length}/{maxDatasets}
              </span>
            </div>

            <div className="dataset-list-search">
              <input
                className="list-search"
                value={datasetSearch}
                onChange={(event) => setDatasetSearch(event.target.value)}
                placeholder="按名称搜索数据集…"
                aria-label="按名称搜索查询数据集"
              />
              {datasetSearch && (
                <button
                  type="button"
                  className="button ghost small"
                  onClick={() => setDatasetSearch('')}
                >
                  清除
                </button>
              )}
              <span className="muted small-text">
                匹配 {formatNumber(filteredDatasets.length)} /{' '}
                {formatNumber(datasets.length)}；筛选不会改变已选{' '}
                {selectedIds.length} 个数据集
              </span>
            </div>
            <div className="dataset-check-list">
              {filteredDatasets.length === 0 && (
                <div className="list-empty muted">
                  没有名称匹配的数据集；已选数据集保持不变。
                </div>
              )}
              {filteredDatasets.map((dataset) => {
                const index = selectedIds.indexOf(dataset.id)
                return (
                  <label
                    className={`dataset-check${index >= 0 ? ' checked' : ''}`}
                    key={dataset.id}
                  >
                    <input
                      type="checkbox"
                      checked={index >= 0}
                      onChange={() => toggleDataset(dataset.id)}
                    />
                    <span className="dataset-check-body">
                      <strong>{dataset.name}</strong>
                      <span>
                        <span
                          className={`scope-badge${dataset.taskId ? ' task' : ' public'}`}
                        >
                          归属：{scopeLabel(dataset.taskId, tasks)}
                        </span>{' '}
                        {dataset.linkedPublic && (
                          <span className="scope-badge public">公共引用</span>
                        )}
                        {(dataset.linkedTaskIds ?? []).map((taskId) => (
                          <span className="scope-badge task" key={taskId}>
                            引用：{scopeLabel(taskId, tasks)}
                          </span>
                        ))}{' '}
                        {formatNumber(dataset.rowCount)} 行 · {dataset.columns.length} 列
                      </span>
                    </span>
                    {index >= 0 && <span className="view-badge">dataset_{index}</span>}
                  </label>
                )
              })}
            </div>

            {mapping.length > 0 && (
              <div className="selected-tables">
                <div className="selected-tables-head">
                  <span className="mapping-title">已选数据表与字段</span>
                  <span className="pill subtle">{formatNumber(totalColumns)} 列</span>
                </div>
                <input
                  className="column-search"
                  value={columnSearch}
                  onChange={(event) => setColumnSearch(event.target.value)}
                  placeholder="搜索字段名或类型…"
                  aria-label="搜索已选表字段"
                />
                {searchNeedle && (
                  <p className="muted small-text">
                    匹配 {formatNumber(filteredColumns)} / {formatNumber(totalColumns)} 列
                  </p>
                )}
                <div className="selected-table-list">
                  {filteredMapping.map((item) => {
                    const dataset = item.dataset
                    if (!dataset) return null
                    return (
                      <div className="field-table-card" key={item.view}>
                        <div className="field-table-head">
                          <div>
                            <code>{item.view}</code>
                            <strong>{dataset.name}</strong>
                          </div>
                          <div className="field-table-meta">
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
                            <span>
                              {dataset.columns.length} 列 · {formatNumber(dataset.rowCount)} 行
                            </span>
                          </div>
                        </div>
                        <div className="field-list">
                          {item.columns.length === 0 ? (
                            <span className="muted small-text">无匹配字段</span>
                          ) : (
                            item.columns.map((column) => (
                              <button
                                type="button"
                                key={column.name}
                                className="field-chip"
                                title={`点击插入 ${qualifiedColumn(item.view, column.name)}`}
                                onClick={() =>
                                  insertQualifiedColumn(item.view, column.name)
                                }
                              >
                                <span>{column.name}</span>
                                <em>{typeLabel(column.type)}</em>
                              </button>
                            ))
                          )}
                        </div>
                      </div>
                    )
                  })}
                </div>
                <p className="hint">
                  点击字段会在 SQL 编辑器光标处插入带引号的限定列名，例如
                  <code>"dataset_0"."机构编码"</code>。
                </p>
              </div>
            )}

            <div className="example-box">
              <span className="mapping-title">示例查询（使用示例表头）</span>
              <button
                type="button"
                className="example-button"
                onClick={() => applyExample('aggregate')}
              >
                <strong>续保明细聚合</strong>
                <span>按机构统计保单数与总保费</span>
              </button>
              <button
                type="button"
                className="example-button"
                onClick={() => applyExample('join')}
                disabled={datasets.length < 2}
                title={datasets.length < 2 ? '至少需要两个数据集' : undefined}
              >
                <strong>机构关联</strong>
                <span>续保明细 JOIN 机构表</span>
              </button>
            </div>
          </aside>

          <div className="query-main">
            <section className={`card nl2sql-card${lookupActive ? ' lookup-active' : ''}`}>
              <div className="section-heading tight">
                <div>
                  <h3>自然语言生成 SQL</h3>
                  <p className="muted">
                    模型只收到问题和 dataset_N 的字段名/类型，不含数据行、数据集名称、文件名或查询结果；
                    名单关联为本地确定性生成，不调用模型。两类生成结果都只是可编辑草稿，不会自动执行。
                  </p>
                </div>
                <span className={`pill ${aiConfig?.enabled ? 'success' : 'subtle'}`}>
                  {aiConfig?.enabled ? 'AI 已启用' : 'AI 未启用'}
                </span>
              </div>

              {aiConfigError && (
                <div className="notice warning" role="alert">
                  <strong>无法读取模型配置</strong>
                  <span>{aiConfigError}</span>
                </div>
              )}

              {!aiConfig && !aiConfigError && (
                <p className="muted">正在读取模型配置…</p>
              )}

              {aiConfig && !aiConfig.enabled && (
                <div className="nl2sql-disabled">
                  <span className="pill subtle">AI 未启用</span>
                  <p className="muted">
                    {aiConfig.message ??
                      '请配置 config/models.local.toml 或设置 K1_MODELS_CONFIG；下方本地名单关联与手工 SQL 查询不受影响。'}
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

              <div
                className={`nl2sql-form${aiConfig?.enabled ? '' : ' single'}`}
              >
                {aiConfig?.enabled && (
                  <label className="field nl2sql-provider">
                    <span>模型提供方</span>
                    <select
                      value={provider}
                      onChange={(event) => setProvider(event.target.value)}
                    >
                      {aiConfig.providers.map((item) => (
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
                )}
                <label className="field nl2sql-question">
                  <span>自然语言问题</span>
                  <textarea
                    rows={3}
                    value={question}
                    onChange={(event) => setQuestion(event.target.value)}
                    placeholder="例如：按机构编码统计保单数和总保费，并按机构编码排序；或：查询所有拓宽未续保客户的基础信息"
                  />
                </label>
              </div>

              <div
                className={`lookup-panel${lookupActive ? ' active' : ''}`}
                aria-label="名单关联 / 查询口径"
              >
                <div className="lookup-panel-head">
                  <div>
                    <h4>名单关联 / 查询口径</h4>
                    <p className="muted">
                      本地确定性 DuckDB 草稿，可复用于客户 / 人员名单查画像；不调用模型、不自动运行。
                    </p>
                  </div>
                  <div
                    className="lookup-mode-switch"
                    role="group"
                    aria-label="问答模式"
                  >
                    <button
                      type="button"
                      aria-pressed={lookupMode === 'auto'}
                      onClick={() => {
                        setLookupMode('auto')
                        setLookupNotice(null)
                        setLookupError(null)
                      }}
                    >
                      自动
                    </button>
                    <button
                      type="button"
                      aria-pressed={lookupMode === 'local'}
                      onClick={() => {
                        setLookupMode('local')
                        setLookupNotice(null)
                        setLookupError(null)
                      }}
                    >
                      名单关联
                    </button>
                    <button
                      type="button"
                      aria-pressed={lookupMode === 'general'}
                      onClick={() => {
                        setLookupMode('general')
                        setLookupNotice(null)
                        setLookupError(null)
                      }}
                    >
                      普通问答
                    </button>
                  </div>
                </div>
                <p className="lookup-status">
                  {lookupActive ? (
                    <>
                      当前为<strong>名单关联模式</strong>：本地生成关联 SQL，
                      已停用未约束的 AI 预览与生成。
                      {lookupMode === 'auto' && ' 已根据问题意图自动识别。'}
                      切换到“普通问答”后恢复 AI 生成（需已启用模型）。
                    </>
                  ) : (
                    <>
                      当前为<strong>普通问答模式</strong>：
                      {lookupMode === 'general' && lookupIntentDetected
                        ? '问题看似名单关联，但已按你的选择切换为普通问答，不会自动回退到名单关联。'
                        : '将使用自然语言 AI 生成（需已启用模型）。'}
                      也可切换到“名单关联”手动启用本地面板。
                    </>
                  )}
                </p>

                <div className="lookup-grid">
                  <label className="field">
                    <span>名单表（dataset_0）</span>
                    <select
                      value={lookupListId}
                      onChange={(event) => {
                        lookupListManualRef.current = true
                        setLookupListId(event.target.value)
                        setLookupScope('')
                        setLookupNotice(null)
                        setLookupError(null)
                      }}
                      disabled={usableListCandidates.length === 0}
                      aria-label="名单表"
                    >
                      {usableListCandidates.length === 0 && (
                        <option value="">
                          未找到含投保人客户号或被保人客户号的数据集
                        </option>
                      )}
                      {usableListCandidates.map((candidate) => (
                        <option key={candidate.id} value={candidate.id}>
                          {candidate.name} · {scopeLabel(candidate.taskId, tasks)} ·{' '}
                          {shortDatasetId(candidate.id)}
                        </option>
                      ))}
                    </select>
                    <div className="lookup-option-meta">
                      {lookupListDataset ? (
                        <>
                          字段：
                          {LOOKUP_LIST_COLUMNS.map((column, index) => {
                            const available = lookupListDataset.columns.some(
                              (item) => item.name.trim() === column,
                            )
                            return (
                              <span key={column}>
                                {index > 0 ? ' / ' : ''}
                                {column}
                                {available ? '' : '（缺）'}
                              </span>
                            )
                          })}
                          {!selectedIds.includes(lookupListDataset.id) &&
                            ' · 未勾选（生成时将选中）'}
                          <span title={lookupListDataset.id}>
                            {' '}
                            · ID {shortDatasetId(lookupListDataset.id)}
                          </span>
                        </>
                      ) : (
                        '请选择含投保人客户号和/或被保人客户号的名单表'
                      )}
                    </div>
                  </label>

                  <label className="field">
                    <span>画像表（dataset_1）</span>
                    <select
                      value={lookupPortraitId}
                      onChange={(event) => {
                        lookupPortraitManualRef.current = true
                        setLookupPortraitId(event.target.value)
                        setLookupNotice(null)
                        setLookupError(null)
                      }}
                      disabled={usablePortraitCandidates.length === 0}
                      aria-label="画像表"
                    >
                      {usablePortraitCandidates.length === 0 && (
                        <option value="">
                          未找到含客户号与客户基础画像的数据集
                        </option>
                      )}
                      {usablePortraitCandidates.map((candidate) => (
                        <option key={candidate.id} value={candidate.id}>
                          {candidate.name} · {scopeLabel(candidate.taskId, tasks)} ·{' '}
                          {shortDatasetId(candidate.id)}
                        </option>
                      ))}
                    </select>
                    <div className="lookup-option-meta">
                      {lookupPortraitDataset ? (
                        <>
                          字段：{LOOKUP_PORTRAIT_KEY_COLUMN} /{' '}
                          {LOOKUP_PORTRAIT_VALUE_COLUMN}
                          {lookupPortraitHasTime
                            ? ` / ${LOOKUP_PORTRAIT_TIME_COLUMN}`
                            : `（无 ${LOOKUP_PORTRAIT_TIME_COLUMN}）`}
                          {!selectedIds.includes(lookupPortraitDataset.id) &&
                            ' · 未勾选（生成时将选中）'}
                          <span title={lookupPortraitDataset.id}>
                            {' '}
                            · ID {shortDatasetId(lookupPortraitDataset.id)}
                          </span>
                        </>
                      ) : (
                        '请选择含客户号与客户基础画像的画像表'
                      )}
                    </div>
                  </label>

                  <fieldset className="lookup-scope-field">
                    <legend>统计口径（必选）</legend>
                    <div className="lookup-radio-row">
                      {(
                        [
                          {
                            value: 'applicant' as LookupScope,
                            label: '投保人',
                            missing: '投保人客户号',
                          },
                          {
                            value: 'insured' as LookupScope,
                            label: '被保人',
                            missing: '被保人客户号',
                          },
                          {
                            value: 'both' as LookupScope,
                            label: '两者合并去重',
                            missing: '投保人客户号与被保人客户号',
                          },
                        ]
                      ).map((option) => {
                        const available =
                          lookupScopeAvailability[option.value]
                        return (
                          <label
                            key={option.value}
                            className={`lookup-radio${available ? '' : ' disabled'}`}
                            title={
                              available
                                ? undefined
                                : `名单表缺少 ${option.missing}`
                            }
                          >
                            <input
                              type="radio"
                              name="lookup-scope"
                              value={option.value}
                              checked={lookupScope === option.value}
                              disabled={!available}
                              onChange={() => {
                                setLookupScope(option.value)
                                setLookupNotice(null)
                                setLookupError(null)
                              }}
                            />
                            {option.label}
                          </label>
                        )
                      })}
                    </div>
                  </fieldset>
                </div>

                <div className="lookup-interpretation" aria-live="polite">
                  <p>
                    <strong>本地口径解释：</strong>
                    {lookupListDataset && lookupPortraitDataset ? (
                      <>
                        <code>dataset_0</code> = 名单表「
                        {lookupListDataset.name}」（
                        {shortDatasetId(lookupListDataset.id)}），{' '}
                        <code>dataset_1</code> = 画像表「
                        {lookupPortraitDataset.name}」（
                        {shortDatasetId(lookupPortraitDataset.id)}）。SQL 中{' '}
                        <code>ids</code> 为名单去重客户号，<code>ranked</code>{' '}
                        为按客户号分区取最新非空画像。
                      </>
                    ) : (
                      '请先选择名单表与画像表。'
                    )}
                  </p>
                  <p>
                    <strong>统计口径：</strong>
                    {lookupScope === 'applicant'
                      ? '投保人客户号'
                      : lookupScope === 'insured'
                        ? '被保人客户号'
                        : lookupScope === 'both'
                          ? '投保人 + 被保人客户号合并去重（UNION）'
                          : '未选择（必须显式选择）'}
                    ；输出 <code>客户号</code>、<code>客户基础画像</code>
                    {lookupIncludeMarker ? '、画像状态' : ''}。
                  </p>
                  <p>
                    <strong>缺失保留：</strong>
                    名单内客户全部保留（LEFT JOIN），画像为空或缺失时保留为 NULL
                    {lookupIncludeMarker ? ' 并标记为“缺失画像”' : ''}
                    ，不因无画像丢弃客户；客户号去空白、去空串，仅保留非空唯一值，无 LIKE 文本匹配。
                  </p>
                  <p>
                    <strong>画像取值：</strong>
                    {lookupPortraitHasTime
                      ? `按 try_cast(${LOOKUP_PORTRAIT_TIME_COLUMN} AS TIMESTAMP) 倒序、NULL 最后，再按画像文本确定性打破并列，仅取非空客户基础画像。`
                      : `画像表无 ${LOOKUP_PORTRAIT_TIME_COLUMN}，按画像文本确定性打破并列，仅取非空客户基础画像。`}
                  </p>
                </div>

                {(lookupSelectionChanged || lookupError || lookupNotice) && (
                  <div className="lookup-warnings">
                    {lookupSelectionChanged &&
                      lookupListDataset &&
                      lookupPortraitDataset && (
                        <p className="lookup-warning">
                          点击“生成关联 SQL”前会先确认：将已选数据集调整为{' '}
                          <code>dataset_0</code> 名单表「
                          {lookupListDataset.name}」、<code>dataset_1</code>{' '}
                          画像表「{lookupPortraitDataset.name}」（当前已选{' '}
                          {selectedIds.length} 个将被替换）。
                        </p>
                      )}
                    {lookupError && (
                      <p className="lookup-warning error" role="alert">
                        {lookupError}
                      </p>
                    )}
                    {lookupNotice && (
                      <p className="lookup-warning success" role="status">
                        {lookupNotice}
                      </p>
                    )}
                  </div>
                )}

                <div className="lookup-actions">
                  <button
                    type="button"
                    className="button primary"
                    onClick={handleLookupGenerate}
                    disabled={
                      !lookupListDataset ||
                      !lookupPortraitDataset ||
                      !lookupScope ||
                      !lookupScopeAvailability[lookupScope]
                    }
                  >
                    生成关联 SQL
                  </button>
                  <label className="lookup-marker-option">
                    <input
                      type="checkbox"
                      checked={lookupIncludeMarker}
                      onChange={(event) =>
                        setLookupIncludeMarker(event.target.checked)
                      }
                    />
                    附加画像缺失标记
                  </label>
                  <span className="muted">
                    只插入编辑器，不调用模型、不自动运行；生成后仍可自由编辑。
                  </span>
                </div>
              </div>

              {aiConfig?.enabled && !lookupActive && mapping.length > 0 && (
                <div className="alias-notes">
                  <div className="alias-notes-head">
                    <span className="mapping-title">
                      业务含义（可选，仅用户填写）
                    </span>
                    <span className="muted">
                      仅非空时原文附加到问题；不读取文件名；切换数据集后清空。
                    </span>
                  </div>
                  <div className="alias-note-list">
                    {mapping.map((item) =>
                      item.dataset ? (
                        <label className="alias-note-row" key={item.view}>
                          <code>{item.view}</code>
                          <input
                            value={aliasNotes[item.view] ?? ''}
                            onChange={(event) =>
                              setAliasNotes((previous) => ({
                                ...previous,
                                [item.view]: event.target.value,
                              }))
                            }
                            placeholder="例如：dataset_0 是拓宽未续保客户名单"
                            maxLength={200}
                            aria-label={`${item.view} 业务含义`}
                          />
                        </label>
                      ) : null,
                    )}
                  </div>
                </div>
              )}

              {aiConfig?.enabled && (
                <>
                  <div className="nl2sql-preview">
                    <div className="nl2sql-preview-head">
                      <span className="mapping-title">
                        {lookupActive
                          ? 'AI 预览已停用'
                          : '提交前预览：将发送给模型'}
                      </span>
                      {!lookupActive && preview && (
                        <span className="pill subtle">
                          {preview.provider.label} · {preview.provider.model}
                        </span>
                      )}
                    </div>
                    {lookupActive ? (
                      <p className="lookup-ai-blocked">
                        当前为名单关联模式：已停用未约束的 AI 预览与生成。请使用上方本地“名单关联 /
                        查询口径”生成 SQL；如需 AI 自由生成，请切换到“普通问答”。
                      </p>
                    ) : preview ? (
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
                        选择数据集并输入问题后，这里会显示实际发送的问题与字段上下文。
                      </p>
                    )}
                  </div>

                  <div className="nl2sql-actions">
                    <button
                      type="button"
                      className="button primary"
                      onClick={() => void generate()}
                      disabled={
                        lookupActive ||
                        generating ||
                        !provider ||
                        selectedIds.length === 0 ||
                        !composedQuestion.trim()
                      }
                    >
                      {generating ? '生成中…' : '生成 SQL'}
                    </button>
                    <span className="muted">
                      {lookupActive
                        ? '名单关联模式下已停用 AI 生成；切换到“普通问答”或使用上方本地面板。'
                        : '生成后只填入编辑器，必须点击下方“运行查询”才会执行。'}
                    </span>
                  </div>
                  {aiError && (
                    <div className="notice error" role="alert">
                      <strong>生成失败</strong>
                      <span>{aiError}</span>
                    </div>
                  )}
                  {aiNotice && (
                    <div className="notice success" role="status">
                      <strong>SQL 草稿已生成</strong>
                      <span>{aiNotice}</span>
                    </div>
                  )}
                </>
              )}
            </section>

            <section className="card">
              <div className="section-heading tight">
                <div>
                  <h3>SQL 编辑器</h3>
                  <p className="muted">
                    仅允许单条 SELECT / WITH；禁止注释、DDL/DML、外部文件与网络函数。
                    表格别名后输入点号（如 <code>r.</code>）会基于已选实际字段提示补全。
                  </p>
                </div>
                <div className="editor-tools">
                  <button
                    type="button"
                    className="button ghost small"
                    onClick={handleFormat}
                    title="SQL 感知格式化"
                  >
                    格式化 SQL
                  </button>
                  <button
                    type="button"
                    className="button ghost small"
                    onClick={() => fileInputRef.current?.click()}
                  >
                    导入 .sql
                  </button>
                  <input
                    ref={fileInputRef}
                    type="file"
                    accept=".sql,text/plain"
                    className="visually-hidden"
                    onChange={(event) => void handleSqlFile(event)}
                    aria-label="导入 UTF-8 SQL 文件"
                  />
                  <button
                    type="button"
                    className="button ghost small"
                    onClick={() => {
                      applySqlChange('')
                      setCompletions(null)
                    }}
                  >
                    清空
                  </button>
                </div>
              </div>
              {editorNotice && (
                <div className="notice info" role="status">
                  <span>{editorNotice}</span>
                </div>
              )}
              <div className="sql-editor-wrap">
                <textarea
                  ref={editorRef}
                  className="sql-editor"
                  value={sql}
                  onChange={(event) => {
                    const nextSql = event.target.value
                    setSql(nextSql)
                    sqlRef.current = nextSql
                    lastAutoSqlRef.current = ''
                    resetQueryOutput()
                    setEditorNotice(null)
                    updateCompletions(
                      nextSql,
                      event.target.selectionStart ?? nextSql.length,
                    )
                  }}
                  onKeyDown={onSqlKeyDown}
                  onKeyUp={(event) => refreshCompletions(event.currentTarget)}
                  onClick={(event) => refreshCompletions(event.currentTarget)}
                  onSelect={(event) => refreshCompletions(event.currentTarget)}
                  onBlur={() => {
                    window.setTimeout(() => setCompletions(null), 120)
                  }}
                  rows={11}
                  spellCheck={false}
                  placeholder="SELECT 机构编码, COUNT(*) AS 保单数 FROM dataset_0 GROUP BY 机构编码 ORDER BY 机构编码"
                  aria-label="只读 SQL 查询"
                />
                {completions && completions.columns.length > 0 && (
                  <div className="sql-completions" role="listbox" aria-label="字段补全">
                    <div className="sql-completions-head">
                      <code>{completions.alias}.</code> 实际字段（↑↓ 选择，Enter/Tab 插入）
                    </div>
                    {completions.columns.map((column, index) => (
                      <button
                        type="button"
                        key={column.name}
                        role="option"
                        aria-selected={index === completionIndex}
                        className={`sql-completion${index === completionIndex ? ' active' : ''}`}
                        onMouseDown={(event) => {
                          event.preventDefault()
                          applyCompletion(column)
                        }}
                      >
                        <span>{column.name}</span>
                        <em>{typeLabel(column.type)}</em>
                      </button>
                    ))}
                  </div>
                )}
              </div>
              <div className="sql-actions">
                <button
                  type="button"
                  className="button primary"
                  onClick={run}
                  disabled={running || selectedIds.length === 0 || !sql.trim()}
                >
                  {running ? '查询中…' : '运行查询'}
                </button>
                <span className="muted">
                  快捷键 Ctrl/⌘ + Enter · 分页请求由服务端真实执行，每页最多{' '}
                  {formatNumber(maxPageSize)} 行，可翻页浏览完整结果。
                </span>
              </div>
              <p className="hint">
                分页一致性提示：请始终在 SQL 中加入明确的 ORDER BY
                （例如按唯一键或机构编码排序），否则跨页结果顺序可能不一致。
              </p>
            </section>

            {error && (
              <div className="notice error" role="alert">
                <strong>查询失败</strong>
                <span>{error}</span>
              </div>
            )}

            {running && (
              <div className="card loading-card">
                <Spinner label="DuckDB 正在执行只读查询…" />
              </div>
            )}

            {!running && result && (
              <section className="card">
                <div className="section-heading tight">
                  <div>
                    <h3>查询结果</h3>
                    <p className="muted">
                      第 {currentPage} 页 · 每页 {currentPageSize} 行 · 本页{' '}
                      {formatNumber(result.rows.length)} 行 · 耗时{' '}
                      {formatDuration(result.elapsedMs)}
                      {result.hasNext ? ' · 还有下一页' : ''}
                    </p>
                  </div>
                  <div className="result-pills">
                    {result.hasNext && <span className="pill warning">还有下一页</span>}
                    <span className="pill success">执行成功</span>
                  </div>
                </div>

                <div className="pager">
                  <button
                    type="button"
                    className="button ghost small"
                    onClick={() => changePage(currentPage - 1)}
                    disabled={running || !result.hasPrevious}
                  >
                    上一页
                  </button>
                  <span className="pager-label">
                    第 {currentPage} 页
                  </span>
                  <button
                    type="button"
                    className="button ghost small"
                    onClick={() => changePage(currentPage + 1)}
                    disabled={running || !result.hasNext}
                  >
                    下一页
                  </button>
                  <label className="pager-size">
                    <span>每页</span>
                    <select
                      value={pageSize}
                      onChange={(event) =>
                        changePageSize(Number(event.target.value))
                      }
                      aria-label="每页行数"
                    >
                      {pageSizeOptions.map((size) => (
                        <option key={size} value={size}>
                          {size} 行
                        </option>
                      ))}
                    </select>
                  </label>
                </div>

                {result.tables.length > 0 && (
                  <div className="result-mapping">
                    {result.tables.map((table) => (
                      <span key={table.view}>
                        <code>{table.view}</code> {table.name}
                      </span>
                    ))}
                  </div>
                )}

                <DataTable
                  columns={result.columns}
                  rows={result.rows}
                  emptyText="查询没有返回数据行"
                  maxHeight={480}
                />
                <p className="hint">
                  金额以精确十进制文本返回；NULL 显示为 NULL。只读查询在受限 DuckDB
                  沙箱中执行，超时会自动中断。
                </p>

                <div className="save-result-box">
                  <div className="section-heading tight">
                    <div>
                      <h4>保存完整查询结果到本地 Parquet 数据集</h4>
                      <p className="muted">
                        保存的是完整只读查询结果，不是当前可见页；使用同一受限沙箱、超时中断与原子发布。
                      </p>
                    </div>
                  </div>
                  <div className="save-result-form">
                    <label className="field">
                      <span>新数据集名称</span>
                      <input
                        value={saveName}
                        maxLength={120}
                        onChange={(event) => setSaveName(event.target.value)}
                        placeholder="例如：续保聚合结果"
                      />
                    </label>
                    <label className="field">
                      <span>保存到任务范围</span>
                      <select
                        value={saveTaskId}
                        onChange={(event) => setSaveTaskId(event.target.value)}
                        aria-label="保存结果到的任务范围"
                      >
                        <option value="">公共</option>
                        {tasks
                          .filter((task) => task.id === activeTaskId)
                          .map((task) => (
                            <option key={task.id} value={task.id}>
                              任务：{task.name}
                            </option>
                          ))}
                      </select>
                    </label>
                    <button
                      type="button"
                      className="button primary"
                      onClick={() => void saveResult()}
                      disabled={saving || running || !sql.trim()}
                    >
                      {saving ? '保存中…' : '保存完整结果并打开 AI 分析'}
                    </button>
                  </div>
                  {saveError && (
                    <div className="notice error" role="alert">
                      <strong>保存失败</strong>
                      <span>{saveError}</span>
                    </div>
                  )}
                  {saveNotice && (
                    <div className="notice success" role="status">
                      <strong>结果已保存</strong>
                      <span>{saveNotice}</span>
                    </div>
                  )}
                </div>
              </section>
            )}

            {!running && !result && !error && (
              <div className="card empty-state compact">
                <h3>准备执行查询</h3>
                <p>
                  选择数据集并输入 SQL，或使用左侧示例快速验证聚合与关联。支持导入
                  UTF-8 .sql、SQL 格式化、字段点击插入与别名点号补全。
                </p>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
