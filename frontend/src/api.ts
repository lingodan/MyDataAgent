import type {
  AiAnalysisConfig,
  AiAnalysisPreview,
  AiAnalysisRequestBody,
  AiAnalysisResponse,
  ApiErrorBody,
  DatasetDetail,
  DatasetLinkInfo,
  DatasetMetadata,
  HealthResponse,
  ImportRequestBody,
  ImportStatusResponse,
  Nl2SqlConfig,
  Nl2SqlGenerateResponse,
  Nl2SqlPreview,
  Nl2SqlRequestBody,
  PersonReportGenerateResponse,
  PersonReportLocalResponse,
  PersonReportPreviewResponse,
  PersonReportRequestBody,
  QueryRequestBody,
  SaveQueryRequestBody,
  Strategy,
  StrategyPayload,
  TableResult,
  TaskInfo,
  UploadResponse,
} from './types'

export class ApiError extends Error {
  readonly status: number
  readonly cell?: string
  readonly row?: number
  readonly column?: number

  constructor(status: number, body: ApiErrorBody | string) {
    const parsed = typeof body === 'string' ? { message: body } : body
    super(parsed.message || `请求失败（HTTP ${status}）`)
    this.name = 'ApiError'
    this.status = status
    this.cell = parsed.cell
    this.row = parsed.row
    this.column = parsed.column
  }
}

async function errorFromResponse(response: Response): Promise<ApiError> {
  let body: ApiErrorBody | string = `请求失败（HTTP ${response.status}）`
  try {
    const text = await response.text()
    if (text) {
      try {
        body = JSON.parse(text) as ApiErrorBody
      } catch {
        body = text
      }
    }
  } catch {
    // Keep the status-based fallback.
  }
  return new ApiError(response.status, body)
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, { cache: 'no-store', ...init })
  if (!response.ok) {
    throw await errorFromResponse(response)
  }
  return (await response.json()) as T
}

function jsonInit(method: 'POST' | 'PUT' | 'PATCH' | 'DELETE', body?: unknown): RequestInit {
  if (body === undefined) {
    return { method }
  }
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }
}



export const api = {
  health(): Promise<HealthResponse> {
    return request<HealthResponse>('/api/health')
  },

  listTasks(): Promise<TaskInfo[]> {
    return request<TaskInfo[]>('/api/tasks')
  },

  createTask(name: string): Promise<TaskInfo> {
    return request<TaskInfo>('/api/tasks', jsonInit('POST', { name }))
  },

  listDatasets(scope?: {
    taskId?: string | null
    publicOnly?: boolean
  }): Promise<DatasetMetadata[]> {
    if (!scope) return request<DatasetMetadata[]>('/api/datasets')
    if (scope.publicOnly || !scope.taskId) {
      return request<DatasetMetadata[]>('/api/datasets?scope=public')
    }
    return request<DatasetMetadata[]>(
      `/api/datasets?taskId=${encodeURIComponent(scope.taskId)}`,
    )
  },

  assignDatasetTask(
    datasetId: string,
    taskId: string | null,
  ): Promise<DatasetMetadata> {
    return request<DatasetMetadata>(
      `/api/datasets/${encodeURIComponent(datasetId)}/task`,
      jsonInit('PATCH', { taskId }),
    )
  },

  listDatasetLinks(datasetId: string): Promise<DatasetLinkInfo[]> {
    return request<DatasetLinkInfo[]>(
      `/api/datasets/${encodeURIComponent(datasetId)}/links`,
    )
  },

  addDatasetLink(
    datasetId: string,
    taskId: string | null,
  ): Promise<DatasetMetadata> {
    return request<DatasetMetadata>(
      `/api/datasets/${encodeURIComponent(datasetId)}/links`,
      jsonInit('POST', { taskId }),
    )
  },

  removeDatasetLink(
    datasetId: string,
    taskId: string | null,
  ): Promise<DatasetMetadata> {
    const scopeKey = taskId ? encodeURIComponent(taskId) : 'public'
    return request<DatasetMetadata>(
      `/api/datasets/${encodeURIComponent(datasetId)}/links/${scopeKey}`,
      jsonInit('DELETE'),
    )
  },

  getDataset(datasetId: string): Promise<DatasetDetail> {
    return request<DatasetDetail>(`/api/datasets/${encodeURIComponent(datasetId)}`)
  },

  submitImport(body: ImportRequestBody): Promise<ImportStatusResponse> {
    return request<ImportStatusResponse>('/api/imports', jsonInit('POST', body))
  },

  getImportStatus(jobId: string): Promise<ImportStatusResponse> {
    return request<ImportStatusResponse>(`/api/imports/${encodeURIComponent(jobId)}`)
  },

  runQuery(body: QueryRequestBody): Promise<TableResult> {
    return request<TableResult>('/api/queries', jsonInit('POST', body))
  },

  saveQueryResult(body: SaveQueryRequestBody): Promise<DatasetMetadata> {
    return request<DatasetMetadata>('/api/queries/save', jsonInit('POST', body))
  },

  getAnalysisConfig(): Promise<AiAnalysisConfig> {
    return request<AiAnalysisConfig>('/api/analysis/config')
  },

  previewAnalysis(body: AiAnalysisRequestBody): Promise<AiAnalysisPreview> {
    return request<AiAnalysisPreview>(
      '/api/analysis/preview',
      jsonInit('POST', body),
    )
  },

  generateAnalysis(body: AiAnalysisRequestBody): Promise<AiAnalysisResponse> {
    return request<AiAnalysisResponse>(
      '/api/analysis/generate',
      jsonInit('POST', body),
    )
  },

  listStrategies(): Promise<Strategy[]> {
    return request<Strategy[]>('/api/analysis/strategies')
  },

  createStrategy(body: StrategyPayload): Promise<Strategy> {
    return request<Strategy>('/api/analysis/strategies', jsonInit('POST', body))
  },

  updateStrategy(strategyId: string, body: StrategyPayload): Promise<Strategy> {
    return request<Strategy>(
      `/api/analysis/strategies/${encodeURIComponent(strategyId)}`,
      jsonInit('PUT', body),
    )
  },

  deleteStrategy(strategyId: string): Promise<{ deleted: boolean }> {
    return request<{ deleted: boolean }>(
      `/api/analysis/strategies/${encodeURIComponent(strategyId)}`,
      jsonInit('DELETE'),
    )
  },

  reportLocal(body: PersonReportRequestBody): Promise<PersonReportLocalResponse> {
    return request<PersonReportLocalResponse>(
      '/api/analysis/report/local',
      jsonInit('POST', body),
    )
  },

  reportPreview(
    body: PersonReportRequestBody,
  ): Promise<PersonReportPreviewResponse> {
    return request<PersonReportPreviewResponse>(
      '/api/analysis/report/preview',
      jsonInit('POST', body),
    )
  },

  reportGenerate(
    body: PersonReportRequestBody,
  ): Promise<PersonReportGenerateResponse> {
    return request<PersonReportGenerateResponse>(
      '/api/analysis/report/generate',
      jsonInit('POST', body),
    )
  },

  getNl2SqlConfig(): Promise<Nl2SqlConfig> {
    return request<Nl2SqlConfig>('/api/nl2sql/config')
  },

  previewNl2Sql(body: Nl2SqlRequestBody): Promise<Nl2SqlPreview> {
    return request<Nl2SqlPreview>(
      '/api/nl2sql/preview',
      jsonInit('POST', body),
    )
  },

  generateNl2Sql(body: Nl2SqlRequestBody): Promise<Nl2SqlGenerateResponse> {
    return request<Nl2SqlGenerateResponse>(
      '/api/nl2sql/generate',
      jsonInit('POST', body),
    )
  },

  uploadWorkbook(
    file: File,
    onProgress: (fraction: number) => void,
  ): Promise<UploadResponse> {
    return new Promise<UploadResponse>((resolve, reject) => {
      const xhr = new XMLHttpRequest()
      xhr.open('POST', '/api/uploads')
      xhr.responseType = 'text'
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable && event.total > 0) {
          onProgress(Math.min(1, event.loaded / event.total))
        }
      }
      xhr.onload = () => {
        let parsed: unknown = null
        try {
          parsed = xhr.responseText ? JSON.parse(xhr.responseText) : null
        } catch {
          parsed = xhr.responseText
        }
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve(parsed as UploadResponse)
        } else {
          reject(
            new ApiError(
              xhr.status,
              (parsed as ApiErrorBody) ?? `上传失败（HTTP ${xhr.status}）`,
            ),
          )
        }
      }
      xhr.onerror = () => reject(new ApiError(0, '网络错误，无法连接后端服务'))
      xhr.onabort = () => reject(new ApiError(0, '上传已取消'))
      const form = new FormData()
      form.append('file', file)
      xhr.send(form)
    })
  },
}
