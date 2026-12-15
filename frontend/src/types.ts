export type ColumnType = 'text' | 'integer' | 'decimal' | 'date'

export type ImportState = 'queued' | 'running' | 'succeeded' | 'failed'

export type TabKey =
  | 'import'
  | 'datasets'
  | 'tasks'
  | 'query'
  | 'analysis'
  | 'settings'

export interface ColumnSpec {
  name: string
  type: ColumnType
}

export interface SheetInfo {
  name: string
  rowCount: number | null
  headers: string[]
  inferredTypes?: Record<string, ColumnType>
}

export interface UploadResponse {
  uploadId: string
  fileName: string
  size: number
  sheets: SheetInfo[]
}

export interface ImportStatusResponse {
  id: string
  status: ImportState
  uploadId: string
  datasetId: string | null
  datasetName: string
  sheetName: string
  rowsProcessed: number
  rowCount: number
  message: string | null
  cell: string | null
  row: number | null
  column: number | null
  createdAt: string
  updatedAt: string
  elapsedMs: number
}

export interface DatasetMetadata {
  id: string
  name: string
  sourceFileName: string
  sheetName: string
  sourceSha256?: string | null
  rowCount: number
  importedAt: string
  columns: ColumnSpec[]
  taskId: string | null
  linkedTaskIds: string[]
  linkedPublic: boolean
}

export interface DatasetLinkInfo {
  datasetId: string
  taskId: string | null
  createdAt: string
}

export interface TaskInfo {
  id: string
  name: string
  createdAt: string
}

export type CellValue = string | number | boolean | null

export interface ColumnInfo {
  name: string
  type: string
}

export interface QueryTable {
  view: string
  datasetId: string
  name: string
}

export interface TableResult {
  columns: ColumnInfo[]
  rows: CellValue[][]
  truncated: boolean
  elapsedMs: number
  tables: QueryTable[]
  page: number | null
  pageSize: number | null
  hasPrevious: boolean
  hasNext: boolean
}

export interface DatasetDetail {
  dataset: DatasetMetadata
  preview: TableResult
}

export interface HealthLimits {
  queryMaxRows: number
  queryTimeoutSeconds: number
  previewRows: number
  maxUploadMb: number
  maxDatasetsPerQuery: number
  queryMaxPageSize: number
}

export interface HealthResponse {
  status: string
  version: string
  datasets: number
  time: string
  limits: HealthLimits
}

export interface ApiErrorBody {
  message: string
  cell?: string
  row?: number
  column?: number
  timestamp?: string
}

export interface ImportRequestBody {
  uploadId: string
  sheetName: string
  datasetName: string
  columnTypes: Record<string, ColumnType>
  taskId?: string | null
}

export interface QueryRequestBody {
  datasetIds: string[]
  sql: string
  page?: number
  pageSize?: number
  taskId?: string | null
}

export interface SaveQueryRequestBody {
  datasetIds: string[]
  sql: string
  name: string
  taskId?: string | null
}

export interface Nl2SqlProvider {
  id: string
  label: string
  model: string
  available: boolean
}

export interface Nl2SqlConfig {
  enabled: boolean
  defaultProvider: string | null
  providers: Nl2SqlProvider[]
  message: string | null
}

export interface Nl2SqlMessage {
  role: string
  content: string
}

export interface Nl2SqlPreview {
  provider: Nl2SqlProvider
  messages: Nl2SqlMessage[]
}

export interface Nl2SqlGenerateResponse {
  sql: string
  provider: string
  model: string
}

export interface Nl2SqlRequestBody {
  datasetIds: string[]
  question: string
  provider: string | null
  taskId?: string | null
}


export interface AiAnalysisProvider {
  id: string
  label: string
  model: string
  available: boolean
}

export interface AiAnalysisConfig {
  enabled: boolean
  defaultProvider: string | null
  providers: AiAnalysisProvider[]
  message: string | null
}

export interface AiAnalysisMessage {
  role: string
  content: string
}

export interface AiAnalysisPreview {
  provider: AiAnalysisProvider
  messages: AiAnalysisMessage[]
}

export interface ColumnAnalysis {
  column: string
  type: string
  nonNullCount: number
  nullCount: number
  completeness: number | null
  distinctCount: number
  min?: string | number | null
  max?: string | number | null
  average?: string | number | null
  total?: string | number | null
  minDate?: string | null
  maxDate?: string | null
}

export interface DatasetAnalysis {
  dataset: string
  rowCount: number
  columns: ColumnAnalysis[]
}

export interface AiAnalysisEvidence {
  datasets: DatasetAnalysis[]
}

export interface AiAnalysisResponse {
  analysis: string
  provider: string
  model: string
  evidence: AiAnalysisEvidence
  limitations: string[]
}

export interface AiAnalysisRequestBody {
  datasetIds: string[]
  question: string
  provider: string | null
  taskId?: string | null
}

export interface StrategyGroup {
  name: string
  keywords: string[]
}

export interface StrategyPayload {
  name: string
  groups: StrategyGroup[]
}

export interface Strategy extends StrategyPayload {
  id: string
  createdAt: string
  updatedAt: string
}

export interface PersonReportRequestBody {
  datasetId: string
  personKey: string | null
  textFields: string[]
  strategy?: StrategyPayload
  strategyId?: string | null
  question: string
  provider?: string | null
  taskId?: string | null
}

export interface ReportFieldMissing {
  field: string
  missingCount: number
  nonNullCount: number
  completeness: number | null
}

export interface ReportSignal {
  group: string
  keywords: string[]
  matchedRowCount: number
  uniquePersonCount: number
  share: number
}

export interface ReportEvidence {
  dataset: string
  strategyName: string
  rowCount: number
  denominator: number
  uniquePersonCount: number
  personKeyProvided: boolean
  personKey: string | null
  textFields: string[]
  missingPersonKeyRows: number
  duplicateRowsCollapsed: number
  missingFields: ReportFieldMissing[]
  groups: ReportSignal[]
}

export interface PersonReportLocalResponse {
  evidence: ReportEvidence
  caveat: string
  limitations: string[]
  markdown: string
}

export interface PersonReportPreviewResponse {
  provider: Nl2SqlProvider
  messages: Nl2SqlMessage[]
  evidence: ReportEvidence
  caveat: string
  limitations: string[]
}

export interface PersonReportGenerateResponse {
  analysis: string
  provider: string
  model: string
  evidence: ReportEvidence
  caveat: string
  limitations: string[]
  markdown: string
  question: string
}
